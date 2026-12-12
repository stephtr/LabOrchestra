using LabOrchestra.Sdk.Oscilloscopes;
using LabOrchestra.Sdk;
using Microsoft.Extensions.Logging;

namespace LabOrchestra.Plugins.Picoscope;

public class PicoscopeOptions : OscilloscopeOptions
{
	/// <summary>The serial number of the unit to open (picked from the connected ones when the device is added); empty: the first one found.</summary>
	public string? Serial { get; set; }
}

/// <summary>Streaming acquisition for the PicoScope 4000a and 5000a series: the unit streams 16 bit values into pinned buffers, a
/// polling loop converts the new ones to volts and hands them to the pipeline of <see cref="OscilloscopeBase{TOptions}"/>.</summary>
public abstract class PicoscopeBase : OscilloscopeBase<PicoscopeOptions>
{
	private const uint BufferLength = 65536 * 10;
	private const uint PicoOk = 0, PicoBusy = 0x27, PicoNotResponding = 7, PowerSupplyNotConnected = 0x11A, Usb3OnNonUsb3Port = 0x11E;

	internal abstract IPicoApi Api { get; }
	/// <summary>Whether the signal generator is offered (the driver classes that declare the profile and its actions).</summary>
	protected virtual bool UseGenerator => Api.HasSignalGenerator;
	/// <summary>The class declares the generator profile and actions although the unit may have none (the driver that finds the series by itself): the state then has a generator without channels.</summary>
	protected virtual bool DeclaresGenerator => false;

	private readonly object _device = new();
	private short _handle;
	private bool _open;
	private bool _streaming; // the unit is streaming into the buffers of a running Acquire; guarded by _device
	// The data buffers live as long as the unit is open (never one per start): the driver keeps the addresses it was given, and a write
	// into an array that was collected in the meantime corrupts the heap, which ends in a crash far from the cause. Pinned, so they never move.
	private short[][]? _buffers;

	protected override Task OpenHardwareAsync(CancellationToken cancel)
	{
		PicoLibrary.Install();
		int[] ranges;
		try
		{
			lock (_device)
			{
				var status = Api.Open(out _handle, string.IsNullOrWhiteSpace(Options.Serial) ? null : Options.Serial);
				if (status is PowerSupplyNotConnected or Usb3OnNonUsb3Port) status = Api.ChangePowerSource(_handle, status);
				if (status != PicoOk) throw new InvalidOperationException(Describe("open the unit", status));
				_open = true;
				var variant = Api.Variant(_handle);
				if (variant is not null) Log.LogInformation("Opened the PicoScope {Model}", variant);
				// the channels are a fact of the unit: from the model number (four when the model says nothing)
				var channels = PicoModels.Channels(variant) ?? ChannelCount;
				if (channels != ChannelCount) ResizeChannels(channels);
				_buffers = Enumerable.Range(0, channels).Select(_ => GC.AllocateArray<short>((int)BufferLength, pinned: true)).ToArray();
				var after = Api.AfterOpen(_handle);
				if (after != PicoOk) Log.LogWarning("The unit did not accept the resolution setting (PicoSDK status 0x{Status:X}); it keeps its default", after);
				// the ranges are a fact of the model: asked from the unit, else the series' table (where a model may refuse the extremes)
				var told = Api.Ranges(_handle);
				if (told is null) Log.LogInformation("The unit did not list its input ranges; offering those of the series");
				ranges = told ?? Api.SeriesRanges;
			}
		}
		catch (Exception e) when (e is DllNotFoundException or EntryPointNotFoundException or BadImageFormatException)
		{
			throw PicoLibrary.Missing(Api.LibraryName, e);
		}
		SetRanges(ranges);
		for (var c = 0; c < ChannelCount; c++) ApplyChannel(c);
		if (UseGenerator) EnableGenerator(frequency: 100_000, power: Math.Round(ToDbm(0.8), 2), isOn: false, frequencyMax: MaxGeneratorHz, powerMax: Math.Round(ToDbm(MaxPeakToPeakVolts), 2)); // off until asked: never output a signal unasked
		else if (DeclaresGenerator) Update(s => s.Generator = new GeneratorState()); // no generator on this unit: none to offer, the profile still fits
		return Task.CompletedTask;
	}

	protected override void CloseHardware()
	{
		lock (_device)
		{
			if (!_open) return;
			_open = false;
			Api.Stop(_handle);
			Api.Close(_handle);
			_buffers = null; // only now: the driver has let go of them
		}
	}

	protected override void ApplyChannel(int channel)
	{
		var (active, range, coupling) = Read(s => (s.Channels[channel].IsActive, s.Channels[channel].Range, s.Channels[channel].Coupling));
		bool wasStreaming;
		lock (_device)
		{
			if (!_open) return;
			// The SDK must not be reconfigured while it streams into our buffers: stop first. The acquisition sees that the stream is gone,
			// ends, and the restart below starts it again with the channels as they are then.
			wasStreaming = _streaming;
			if (wasStreaming)
			{
				Api.Stop(_handle);
				_streaming = false;
			}
			var status = Api.SetChannel(_handle, channel, active, coupling == "DC", range);
			if (status != PicoOk) throw new InvalidOperationException(Describe($"set channel {channel}", status));
		}
		if (wasStreaming || Read(s => s.IsRunning)) _ = RestartAsync();
	}

	private int _restarting, _again;
	private async Task RestartAsync()
	{
		// A series of quick changes (a click on several channels) is one restart, not one for each: the unit is stopped at once by
		// ApplyChannel, and the stream starts again when nothing has changed for a moment. A change during the restart asks for another round.
		Volatile.Write(ref _again, 1);
		if (Interlocked.Exchange(ref _restarting, 1) == 1) return;
		try
		{
			do
			{
				do { Volatile.Write(ref _again, 0); await Task.Delay(200); } while (Volatile.Read(ref _again) == 1);
				try
				{
					Restarting = true; // the button keeps saying "running": this is a change of channels, not a stop
					await Stop();
					if (AnyChannelActive) await Start();
					else Update(s => { s.IsRunning = false; s.FftsPerSecond = 0; }); // the last channel was switched off: nothing to acquire
				}
				catch (Exception e)
				{
					Log.LogError(e, "The acquisition could not be restarted after a channel changed");
					Update(s => { s.IsRunning = false; s.FftsPerSecond = 0; });
				}
				finally { Restarting = false; }
			} while (Volatile.Read(ref _again) == 1);
		}
		finally { Interlocked.Exchange(ref _restarting, 0); }
		if (Volatile.Read(ref _again) == 1) _ = RestartAsync(); // one came in between the last look and the release
	}

	// The generator's power is given as dBm of a sine into 50 ohm (what the frequency_generator profile says); the unit takes peak-to-peak volts.
	private const double MaxPeakToPeakVolts = 4.0, MaxGeneratorHz = 20e6;
	private static double PeakToPeakVolts(double dBm) => 2 * Math.Sqrt(2) * Math.Sqrt(50 * 1e-3 * Math.Pow(10, dBm / 10));
	private static double ToDbm(double peakToPeakVolts) => 10 * Math.Log10(Math.Pow(peakToPeakVolts / (2 * Math.Sqrt(2)), 2) / 50 / 1e-3);

	protected override void ValidateGenerator(double? frequency, double? power)
	{
		if (frequency > MaxGeneratorHz) throw new ArgumentException($"The signal generator goes up to {MaxGeneratorHz / 1e6:0} MHz");
		if (power is { } p && PeakToPeakVolts(p) > MaxPeakToPeakVolts + 1e-9) throw new ArgumentException($"The signal generator gives at most {MaxPeakToPeakVolts} V peak to peak ({ToDbm(MaxPeakToPeakVolts):0.0} dBm into 50 ohm)");
	}

	protected override void ApplyGenerator()
	{
		var (frequency, power, isOn) = Read(s => (s.Generator!.Channels[0].Frequency, s.Generator.Channels[0].Power, s.Generator.Channels[0].IsOn));
		lock (_device)
		{
			if (!_open) return;
			var microvolts = isOn ? (uint)Math.Round(PeakToPeakVolts(power) * 1e6) : 0u;
			var status = Api.SetSignal(_handle, frequency, microvolts);
			if (status != PicoOk) throw new InvalidOperationException(Describe("set the signal generator", status));
		}
	}

	protected override Task AcquireAsync(AcquisitionSink sink, CancellationToken cancel) => Task.Factory.StartNew(() => Acquire(sink, cancel), CancellationToken.None, TaskCreationOptions.LongRunning, TaskScheduler.Default);

	private void Acquire(AcquisitionSink sink, CancellationToken cancel)
	{
		var channels = ChannelCount;
		var volts = new float[BufferLength];
		short maxValue;
		short[][] buffersInUse = [];
		bool[] active;
		int[] ranges;
		uint interval;
		try
		{
			lock (_device)
			{
				if (!_open || _buffers is not { } buffers) throw new InvalidOperationException("The unit is closed");
				buffersInUse = buffers;
				// Read inside the lock: a channel change that was applied before is in the state, one that comes later waits for the lock
				// and then stops this stream.
				var (sampleRate, a, r) = Read(s => (s.SampleRate, s.Channels.Select(c => c.IsActive).ToArray(), s.Channels.Select(c => c.Range).ToArray()));
				active = a;
				ranges = r;
				interval = (uint)Math.Max(1, Math.Round(1e9 / sampleRate));
				Check(Api.MaximumValue(_handle, out maxValue), "read the converter range");
				// every channel gets its buffer, also an inactive one (as the first driver did): the unit never has a stale address for a channel
				for (var c = 0; c < channels; c++)
				{
					var status = Api.SetDataBuffer(_handle, c, buffers[c]);
					if (active[c]) Check(status, $"set the buffer of channel {c}");
				}
				Check(Api.DisableTrigger(_handle), "disable the trigger");
				Check(Api.RunStreaming(_handle, ref interval, BufferLength), "start streaming");
				_streaming = true;
			}
			sink.Begin(interval * 1e-9);

			void Ready(int count, uint start, bool autoStop)
			{
				if (count <= 0) return;
				for (var c = 0; c < channels; c++)
				{
					if (!active[c]) continue;
					var factor = ranges[c] / (maxValue * 1000f);
					var source = buffersInUse[c].AsSpan((int)start, count);
					for (var i = 0; i < source.Length; i++) volts[i] = source[i] * factor;
					sink.Write(c, volts.AsSpan(0, count));
				}
			}

			var lastRestart = DateTime.MinValue;
			var running = true;
			while (running && !cancel.IsCancellationRequested)
			{
				lock (_device)
				{
					for (var i = 0; i < 1000 && !cancel.IsCancellationRequested; i++)
					{
						if (!_streaming) { running = false; break; } // stopped by a channel change; the restart follows
						var status = Api.GetLatestValues(_handle, Ready);
						if (status is PicoOk or PicoBusy) { }
						else if (status == PicoNotResponding)
						{
							Log.LogWarning("The unit does not respond; restarting the acquisition");
							Api.Stop(_handle);
							if (DateTime.UtcNow - lastRestart < TimeSpan.FromSeconds(10)) throw new InvalidOperationException("The unit stopped responding again within 10 s of restarting the acquisition");
							lastRestart = DateTime.UtcNow;
							Check(Api.RunStreaming(_handle, ref interval, BufferLength), "restart streaming");
						}
						else throw new InvalidOperationException(Describe("read the stream", status));
						Thread.Sleep(0);
					}
				}
				Thread.Yield(); // lets a SetChannel or Stop get the device lock between two bursts
			}
		}
		finally
		{
			// Whatever ended this (stop, error): the unit must not keep writing into buffers that are about to be freed.
			lock (_device)
			{
				if (_open && _streaming) Api.Stop(_handle);
				_streaming = false;
			}
			GC.KeepAlive(buffersInUse);
		}
	}

	private void Check(uint status, string what) { if (status != PicoOk) throw new InvalidOperationException(Describe(what, status)); }

	private static string Describe(string what, uint status) => $"Could not {what} (PicoSDK status 0x{status:X}). " + status switch
	{
		3 => "No Picoscope was found; check the USB cable and that no other program (PicoScope software) uses it.",
		PowerSupplyNotConnected => "The power supply is not connected.",
		Usb3OnNonUsb3Port => "The unit needs a USB 3.0 port.",
		_ => "See PicoStatus.h of the PicoSDK for the code.",
	};
}

[OptionChoices(nameof(PicoscopeOptions.Serial), nameof(FindUnits))]
[Profile("frequency_generator", 1, At = nameof(OscilloscopeState.Generator))]
[Driver("picoscope", Title = "PicoScope oscilloscope (any series)", Maker = "Pico Technology", Category = "oscilloscope", Description = "Any PicoScope of the series 2000A/B, 3000A/B/D, 3000E, 4000A, 5000A and 6000E: the series is found by itself (needs the PicoSDK installed). The signal generator is offered when the unit has one.", Widget = "oscilloscope")]
public sealed class Picoscope : PicoscopeBase
{
	public static IEnumerable<Choice> FindUnits()
	{
		var found = new List<Choice>();
		var missing = new List<Exception>();
		foreach (var (series, api) in new (string, IPicoApi)[] { ("5000a", new Api5000a()), ("4000a", new Api4000a()), ("3000a", new Api3000a()), ("2000a", new Api2000a()), ("6000a", new Api6000a()) })
		{
			try { found.AddRange(PicoUnits.Find(series, api)); }
			catch (InvalidOperationException e) { missing.Add(e); } // the library of that series is not installed: others may be
		}
		if (found.Count == 0 && missing.Count == 5) throw missing[0];
		return found;
	}

	private IPicoApi _api = new Api5000a();
	internal override IPicoApi Api => _api;
	protected override bool DeclaresGenerator => true;

	[Action]
	public void SetFrequency(int channel, double frequency) => SetGenerator(channel, frequency: frequency);

	[Action]
	public void SetPower(int channel, double power) => SetGenerator(channel, power: power);

	[Action]
	public void SetOn(int channel, bool isOn) => SetGenerator(channel, isOn: isOn);

	protected override async Task OpenHardwareAsync(CancellationToken cancel)
	{
		var errors = new List<string>();
		foreach (var make in new Func<IPicoApi>[] { () => new Api5000a(), () => new Api4000a(), () => new Api3000a(), () => new Api2000a(), () => new Api6000a() })
		{
			var api = make();
			_api = api;
			try
			{
				await base.OpenHardwareAsync(cancel);
				Log.LogInformation("The PicoScope was found with the driver library {Library}", api.LibraryName);
				return;
			}
			catch (Exception e) { errors.Add($"{api.LibraryName}: {e.Message}"); }
		}
		throw new InvalidOperationException("No PicoScope could be opened. Tried each series: " + string.Join(" | ", errors));
	}
}
