using System.Runtime.InteropServices;
using System.Numerics;
using System.Diagnostics;
using System.Text.Json;
using System.Text.Json.Serialization;
using LabOrchestra.Sdk;
using Microsoft.Extensions.Logging;

namespace LabOrchestra.Sdk.Oscilloscopes;

public class OscilloscopeOptions
{
	public bool AutoStart { get; set; } = true;
}

public sealed class ChannelState
{
	public bool IsActive { get; set; }
	/// <summary>How far the axis reaches from its middle (<see cref="Offset"/>), in thousandths of the channel's unit: mV for volts.</summary>
	[Unit("mV")]
	public int Range { get; set; } = 1000;
	/// <summary>AC or DC. Null (left out of the state): the channel has no coupling, as a value measured on a camera's frames; widgets then offer none.</summary>
	[JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
	public string? Coupling { get; set; } = "AC";
	/// <summary>The unit of the channel's values when they are not volts (a position in <c>px</c>, a count): its range is in thousandths of it and its
	/// spectrum in dB of it. Null: volts.</summary>
	[JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
	public string? Unit { get; set; }
	/// <summary>The value at the middle of the channel's axis, in its unit; the range and the level meter count from it. Null: 0.</summary>
	[JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
	public double? Offset { get; set; }
}

public sealed class GeneratorChannelState
{
	[Unit("Hz")]
	public double Frequency { get; set; } = 100_000;
	[Unit("dBm")]
	public double Power { get; set; }
	public bool IsOn { get; set; }
	/// <summary>What the output can do, where the driver knows it (left out of the state when not known).</summary>
	[Unit("Hz"), JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
	public double? FrequencyMin { get; set; }
	[Unit("Hz"), JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
	public double? FrequencyMax { get; set; }
	[Unit("dBm"), JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
	public double? PowerMin { get; set; }
	[Unit("dBm"), JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
	public double? PowerMax { get; set; }
}

/// <summary>The state of the signal generator of an oscilloscope (the <c>frequency_generator</c> profile of its part
/// <see cref="OscilloscopeBase{TOptions, TState}.SignalGenerator"/>, mounted at <c>generator</c>; no channels on a unit without one).</summary>
public sealed class GeneratorState
{
	public List<GeneratorChannelState> Channels { get; set; } = [];
}

public class OscilloscopeState
{
	public bool IsRunning { get; set; }
	/// <summary>Why the acquisition stopped by itself (the instrument or its source stopped, too many samples missing): null while it runs, after a
	/// stop by hand and before a first start.</summary>
	public string? StopReason { get; set; }
	public string DisplayMode { get; set; } = "fft";
	public int FftLength { get; set; } = 8192;
	/// <summary>"pffft" (native) or "managed" (slower fallback).</summary>
	public string FftEngine { get; set; } = "";
	/// <summary>How long the spectrum is averaged over (an exponential average with this time constant); 0: no averaging (every spectrum
	/// replaces the last), -1: everything since the last reset, equally weighted.</summary>
	[Unit("ms")]
	public int FftAveragingDuration { get; set; } = 200;
	public string FftWindowFunction { get; set; } = "blackman";
	/// <summary>The resolution bandwidth of the spectrum: the equivalent noise bandwidth of one bin (window x sample rate / fft_length). A tone reads
	/// its rms amplitude whatever it is; noise reads its power in this bandwidth.</summary>
	[Unit("Hz")]
	public double FftResolutionBandwidth { get; set; }
	/// <summary>Samples per second and channel: what <c>set_sample_rate</c> asked for, and once the acquisition runs what the hardware took
	/// (it has the last word). The spectrum goes up to half of it.</summary>
	[Unit("Hz")]
	public double SampleRate { get; set; } = 2e6;
	public bool IsRecording { get; set; }
	/// <summary>Whether a recording takes this device's data (raw files); false for a device that is only watched. Its state is recorded either way.
	/// Changed with <c>set_record_data</c>, kept across restarts, not while a recording runs.</summary>
	public bool RecordData { get; set; } = true;
	/// <summary>Spectra computed per second, all channels together. Blocks overlap by half: about 2 x channels x sample_rate / fft_length while
	/// the FFT keeps up (fewer: it fell behind and takes whole blocks until it has caught up); at a low sample rate 20 a second per channel.</summary>
	public double FftsPerSecond { get; set; }
	public long Overruns { get; set; }
	public long RecordingOverruns { get; set; }
	public List<ChannelState> Channels { get; set; } = [];
	/// <summary>The ranges <c>set_range</c> takes, smallest first (they depend on the model; a driver sets them with <c>SetRanges</c>).</summary>
	[Unit("mV")]
	public List<int> Ranges { get; set; } = [.. OscilloscopeRanges.Default];
}

/// <summary>Input ranges of oscilloscopes in millivolts (an input takes -range to +range).</summary>
public static class OscilloscopeRanges
{
	/// <summary>What an oscilloscope offers when its driver says nothing else.</summary>
	public static readonly IReadOnlyList<int> Default = [50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000];
}

/// <summary>What the acquisition (the hardware, or a simulation) gets to deliver samples with.</summary>
public sealed class AcquisitionSink
{
	private readonly Action<double> _begin;
	private readonly Action<int, ReadOnlySpan<float>> _write;

	internal AcquisitionSink(Action<double> begin, Action<int, ReadOnlySpan<float>> write) => (_begin, _write) = (begin, write);

	/// <summary>Tells the pipeline the time between two samples (the hardware has the last word on it). Call once, before the first Write.</summary>
	public void Begin(double sampleIntervalSeconds) => _begin(sampleIntervalSeconds);

	/// <summary>Hands over the next samples of a channel (volts). Inactive channels are ignored.</summary>
	public void Write(int channel, ReadOnlySpan<float> samples) => _write(channel, samples);
}

/// <summary>
/// The part of an oscilloscope that does not depend on the hardware: samples go into rings (native memory), a thread turns them into
/// averaged power spectra, the display stream renders spectra or time traces for each client's range, and a recording writes the
/// raw channels to .npy files. A driver only delivers samples (<see cref="AcquireAsync"/>) and programs the hardware.
/// </summary>
[Profile("oscilloscope", 1)]
public abstract class OscilloscopeBase<TOptions, TState> : Device<TOptions, TState> where TOptions : OscilloscopeOptions, new() where TState : OscilloscopeState, new()
{
	private const int TraceCapacity = 1 << 20;

	private NativeRing[] _rings = [];
	private NativeRing[] _recordingRings = [];
	private double[][] _store = [];
	private int[] _acquired = [];
	private float[][] _trace = [];
	private long[] _traceWritten = [];
	// the level meter: the largest |sample| per channel in the current and the previous window of 0.1 s (volts)
	private float[] _peakNow = [];
	private float[] _peakLast = [];
	private long[] _peakSamples = [];
	private const double PeakWindowSeconds = 0.1;
	// when the signal last reached the range (clipped), per channel (Stopwatch ticks, 0 = never since the start): the meter stays red a while
	private long[] _clippedAt = [];
	private float[] _rangeVolts = [];
	private float[] _offsets = []; // the middle of each channel's axis (ChannelState.Offset): the level meter counts from it
	private float[] _held = []; // the last value that was a number, per channel: what a gap (NaN) is filled with for the spectrum and the display
	private float[] _filled = [];
	private const double ClipThreshold = 0.99;
	private volatile bool[] _active = [];
	private readonly object _storeLock = new();
	private readonly object _traceLock = new();
	private readonly ReaderWriterLockSlim _parameters = new();
	private IRealFft _fft = null!;
	private float[] _window = [];
	private int _n;
	private double _dt;
	private volatile int _averagingMs;
	private long _version, _ffts;
	private TaskCompletionSource _began = new();
	private CancellationTokenSource? _run;
	private Task? _acquisition, _fftTask;
	private readonly object _runLock = new();

	private volatile bool _recording;
	private NpyWriter<float>?[] _writers = [];
	private Task[] _writerTasks = [];
	private CancellationTokenSource? _writersStop;
	private DateTime _lastOverrunLog = DateTime.MinValue;

	// --- what a driver does --------------------------------------------------------------------------------------
	/// <summary>Deliver samples with <paramref name="sink"/> until cancelled. Throw if the hardware fails.</summary>
	protected abstract Task AcquireAsync(AcquisitionSink sink, CancellationToken cancel);

	protected virtual Task OpenHardwareAsync(CancellationToken cancel) => Task.CompletedTask;
	protected virtual void CloseHardware() { }
	/// <summary>Range, coupling or active flag of a channel changed: program the hardware.</summary>
	protected virtual void ApplyChannel(int channel) { }
	/// <summary>The signal generator changed: program the hardware (only called for drivers that <see cref="EnableGenerator"/>).</summary>
	protected virtual void ApplyGenerator() { }
	/// <summary>Refuses values the hardware cannot do (throw ArgumentException), before anything changes.</summary>
	protected virtual void ValidateGenerator(double? frequency, double? power) { }

	/// <summary>The generator part, once the driver made it (<c>Generator = new(this)</c>).</summary>
	private SignalGenerator? _generator;

	/// <summary>A driver with a signal generator calls this when it connects; it also offers the generator as a part
	/// (<c>public SignalGenerator Generator { get; }</c>, made in its constructor with <c>new(this)</c>), so that drivers without one do not.
	/// The limits (null: not known) go into the state for widgets and are checked before <see cref="ValidateGenerator"/>.</summary>
	protected void EnableGenerator(double frequency, double power, bool isOn, double? frequencyMin = null, double? frequencyMax = null, double? powerMin = null, double? powerMax = null) =>
		(_generator ?? throw new InvalidOperationException("Offer the generator as a part first: public SignalGenerator Generator { get; }, made with new(this) in the constructor"))
		.Update(g => g.Channels = [new GeneratorChannelState { Frequency = frequency, Power = power, IsOn = isOn,
			FrequencyMin = frequencyMin, FrequencyMax = frequencyMax, PowerMin = powerMin, PowerMax = powerMax }]);

	protected void SetGenerator(int channel, double? frequency = null, double? power = null, bool? isOn = null)
	{
		var generator = _generator ?? throw new NotSupportedException("This oscilloscope has no signal generator");
		var count = generator.Read(g => g.Channels.Count);
		if (count == 0) throw new NotSupportedException("This oscilloscope has no signal generator");
		if (channel < 0 || channel >= count) throw new ArgumentException($"There is no generator channel {channel} (0 to {count - 1})");
		if (frequency is <= 0 or double.NaN) throw new ArgumentException("The frequency must be positive");
		var limits = generator.Read(g => g.Channels[channel]);
		if (frequency < limits.FrequencyMin || frequency > limits.FrequencyMax)
			throw new ArgumentException(string.Create(System.Globalization.CultureInfo.InvariantCulture, $"The frequency {frequency:g} Hz is outside what the generator can do ({limits.FrequencyMin ?? 0:g} to {limits.FrequencyMax?.ToString("g", System.Globalization.CultureInfo.InvariantCulture) ?? "any"} Hz)"));
		if (power < limits.PowerMin || power > limits.PowerMax)
			throw new ArgumentException(string.Create(System.Globalization.CultureInfo.InvariantCulture, $"The power {power:g} dBm is outside what the generator can do ({limits.PowerMin?.ToString("g", System.Globalization.CultureInfo.InvariantCulture) ?? "any"} to {limits.PowerMax?.ToString("g", System.Globalization.CultureInfo.InvariantCulture) ?? "any"} dBm)"));
		ValidateGenerator(frequency, power);
		generator.Update(s =>
		{
			var g = s.Channels[channel];
			g.Frequency = frequency ?? g.Frequency;
			g.Power = power ?? g.Power;
			g.IsOn = isOn ?? g.IsOn;
		});
		ApplyGenerator();
	}

	/// <summary>The signal generator of an oscilloscope that has one: the <c>frequency_generator</c> profile as a part of the device, mounted at
	/// <c>generator</c> (its state is a <see cref="GeneratorState"/>, its actions <c>generator.set_frequency</c>, <c>generator.set_power</c>,
	/// <c>generator.set_on</c>). A driver offers it with <c>public SignalGenerator Generator { get; }</c> and <c>Generator = new(this)</c> in its
	/// constructor, and calls <see cref="EnableGenerator"/> when it connects (a unit without one: no channels, so the profile fits and the
	/// actions say that there is no signal generator). Frequency and power are saved; whether the output is on is not (no restart switches it on).</summary>
	[Profile("frequency_generator", 1)]
	public sealed class SignalGenerator : Part<OscilloscopeBase<TOptions, TState>, GeneratorState>
	{
		public SignalGenerator(OscilloscopeBase<TOptions, TState> device) : base(device) => device._generator = this;

		private sealed record SavedChannel(double Frequency, double Power);
		private sealed record Saved(SavedChannel[] Channels);

		public override object? SaveSettings() => Read(g => g.Channels.Count == 0 ? null : new Saved([.. g.Channels.Select(c => new SavedChannel(c.Frequency, c.Power))]));

		public override void LoadSettings(JsonElement saved)
		{
			if (!saved.TryGetProperty("channels", out var list) || list.ValueKind != JsonValueKind.Array) return;
			var channel = 0;
			foreach (var item in list.EnumerateArray().Take(Read(g => g.Channels.Count)))
				Device.SetGenerator(channel++, frequency: item.GetProperty("frequency").GetDouble(), power: item.GetProperty("power").GetDouble());
		}

		/// <summary>Sets the frequency of an output of the signal generator in Hz.</summary>
		[Action]
		public void SetFrequency(int channel, double frequency) => Device.SetGenerator(channel, frequency: frequency);

		/// <summary>Sets the power of an output of the signal generator in dBm (a sine into 50 ohm).</summary>
		[Action]
		public void SetPower(int channel, double power) => Device.SetGenerator(channel, power: power);

		/// <summary>Switches an output of the signal generator on or off.</summary>
		[Action]
		public void SetOn(int channel, bool isOn) => Device.SetGenerator(channel, isOn: isOn);
	}

	/// <summary>Samples per channel the FFT may be behind by (power of two).</summary>
	private const int RingSamples = 1 << 22;
	/// <summary>Samples per channel the recording may be behind by (power of two); the writer to disk must keep up.</summary>
	private const int RecordingRingSamples = 1 << 24;

	/// <summary>The number of channels before the hardware is open: a driver that can ask the unit says the real number with
	/// <see cref="ResizeChannels"/>, one without hardware (the simulation) has an option for it.</summary>
	protected virtual int InitialChannelCount => 4;

	/// <summary>The number of channels of the unit.</summary>
	/// <summary>How many points a display frame has when the client does not ask for a number (<c>max_points</c> in the parameters of the stream).</summary>
	private const int DefaultDisplayPoints = 2000;

	protected int ChannelCount { get; private set; }

	/// <summary>Sets the number of channels: the state, the rings and the per-channel bookkeeping. A driver calls this from
	/// <see cref="OpenHardwareAsync"/> as soon as it knows the model, before it configures any channel.</summary>
	protected void ResizeChannels(int channels)
	{
		foreach (var ring in _rings.Concat(_recordingRings)) ring.Dispose();
		ChannelCount = channels;
		_rings = Enumerable.Range(0, channels).Select(_ => new NativeRing(RingSamples)).ToArray();
		_recordingRings = Enumerable.Range(0, channels).Select(_ => new NativeRing(RecordingRingSamples)).ToArray();
		_trace = Enumerable.Range(0, channels).Select(_ => new float[TraceCapacity]).ToArray();
		_traceWritten = new long[channels];
		_peakNow = new float[channels];
		_peakLast = new float[channels];
		_peakSamples = new long[channels];
		_clippedAt = new long[channels];
		_rangeVolts = new float[channels];
		_offsets = new float[channels];
		_held = new float[channels];
		_acquired = new int[channels];
		_active = new bool[channels];
		Update(s =>
		{
			s.Channels = Enumerable.Range(0, channels).Select(_ => new ChannelState()).ToList();
			s.FftLength = Math.Clamp(s.FftLength, 64, 1 << 22);
		});
	}

	// --- lifecycle -----------------------------------------------------------------------------------------------
	public override async Task ConnectAsync(CancellationToken cancel)
	{
		ResizeChannels(InitialChannelCount);
		await OpenHardwareAsync(cancel);
		RebuildFft(Read(s => s.FftLength), Read(s => s.FftWindowFunction));
		_averagingMs = Read(s => s.FftAveragingDuration);
		for (var c = 0; c < ChannelCount; c++) (_active[c], _rangeVolts[c], _offsets[c]) = Read(s => (s.Channels[c].IsActive, s.Channels[c].Range / 1000f, (float)(s.Channels[c].Offset ?? 0)));
		Streams.Register("display", new DisplaySource(this));
	}

	public override async Task RunAsync(CancellationToken cancel)
	{
		if (Options.AutoStart)
		{
			if (AnyChannelActive) await Start();
			else Log.LogInformation("No channel is switched on: the acquisition is not started. Switch a channel on, then start it.");
		}
		var clock = Stopwatch.StartNew();
		long lastFfts = 0;
		try
		{
			while (!cancel.IsCancellationRequested)
			{
				await Task.Delay(1000, cancel);
				var ffts = Interlocked.Read(ref _ffts);
				var rate = Math.Round((ffts - lastFfts) / clock.Elapsed.TotalSeconds, 1);
				lastFfts = ffts;
				clock.Restart();
				var failed = _acquisition is { IsFaulted: true } ? _acquisition.Exception!.InnerException : null;
				if (failed is not null) throw new InvalidOperationException($"The acquisition failed: {failed.Message}", failed);
				Update(s => s.FftsPerSecond = s.IsRunning ? rate : 0);
			}
		}
		catch (OperationCanceledException) { }
		finally { await StopInternal(); }
	}

	public override async Task CloseAsync()
	{
		await StopInternal();
		CloseHardware();
		foreach (var ring in _rings.Concat(_recordingRings)) ring.Dispose();
		_rings = _recordingRings = [];
	}

	// --- settings that survive a restart --------------------------------------------------------------------------
	// (not saved: whether it runs, which is the option auto_start; the generator saves its own, see SignalGenerator)
	private sealed record SavedChannel(bool IsActive, int Range, string? Coupling);
	private sealed record SavedSettings(string DisplayMode, double SampleRate, int FftLength, string FftWindowFunction,
		int FftAveragingDuration, SavedChannel[] Channels, bool RecordData = true);

	public override object? SaveSettings() => Read(s => new SavedSettings(s.DisplayMode, s.SampleRate, s.FftLength, s.FftWindowFunction,
		s.FftAveragingDuration, [.. s.Channels.Select(c => new SavedChannel(c.IsActive, c.Range, c.Coupling))],
		s.RecordData));

	/// <summary>Through the same setters as the actions, which check the values and program the hardware; one that is refused (say, a range that
	/// this unit does not have) does not keep the others from being restored.</summary>
	public override void LoadSettings(JsonElement saved)
	{
		var refused = new List<string>();
		void Restore(string what, JsonElement from, Action<JsonElement> apply)
		{
			if (!from.TryGetProperty(what, out var value) || value.ValueKind == JsonValueKind.Null) return;
			try { apply(value); }
			catch (Exception e) { refused.Add($"{what} ({e.Message})"); }
		}
		Restore("sample_rate", saved, v =>
		{
			var rate = v.GetDouble();
			if (rate <= 0) throw new ArgumentException("The sample rate must be positive");
			Update(s => s.SampleRate = rate);
			UpdateResolutionBandwidth();
		});
		Restore("record_data", saved, v => Update(s => s.RecordData = v.GetBoolean()));
		Restore("fft_length", saved, v => SetFftLength(v.GetInt32()));
		Restore("fft_window_function", saved, v => SetFftWindowFunction(v.GetString()!));
		Restore("fft_averaging_duration", saved, v => SetFftAveragingDuration(v.GetInt32()));
		Restore("display_mode", saved, v => SetDisplayMode(v.GetString()!));
		Restore("channels", saved, list =>
		{
			var channel = 0;
			foreach (var item in list.EnumerateArray().Take(_active.Length)) // fewer channels now: the others' settings are left over
			{
				var c = channel++;
				if (CouplingRefused is null) Restore("coupling", item, v => SetCoupling(c, v.GetString()!));
				if (RangeRefused is null) Restore("range", item, v => SetRange(c, v.GetInt32()));
				Restore("is_active", item, v => SetActive(c, v.GetBoolean()));
			}
		});
		if (refused.Count > 0) Log.LogWarning("Saved settings that were not restored: {Settings}", string.Join("; ", refused));
	}

	// --- actions -------------------------------------------------------------------------------------------------
	[Action]
	public async Task Start()
	{
		if (!AnyChannelActive) throw new ArgumentException("No channel is switched on: switch on at least one channel to start the acquisition");
		Task acquisition;
		lock (_runLock)
		{
			if (_run is not null) return;
			_run = new CancellationTokenSource();
			_began = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
			foreach (var ring in _rings) ring.Clear();
			if (!Restarting) ResetStore(); // a restart for a channel change keeps the averages of the other channels (the new channel was reset by SetChannelActive)
			var token = _run.Token;
			var sink = new AcquisitionSink(Begin, WriteSamples);
			acquisition = _acquisition = Task.Run(() => AcquireAsync(sink, token), CancellationToken.None);
			// an acquisition that ends by itself (not cancelled, no error) has stopped: the state says so
			_ = acquisition.ContinueWith(t => { if (t.IsCompletedSuccessfully && !token.IsCancellationRequested) _ = StopIfCurrent(t); }, TaskScheduler.Default);
		}
		var ready = await Task.WhenAny(_began.Task, acquisition, Task.Delay(TimeSpan.FromSeconds(15)));
		if (ready != _began.Task)
		{
			await StopInternal();
			lock (_runLock) if (ReferenceEquals(_acquisition, acquisition)) _acquisition = null; // refused by Start, not a failure of the device
			throw new InvalidOperationException(acquisition.IsFaulted ? $"The acquisition could not start: {acquisition.Exception!.InnerException!.Message}"
				: acquisition.IsCompleted ? "The acquisition ended before it began" : "The acquisition did not start within 15 s");
		}
		lock (_runLock) _fftTask = Task.Run(() => FftLoop(_run!.Token), CancellationToken.None);
		Update(s => (s.IsRunning, s.StopReason) = (true, null));
	}

	[Action]
	public Task Stop()
	{
		Update(s => s.StopReason = null);
		return StopInternal();
	}

	/// <summary>Says why the acquisition stops by itself (call it before <see cref="AcquireAsync"/> returns): the state's <c>stop_reason</c>, which the
	/// widget shows until the next start, and a warning in the log.</summary>
	protected void StoppedBecause(string reason)
	{
		Log.LogWarning("The acquisition stopped: {Reason}", reason);
		Update(s => s.StopReason = reason);
	}

	private async Task StopIfCurrent(Task acquisition)
	{
		lock (_runLock) if (_run is null || !ReferenceEquals(_acquisition, acquisition)) return;
		await StopInternal();
	}

	/// <summary>Not null: <c>set_range</c> is refused with this reason (a value that is measured has no input range). The driver then also sets an empty
	/// <c>ranges</c> (see <see cref="NoRanges"/>), which tells widgets that there is nothing to choose.</summary>
	protected virtual string? RangeRefused => null;

	/// <summary>Not null: <c>set_coupling</c> is refused with this reason. The driver then also leaves the channels' <c>coupling</c> null.</summary>
	protected virtual string? CouplingRefused => null;

	/// <summary>Not null: <c>set_sample_rate</c> is refused with this reason (the rate comes from somewhere else, such as a camera's frame rate).</summary>
	protected virtual string? SampleRateRefused => null;

	/// <summary>Whether a recording takes this oscilloscope's samples now (its sample rate must not change then).</summary>
	protected bool RecordsData => _recordsThis;

	/// <summary>Whether a driver's samples may be NaN for a missing value (a gap): the spectrum and the display then hold the last number instead, the
	/// recording keeps the NaN. Off by default, since it costs a look at every sample.</summary>
	protected virtual bool SamplesMayBeMissing => false;

	/// <summary>Sets where a channel's axis is: its middle (<paramref name="offset"/>) and how far it reaches from there (<paramref name="range"/>), in
	/// the channel's unit; the range becomes the nearest of <c>ranges</c> that is not smaller (else the largest).</summary>
	protected void SetScale(int channel, double offset, double range)
	{
		CheckChannel(channel);
		var ranges = Read(s => s.Ranges.ToArray());
		var wanted = range * 1000;
		var chosen = ranges.Length == 0 ? (int)Math.Ceiling(wanted) : ranges.Where(r => r >= wanted).DefaultIfEmpty(ranges.Max()).Min();
		Update(s => (s.Channels[channel].Offset, s.Channels[channel].Range) = (offset == 0 ? null : offset, chosen));
		(_offsets[channel], _rangeVolts[channel], _clippedAt[channel]) = ((float)offset, chosen / 1000f, 0);
	}

	private async Task StopInternal()
	{
		Task?[] tasks;
		lock (_runLock)
		{
			if (_run is null) return;
			_run.Cancel();
			tasks = [_acquisition, _fftTask];
			_run = null;
		}
		foreach (var task in tasks)
			try { if (task is not null) await task; } catch (OperationCanceledException) { } catch (Exception e) { Log.LogWarning("Stopping: {Message}", e.Message); }
		if (!Restarting) Update(s => { s.IsRunning = false; s.FftsPerSecond = 0; });
	}

	/// <summary>The ranges this unit has (millivolts; an input takes -range to +range). A channel whose range is not among them is put on the
	/// nearest one that is not smaller (else the largest), so that it never clips more than the user asked for.</summary>
	/// <summary>The ranges cannot be chosen (empty <c>ranges</c> in the state): the axes are set by <see cref="SetScale"/> only. Use it with <see cref="RangeRefused"/>.</summary>
	protected void NoRanges() => Update(s => s.Ranges = []);

	protected void SetRanges(IEnumerable<int> millivolts)
	{
		var ranges = millivolts.Where(r => r > 0).Distinct().Order().ToList();
		if (ranges.Count == 0) throw new ArgumentException("An oscilloscope needs at least one range");
		var changed = new List<int>();
		Update(s =>
		{
			s.Ranges = ranges;
			for (var c = 0; c < s.Channels.Count; c++)
			{
				if (ranges.Contains(s.Channels[c].Range)) continue;
				s.Channels[c].Range = ranges.FirstOrDefault(r => r >= s.Channels[c].Range, ranges[^1]);
				changed.Add(c);
			}
		});
		foreach (var c in changed) _rangeVolts[c] = Read(s => s.Channels[c].Range) / 1000f;
	}

	/// <summary>Whether at least one channel is switched on (without one there is nothing to acquire).</summary>
	protected bool AnyChannelActive => _active.Any(a => a);

	/// <summary>A driver sets this while it stops and starts the acquisition by itself (a channel changed), so that the state does not say
	/// "stopped" for a moment and the start/stop button does not flash.</summary>
	protected volatile bool Restarting;

	[Action]
	public void SetRange(int channel, int range)
	{
		if (RangeRefused is { } why) throw new NotSupportedException(why);
		if (range <= 0) throw new ArgumentException("The range must be positive");
		var ranges = Read(s => s.Ranges.ToArray());
		if (ranges.Length > 0 && !ranges.Contains(range)) throw new ArgumentException($"The range {range} mV does not exist on this oscilloscope; use one of {string.Join(", ", ranges)} (mV)");
		Update(s => s.Channels[CheckChannel(channel)].Range = range);
		_rangeVolts[channel] = range / 1000f;
		_clippedAt[channel] = 0; // a new range: what clipped before says nothing about it
		ApplyChannel(channel);
	}

	[Action]
	public void SetActive(int channel, bool isActive)
	{
		CheckChannel(channel);
		if (_recordsThis && _active[channel] != isActive) // its file would end early, and all channels are cut to the shortest
			throw new InvalidOperationException("Not while a recording takes this oscilloscope's data: the channels of a recording stay as they started");
		_clippedAt[channel] = 0; // switched off (or on): the meter starts afresh
		Update(s => s.Channels[channel].IsActive = isActive);
		_active[channel] = isActive;
		if (isActive) { _rings[channel].Clear(); ResetStore(channel); }
		ApplyChannel(channel);
	}

	[Action]
	public void SetCoupling(int channel, string coupling)
	{
		if (CouplingRefused is { } why) throw new NotSupportedException(why);
		if (coupling is not ("AC" or "DC")) throw new ArgumentException($"Invalid coupling '{coupling}' (AC or DC)");
		Update(s => s.Channels[CheckChannel(channel)].Coupling = coupling);
		ApplyChannel(channel);
	}

	/// <summary>Samples per second and channel (the spectrum goes up to half of it); the hardware may take a rate close by, which the state then
	/// shows. A running acquisition restarts with it.</summary>
	[Action]
	public async Task SetSampleRate(double sampleRate)
	{
		if (SampleRateRefused is { } why) throw new NotSupportedException(why);
		if (!(sampleRate > 0) || double.IsInfinity(sampleRate)) throw new ArgumentException("The sample rate must be positive");
		if (_recordsThis) throw new InvalidOperationException("Not while a recording takes this oscilloscope's data: a recording has one sample rate");
		var wasRunning = Read(s => s.IsRunning);
		if (wasRunning) await StopInternal();
		Update(s => s.SampleRate = sampleRate);
		UpdateResolutionBandwidth();
		if (wasRunning) await Start();
	}

	[Action]
	public void SetFftLength(int length)
	{
		if (length < 64 || length > (1 << 22) || (length & (length - 1)) != 0) throw new ArgumentException("The length must be a power of two between 64 and 4194304");
		RebuildFft(length, Read(s => s.FftWindowFunction));
		Update(s => s.FftLength = length);
	}

	[Action]
	public void SetFftWindowFunction(string windowFunction)
	{
		WindowFunction.Create(windowFunction, 8); // says what is wrong with the name
		RebuildFft(_n, windowFunction);
		Update(s => s.FftWindowFunction = windowFunction);
	}

	/// <summary>How long the spectrum is averaged over, in milliseconds: 0 no averaging, -1 everything since the last reset (<c>reset_fft_storage</c>).</summary>
	[Action]
	public void SetFftAveragingDuration(int duration)
	{
		if (duration < -1) throw new ArgumentException("The averaging duration must be 0 or more milliseconds, or -1 for everything since the last reset");
		_averagingMs = duration;
		Update(s => s.FftAveragingDuration = duration);
	}

	[Action]
	public void SetDisplayMode(string mode)
	{
		if (mode is not ("time" or "fft")) throw new ArgumentException($"Invalid mode '{mode}' (time or fft)");
		Update(s => s.DisplayMode = mode);
		Interlocked.Increment(ref _version);
	}

	[Action]
	public void ResetFftStorage() => ResetStore();

	/// <summary>The averaged spectrum of a channel in dBV (rms, the scale of the display stream: a sine of 1 V rms reads 0 dBV, whatever the length, rate and window; noise reads its power in
	/// <c>fft_resolution_bandwidth</c>) between two frequencies (Hz; 0 for both: all of it), as an array of two rows: frequencies and values
	/// (float32; a Python script gets a numpy array, <c>frequencies, values = scope.get_fft(0, 0, 0)</c>).</summary>
	[Action]
	public NdArray GetFft(int channel, double fMin, double fMax)
	{
		CheckChannel(channel);
		if (_dt == 0) return NdArray.Of<float>([], 2, 0);
		var (frequencies, values) = Spectrum(channel);
		var df = 1 / (_n * _dt);
		var from = fMin <= 0 ? 0 : Math.Clamp((int)Math.Ceiling(fMin / df), 0, values.Length - 1);
		var to = fMax <= 0 ? values.Length - 1 : Math.Clamp((int)Math.Floor(fMax / df), from, values.Length - 1);
		var count = to + 1 - from;
		if (2L * count * sizeof(float) > NdArray.MaxBytes)
			throw new ArgumentException($"{count} frequencies are {NdArray.Megabytes(2L * count * sizeof(float))}, more than one call can return ({NdArray.Megabytes(NdArray.MaxBytes)}): ask for a narrower range (f_min, f_max)");
		var rows = new float[2 * count];
		frequencies.AsSpan(from, count).CopyTo(rows);
		values.AsSpan(from, count).CopyTo(rows.AsSpan(count));
		return NdArray.Of<float>(rows, 2, count);
	}

	/// <summary>Checks the FFT against a plain DFT of random data; returns the largest relative deviation.</summary>
	[Action]
	public double FftSelfTest(int length = 256)
	{
		var rnd = new Random(7);
		var x = new float[length];
		for (var i = 0; i < length; i++) x[i] = (float)(rnd.NextDouble() - 0.5);
		var power = new float[length / 2 + 1];
		var real = FftFactory.Create(length, Log);
		using var _ = real as IDisposable;
		x.CopyTo(real.Input);
		real.Power(power, 1);
		double worst = 0;
		for (var k = 0; k <= length / 2; k++)
		{
			double re = 0, im = 0;
			for (var t = 0; t < length; t++) { re += x[t] * Math.Cos(2 * Math.PI * k * t / length); im -= x[t] * Math.Sin(2 * Math.PI * k * t / length); }
			var expected = re * re + im * im;
			worst = Math.Max(worst, Math.Abs(power[k] - expected) / Math.Max(expected, 1e-3));
		}
		return worst;
	}

	private int CheckChannel(int channel) => channel >= 0 && channel < _active.Length ? channel : throw new ArgumentException($"There is no channel {channel} (0 to {_active.Length - 1})");

	// --- the pipeline --------------------------------------------------------------------------------------------
	private void Begin(double sampleIntervalSeconds)
	{
		if (_began.Task.IsCompleted && sampleIntervalSeconds != _dt) // a new rate within a run: what was averaged and buffered at the old one goes
		{
			ResetStore();
			foreach (var ring in _rings) ring.RequestReset();
		}
		_dt = sampleIntervalSeconds;
		Array.Clear(_peakNow);
		Array.Clear(_peakLast);
		Array.Clear(_peakSamples);
		Array.Clear(_clippedAt);
		// 12 significant digits: 1 / (1 / 2e5) is 199999.99999999997, and the rate asked for should read back as it was asked
		Update(s => s.SampleRate = double.Parse((1 / sampleIntervalSeconds).ToString("G12", System.Globalization.CultureInfo.InvariantCulture), System.Globalization.CultureInfo.InvariantCulture));
		UpdateResolutionBandwidth();
		_began.TrySetResult();
	}

	private void WriteSamples(int channel, ReadOnlySpan<float> samples)
	{
		if (channel < 0 || channel >= _active.Length || !_active[channel]) return;
		var raw = samples;
		if (SamplesMayBeMissing) samples = Filled(channel, samples);
		if (!_rings[channel].Write(samples))
		{
			_rings[channel].RequestReset(); // the FFT lags: it drops what has piled up and goes on with the newest
			_rings[channel].Write(samples);
			Update(s => s.Overruns++);
		}
		Peak(channel, samples);
		lock (_traceLock)
		{
			var trace = _trace[channel];
			var position = (int)(_traceWritten[channel] % TraceCapacity);
			var first = Math.Min(samples.Length, TraceCapacity - position);
			samples[..first].CopyTo(trace.AsSpan(position, first));
			samples[first..].CopyTo(trace.AsSpan(0, samples.Length - first));
			_traceWritten[channel] += samples.Length;
		}
		if (_recording && !_recordingRings[channel].Write(raw))
		{
			Update(s => s.RecordingOverruns++); // data is lost: say so, loudly, but not for every block
			if (DateTime.UtcNow - _lastOverrunLog > TimeSpan.FromSeconds(5))
			{
				_lastOverrunLog = DateTime.UtcNow;
				Log.LogError("The recording cannot keep up (channel {Channel}): samples are lost", channel + 1);
			}
		}
		Interlocked.Increment(ref _version);
	}

	/// <summary>The samples with each NaN replaced by the number before it (the spectrum and the display take no NaN); the samples themselves when
	/// there is none. Called on the acquisition's thread only.</summary>
	private ReadOnlySpan<float> Filled(int channel, ReadOnlySpan<float> samples)
	{
		var gap = -1;
		for (var i = 0; i < samples.Length; i++) if (float.IsNaN(samples[i])) { gap = i; break; }
		if (gap < 0)
		{
			if (samples.Length > 0) _held[channel] = samples[^1];
			return samples;
		}
		if (_filled.Length < samples.Length) _filled = new float[samples.Length];
		var filled = _filled.AsSpan(0, samples.Length);
		samples.CopyTo(filled);
		var last = gap == 0 ? _held[channel] : samples[gap - 1];
		for (var i = gap; i < filled.Length; i++)
			if (float.IsNaN(filled[i])) filled[i] = last;
			else last = filled[i];
		_held[channel] = last;
		return filled;
	}

	private void RebuildFft(int length, string window)
	{
		_parameters.EnterWriteLock();
		try
		{
			_n = length;
			(_fft as IDisposable)?.Dispose();
			_fft = FftFactory.Create(length, Log);
			_window = WindowFunction.Create(window, length);
			double sum = 0, squares = 0;
			foreach (var w in _window) { sum += w; squares += (double)w * w; }
			_windowSum = sum;
			_windowBandwidth = length * squares / (sum * sum);
			ResetStore();
		}
		finally { _parameters.ExitWriteLock(); }
		Update(s => s.FftEngine = _fft is PffftRealFft ? "pffft" : "managed");
		UpdateResolutionBandwidth();
	}

	private double _windowSum = 1, _windowBandwidth = 1; // the window's sum (its gain for a tone) and its equivalent noise bandwidth in bins

	private void UpdateResolutionBandwidth()
	{
		if (_n == 0) return;
		var rate = Read(s => s.SampleRate); // what was asked for, and once the acquisition runs what the hardware took
		Update(s => s.FftResolutionBandwidth = double.Parse((_windowBandwidth * rate / _n).ToString("G12", System.Globalization.CultureInfo.InvariantCulture), System.Globalization.CultureInfo.InvariantCulture));
	}

	private void ResetStore(int? channel = null)
	{
		lock (_storeLock)
		{
			if (_store.Length != _active.Length) _store = new double[_active.Length][];
			for (var c = 0; c < _store.Length; c++)
			{
				if (channel is not null && channel != c) continue;
				_store[c] = new double[_n / 2 + 1];
				_acquired[c] = 0;
			}
		}
		Interlocked.Increment(ref _version);
	}

	private const int SpectraPerSecond = 20;
	private const int CatchUpBlocks = 4; // more samples than this many blocks waiting: whole blocks, no overlap

	private void FftLoop(CancellationToken cancel)
	{
		var power = new float[0];
		while (!cancel.IsCancellationRequested)
		{
			var worked = 0;
			_parameters.EnterReadLock();
			try
			{
				var n = _n;
				if (power.Length != n / 2 + 1) power = new float[n / 2 + 1];
				// V rms²: a sine of amplitude A gives |X| = A/2 x sum(w) at its bin, so 2 |X|² / sum(w)² = A²/2 (DC and Nyquist have no mirror: halved)
				var factor = (float)(2 / (_windowSum * _windowSum));
				// Blocks overlap by half (Welch): the window weights the samples near a block's edges almost to zero, so whole blocks after each
				// other leave much of the signal out, and an averaged spectrum gets about twice the averages from the same data. At a low sample rate
				// (a camera's frames: 8192 samples at 400 Hz take 20 s) more: a new spectrum every 1/20 s from the newest n samples. A channel
				// whose samples pile up (the FFT does not keep up) takes whole blocks until it has caught up, as before.
				var hop = Math.Max(1, n / 2);
				if (_dt > 0) hop = (int)Math.Clamp(Math.Round(1 / (_dt * SpectraPerSecond)), 1, hop);
				for (var c = 0; c < _active.Length; c++)
				{
					var available = _active[c] ? _rings[c].Available : 0;
					if (available < n) continue;
					var step = available > (long)CatchUpBlocks * n ? n : hop;
					_rings[c].ReadWindowed(_fft.Input, _window, step);
					_fft.Power(power, factor);
					power[0] *= 0.5f;
					power[n / 2] *= 0.5f;
					var weight = 1.0 / (_acquired[c] + 1);
					if (_averagingMs == 0) weight = 1;
					else if (_averagingMs > 0) weight = Math.Max(weight, 1 - Math.Exp(-_dt * step / (_averagingMs / 1000.0)));
					lock (_storeLock)
					{
						var store = _store[c];
						for (var k = 0; k < power.Length; k++)
						{
							store[k] = store[k] * (1 - weight) + power[k] * weight;
						}
						_acquired[c]++;
					}
					worked++;
				}
			}
			finally { _parameters.ExitReadLock(); }
			if (worked > 0) { Interlocked.Increment(ref _version); Interlocked.Add(ref _ffts, worked); }
			else Thread.Sleep(1);
		}
	}

	/// <summary>The stored spectrum of a channel in dBV with its frequency axis.</summary>
	private (float[] Frequencies, float[] Values) Spectrum(int channel)
	{
		double[] copy;
		int n;
		lock (_storeLock) { n = _n; copy = (double[])_store[channel].Clone(); }
		var df = 1 / (n * _dt);
		var f = new float[copy.Length];
		var v = new float[copy.Length];
		for (var k = 0; k < copy.Length; k++)
		{
			f[k] = (float)(k * df);
			v[k] = (float)(10 * Math.Log10(Math.Max(copy[k], 1e-30)));
		}
		return (f, v);
	}

	// --- the display stream --------------------------------------------------------------------------------------
	/// <summary>The level meter: the largest |sample| of the block joins the current window; a full window becomes the previous one.
	/// One pass over the block with SIMD (the samples are touched anyway for the rings).</summary>
	private void Peak(int channel, ReadOnlySpan<float> samples)
	{
		var max = 0f;
		var i = 0;
		var offset = _offsets[channel]; // the meter counts from the middle of the axis
		if (Vector.IsHardwareAccelerated && samples.Length >= Vector<float>.Count)
		{
			var acc = Vector<float>.Zero;
			var middle = new Vector<float>(offset);
			var vectors = MemoryMarshal.Cast<float, Vector<float>>(samples);
			foreach (var v in vectors) acc = Vector.Max(acc, Vector.Abs(v - middle));
			for (var k = 0; k < Vector<float>.Count; k++) max = Math.Max(max, acc[k]);
			i = vectors.Length * Vector<float>.Count;
		}
		for (; i < samples.Length; i++) max = Math.Max(max, Math.Abs(samples[i] - offset));
		_peakNow[channel] = Math.Max(_peakNow[channel], max);
		if (max >= ClipThreshold * _rangeVolts[channel]) _clippedAt[channel] = Stopwatch.GetTimestamp();
		_peakSamples[channel] += samples.Length;
		if (_dt > 0 && _peakSamples[channel] >= PeakWindowSeconds / _dt)
		{
			_peakLast[channel] = _peakNow[channel];
			_peakNow[channel] = 0;
			_peakSamples[channel] = 0;
		}
	}

	private sealed class DisplaySource(OscilloscopeBase<TOptions, TState> owner) : IStreamSource
	{
		public long LatestSequence => Interlocked.Read(ref owner._version);
		public StreamFrame? Render(StreamParameters parameters, long afterSequence) => owner.RenderDisplay(parameters, afterSequence);
	}

	private StreamFrame? RenderDisplay(StreamParameters parameters, long after)
	{
		var version = Interlocked.Read(ref _version);
		if (version <= after || _dt == 0) return null;
		var mode = parameters.Text("mode") ?? Read(s => s.DisplayMode);
		var maxPoints = (int)parameters.Number("max_points", DefaultDisplayPoints);
		var channels = Enumerable.Range(0, _active.Length).Where(c => _active[c]).ToList();
		var columns = new List<float[]>();
		double xMin, xMax, from = double.NegativeInfinity, to = double.PositiveInfinity;
		double decimatedMin = 0, decimatedMax = 0;
		var envelope = false;
		if (mode == "fft")
		{
			(xMin, xMax) = (0, 1 / (2 * _dt));
			(from, to) = (parameters.Number("x_min", xMin), parameters.Number("x_max", xMax));
			foreach (var c in channels.ToList())
			{
				if (_acquired[c] == 0) { channels.Remove(c); continue; }
				var (_, values) = Spectrum(c);
				var (data, lo, hi, env) = Decimation.Decimate(values, xMin, xMax, from, to, maxPoints);
				columns.Add(data);
				(decimatedMin, decimatedMax, envelope) = (lo, hi, env);
			}
		}
		else
		{
			var length = Read(s => s.FftLength);
			(xMin, xMax) = (0, (length - 1) * _dt);
			(from, to) = (parameters.Number("x_min", xMin), parameters.Number("x_max", xMax));
			// only what was acquired (the newest at the right end): a trace longer than the time since the start is not padded with zeros, the
			// meta's x_min says where the data begins (at 200 samples a second, the 8192 of a trace take 41 s to fill)
			int count;
			lock (_traceLock) count = channels.Count == 0 ? 0 : (int)Math.Min(channels.Min(c => _traceWritten[c]), length);
			if (count < 2) return null;
			foreach (var c in channels)
			{
				var signal = new float[count];
				lock (_traceLock)
				{
					var start = _traceWritten[c] - count;
					for (var i = 0; i < count; i++) signal[i] = _trace[c][(start + i) % TraceCapacity];
				}
				var (data, lo, hi, env) = Decimation.Decimate(signal, xMin + (length - count) * _dt, xMax, from, to, maxPoints);
				columns.Add(data);
				(decimatedMin, decimatedMax, envelope) = (lo, hi, env);
			}
		}
		if (columns.Count == 0) return null;
		var bytes = new byte[columns.Sum(c => c.Length) * sizeof(float)];
		var offset = 0;
		foreach (var column in columns)
		{
			Buffer.BlockCopy(column, 0, bytes, offset, column.Length * sizeof(float));
			offset += column.Length * sizeof(float);
		}
		// the meta is documented with the oscilloscope profile (python/src/laborchestra/profiles/standard.py, DISPLAY_STREAM): change both
		return new StreamFrame(version, new()
		{
			["mode"] = mode, ["dtype"] = "<f4", ["shape"] = new List<object?> { columns.Count, columns[0].Length },
			// what the data covers (the points are evenly spaced from x_min to x_max), and the whole axis
			["x_min"] = decimatedMin, ["x_max"] = decimatedMax, ["x_extent"] = new List<object?> { xMin, xMax },
			["x_unit"] = mode == "fft" ? "Hz" : "s", ["unit"] = mode == "fft" ? "dBV" : "V",
			["length"] = columns[0].Length, ["channels"] = channels.Cast<object?>().ToList(), ["envelope"] = envelope,
			["sample_rate"] = 1 / _dt, ["fft_length"] = _n, ["resolution_bandwidth"] = _windowBandwidth / (_n * _dt),
			// the largest |sample| of the last 0.1 to 0.2 s per channel (mV, like the channel's range), for the level meter beside the channel buttons
			["peaks"] = channels.Select(c => (object?)(1000.0 * Math.Max(_peakNow[c], _peakLast[c]))).ToList(),
			// seconds since the signal last reached the range (null: not since the start or the last change of the range)
			["clipped_ago"] = channels.Select(c => _clippedAt[c] == 0 ? null : (object?)Stopwatch.GetElapsedTime(_clippedAt[c]).TotalSeconds).ToList(),
		}, bytes);
	}

	// --- recording -----------------------------------------------------------------------------------------------
	/// <summary>Whether recordings take this oscilloscope's samples and spectra (false: only watched; its state is recorded either way).
	/// Applies from the next recording.</summary>
	[Action]
	public void SetRecordData(bool record)
	{
		if (_inRecording) throw new InvalidOperationException("Not while recording: it applies to whole recordings");
		Update(s => s.RecordData = record);
	}

	private volatile bool _recordsThis, _inRecording; // whether a recording takes our data; whether one runs at all

	public override Task OnRecordingStartAsync(IRecordingSession session)
	{
		_inRecording = true;
		_recordsThis = Read(s => s.RecordData);
		if (!_recordsThis) return Task.CompletedTask;
		var channels = _active.Select((a, c) => (a, c)).Where(t => t.a).Select(t => t.c).ToList();
		_writers = new NpyWriter<float>?[_active.Length];
		_writerTasks = [];
		_writersStop = new CancellationTokenSource();
		foreach (var c in channels)
		{
			_writers[c] = new NpyWriter<float>(session.CreateFile($"{Id}_C{c}.npy"));
			_recordingRings[c].Clear();
		}
		_recording = true;
		var stop = _writersStop.Token;
		_writerTasks = channels.Select(c => Task.Factory.StartNew(() => WriterLoop(c, stop), TaskCreationOptions.LongRunning)).ToArray();
		Update(s => s.IsRecording = true);
		return Task.CompletedTask;
	}

	private void WriterLoop(int channel, CancellationToken stop)
	{
		var ring = _recordingRings[channel];
		var block = new float[1 << 20];
		var writer = _writers[channel]!;
		while (true)
		{
			var stopping = stop.IsCancellationRequested;
			var available = ring.Available;
			if (available < 300_000 && !stopping) { Thread.Sleep(1); continue; } // large writes: the disk likes them
			if (available == 0) break;
			var count = ring.Read(block);
			writer.Write(block.AsSpan(0, count));
		}
	}

	public override async Task OnRecordingStopAsync(IRecordingSession session)
	{
		_inRecording = false;
		if (!_recordsThis) return;
		_recordsThis = false;
		_recording = false;
		_writersStop?.Cancel();
		await Task.WhenAll(_writerTasks);
		// each channel has its own writer thread, which stop at slightly different samples: all channels get the length of the shortest
		var common = _writers.Where(w => w is not null).Select(w => w!.Count).DefaultIfEmpty(0).Min();
		var lengths = new List<long>();
		for (var c = 0; c < _writers.Length; c++)
		{
			if (_writers[c] is not { } writer) continue;
			lengths.Add(writer.Count);
			writer.TrimTo(common);
			writer.Dispose();
			_writers[c] = null;
			if (_acquired[c] == 0) continue;
			using var spectrum = new NpyWriter<float>(session.CreateFile($"{Id}_F{c}.npy")); // the averaged spectrum at the end, in dBV
			spectrum.Write(Spectrum(c).Values);
		}
		if (lengths.Distinct().Count() > 1) Log.LogDebug("The channel writers ended at different samples ({Lengths}); all were cut to {Common}", string.Join(", ", lengths), common);
		using (var axis = new NpyWriter<float>(session.CreateFile($"{Id}_f.npy"))) axis.Write(Spectrum(0).Frequencies); // frequencies of the spectra
		Update(s => s.IsRecording = false);
	}
}

/// <summary>An oscilloscope whose state is the profile's (<see cref="OscilloscopeState"/>); derive from
/// <see cref="OscilloscopeBase{TOptions, TState}"/> with a subclass of it to add fields of your own.</summary>
public abstract class OscilloscopeBase<TOptions> : OscilloscopeBase<TOptions, OscilloscopeState> where TOptions : OscilloscopeOptions, new();
