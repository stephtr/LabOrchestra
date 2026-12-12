using LabOrchestra.Sdk.Oscilloscopes;
using LabOrchestra.Sdk;

namespace LabOrchestra.Plugins.Picoscope;

/// <summary>A PicoSDK driver library that is not there: a unit whose model is chosen by the serial number ("MODEL-3204A", "MODEL-6824E") and
/// that streams a sine wave. It runs the real <see cref="PicoscopeBase"/> (open, model, channels, buffers, the polling loop, restarts) without
/// hardware, so that the tests can check the parts of the drivers that do not depend on the unit.</summary>
internal sealed class FakePicoApi : IPicoApi
{
	private string _model = "3406B";
	private readonly bool[] _enabled = new bool[8];
	private readonly short[]?[] _buffers = new short[8][];
	private readonly int[] _range = new int[8];
	private long _delivered;
	private double _intervalNs = 100;
	private DateTime _started;

	public string LibraryName => "fake";
	public uint Open(out short handle, string? serial)
	{
		handle = 1;
		if (serial?.StartsWith("MODEL-") == true) _model = serial["MODEL-".Length..];
		return 0;
	}

	public IEnumerable<string> Serials() => ["MODEL-3406B", "MODEL-3204A", "MODEL-6824E"];
	public string? Variant(short handle) => _model;
	public uint AfterOpen(short handle) => 0;
	public uint ChangePowerSource(short handle, uint status) => status;

	public uint SetChannel(short handle, int channel, bool enabled, bool dc, int rangeInMillivolts)
	{
		if (channel >= PicoModels.Channels(_model)) return 0x10; // PICO_INVALID_CHANNEL: a unit does not know channels it does not have
		_enabled[channel] = enabled;
		_range[channel] = rangeInMillivolts;
		return 0;
	}

	public uint MaximumValue(short handle, out short value) { value = 32767; return 0; }
	public uint SetDataBuffer(short handle, int channel, short[] buffer) { _buffers[channel] = buffer; return 0; }
	public uint DisableTrigger(short handle) => 0;

	public uint RunStreaming(short handle, ref uint sampleIntervalNanoseconds, uint bufferLength)
	{
		_intervalNs = sampleIntervalNanoseconds;
		_delivered = 0;
		_started = DateTime.UtcNow;
		return 0;
	}

	public uint GetLatestValues(short handle, StreamingReady callback)
	{
		var due = (long)((DateTime.UtcNow - _started).TotalMilliseconds * 1e6 / _intervalNs) - _delivered;
		var first = _buffers.FirstOrDefault(b => b is not null);
		if (due < 1000 || first is null) return 0;
		var count = (int)Math.Min(due, 8192);
		var length = first.Length;
		var start = (int)(_delivered % length);
		count = Math.Min(count, length - start); // the buffer wraps: one piece at a time
		for (var c = 0; c < _enabled.Length; c++)
			if (_enabled[c] && _buffers[c] is { } buffer)
				for (var i = 0; i < count; i++)
					buffer[start + i] = (short)(16000 * Math.Sin(2 * Math.PI * 100_000 * (c + 1) * (_delivered + i) * _intervalNs * 1e-9));
		_delivered += count;
		callback(count, (uint)start, false);
		return 0;
	}

	public uint Stop(short handle) => 0;
	public uint Close(short handle) => 0;
	// a 3406B lists its ranges (20 mV to 20 V, as the real one does), the other models say nothing (the series' table is used)
	public int[]? Ranges(short handle) => _model == "3406B" ? [20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000] : null;
	public int[] SeriesRanges => PicoRanges.UpTo(11);
	public bool HasSignalGenerator => false;
	public uint SetSignal(short handle, double frequency, uint peakToPeakMicrovolts) => throw new NotSupportedException();
}

/// <summary>A PicoScope without the PicoSDK, for the tests of the drivers: pick a model with the serial number (MODEL-3204A has two channels).</summary>
[OptionChoices(nameof(PicoscopeOptions.Serial), nameof(FindUnits))]
[Profile("frequency_generator", 1, At = nameof(OscilloscopeState.Generator))]
[Driver("picoscope_test_unit", Title = "PicoScope test unit", Category = "example", Description = "A simulated PicoScope that runs the real PicoScope driver code without the PicoSDK: the model comes from the serial number.", Widget = "oscilloscope")]
public sealed class PicoscopeTestUnit : PicoscopeBase
{
	public static IEnumerable<Choice> FindUnits() => new FakePicoApi().Serials().Select(s => new Choice(s, $"Test unit · {s}"));
	internal override IPicoApi Api { get; } = new FakePicoApi();
	protected override bool DeclaresGenerator => true;

	[Action]
	public void SetFrequency(int channel, double frequency) => SetGenerator(channel, frequency: frequency);

	[Action]
	public void SetPower(int channel, double power) => SetGenerator(channel, power: power);

	[Action]
	public void SetOn(int channel, bool isOn) => SetGenerator(channel, isOn: isOn);
}
