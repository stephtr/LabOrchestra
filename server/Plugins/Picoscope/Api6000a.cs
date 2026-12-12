using System.Runtime.InteropServices;
using System.Text;
using DriverImports;
using PicoAction = DriverImports.Action;
using ProbeRange = PicoConnectProbes.PicoConnectProbes.PicoConnectProbeRange;

namespace LabOrchestra.Plugins.Picoscope;

/// <summary>The PicoScope 6000 (6000E) and 3000E series, driver library ps6000a. Its streaming differs from the older series: the application
/// registers buffers (an action says whether to clear the old ones), asks for the latest values as an array of structures, one per channel,
/// and when the registered buffers are full the driver answers "waiting for data buffers" until they are registered again.
/// <b>Written from Pico's C# examples and untested on a unit.</b></summary>
internal sealed unsafe class Api6000a : IPicoApi
{
	private const DeviceResolution Resolution = DeviceResolution.PICO_DR_8BIT; // all channels at the full rate
	private const uint WaitingForDataBuffers = 0x197, NoSamplesAvailable = 0x25;

	public string LibraryName => "ps6000a";

	static Api6000a()
	{
		// the driver reads and writes these as packed C structures; a different size would corrupt memory, so refuse to run
		if (sizeof(StreamingDataInfo) != 30 || sizeof(StreamingDataTriggerInfo) != 12)
			throw new InvalidOperationException($"The layout of the streaming structures is wrong ({sizeof(StreamingDataInfo)} and {sizeof(StreamingDataTriggerInfo)} bytes, expected 30 and 12)");
	}

	private readonly bool[] _enabled = new bool[8];
	private readonly short[]?[] _buffers = new short[8][];

	// The library's own functions with an in/out size or interval, which the wrapper of the examples declares as plain "out".
	[DllImport("ps6000a", EntryPoint = "ps6000aEnumerateUnits")]
	private static extern uint EnumerateUnits(out short count, StringBuilder serials, ref short serialLength);

	[DllImport("ps6000a", EntryPoint = "ps6000aRunStreaming")]
	private static extern uint RunStreamingNative(short handle, ref double sampleInterval, uint sampleIntervalTimeUnits, ulong maxPreTriggerSamples, ulong maxPostTriggerSamples, short autoStop, ulong downSampleRatio, RatioMode downSampleRatioMode);

	[DllImport("ps6000a", EntryPoint = "ps6000aChangePowerSource")]
	private static extern uint ChangePowerSourceNative(short handle, uint powerState);

	public uint Open(out short handle, string? serial) =>
		(uint)PS6000a.OpenUnit(out handle, serial is null ? null! : new StringBuilder(serial), Resolution);

	public IEnumerable<string> Serials()
	{
		var text = new StringBuilder(2048);
		var length = (short)text.Capacity;
		EnumerateUnits(out _, text, ref length);
		return text.ToString().Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
	}

	public string? Variant(short handle)
	{
		var text = new StringBuilder(64);
		return PS6000a.GetUnitInfo(handle, text, (short)text.Capacity, out _, InfoType.VariantInfo) == StandardDriverStatusCode.Ok ? text.ToString() : null;
	}

	public uint AfterOpen(short handle) => 0;

	public uint ChangePowerSource(short handle, uint status) => ChangePowerSourceNative(handle, status);

	public uint SetChannel(short handle, int channel, bool enabled, bool dc, int rangeInMillivolts)
	{
		uint status;
		if (enabled)
			status = (uint)PS6000a.SetChannelOn(handle, (Channel)channel, dc ? Coupling.DC : Coupling.AC, (ProbeRange)PicoRanges.Index(rangeInMillivolts, 10), 0.0, BandwidthLimiter.BW_FULL);
		else
			status = (uint)PS6000a.SetChannelOff(handle, (Channel)channel);
		if (status == 0) _enabled[channel] = enabled;
		return status;
	}

	public uint MaximumValue(short handle, out short value)
	{
		var status = (uint)PS6000a.GetAdcLimits(handle, Resolution, out _, out value);
		return status;
	}

	public uint SetDataBuffer(short handle, int channel, short[] buffer)
	{
		_buffers[channel] = buffer;
		return _enabled[channel] ? Register(handle, channel, buffer) : 0; // only enabled channels take a buffer
	}

	// The first buffer of a set clears what was registered before; the others are added.
	private uint Register(short handle, int channel, short[] buffer)
	{
		var action = channel == FirstEnabled() ? PicoAction.PICO_CLEAR_ALL | PicoAction.PICO_ADD : PicoAction.PICO_ADD;
		return (uint)PS6000a.SetDataBuffer(handle, (Channel)channel, buffer, buffer.Length, DataType.PICO_INT16_T, 0, RatioMode.PICO_RATIO_MODE_RAW, action);
	}

	private int FirstEnabled() => Array.IndexOf(_enabled, true);

	public uint DisableTrigger(short handle) => (uint)PS6000a.SetSimpleTrigger(handle, 0, Channel.ChannelA, 0, TriggerDirection.Above, 0, 0);

	public uint RunStreaming(short handle, ref uint sampleIntervalNanoseconds, uint bufferLength)
	{
		var interval = (double)sampleIntervalNanoseconds;
		var status = RunStreamingNative(handle, ref interval, (uint)PicoTimeUnits.ns, 0, bufferLength, 0, 1, RatioMode.PICO_RATIO_MODE_RAW);
		if (status == 0) sampleIntervalNanoseconds = (uint)Math.Max(1, Math.Round(interval));
		return status;
	}

	public uint GetLatestValues(short handle, StreamingReady callback)
	{
		var infos = stackalloc StreamingDataInfo[8];
		var count = 0;
		for (var c = 0; c < _enabled.Length; c++)
			if (_enabled[c]) infos[count++] = new StreamingDataInfo((Channel)c, RatioMode.PICO_RATIO_MODE_RAW, DataType.PICO_INT16_T, 0, 0, 0, 0);
		if (count == 0) return 0;
		var trigger = new StreamingDataTriggerInfo(0, 0, 0);
		var status = (uint)PS6000a.GetStreamingLatestValues(handle, (IntPtr)infos, (ulong)count, ref trigger);
		if (status is not (0 or WaitingForDataBuffers or NoSamplesAvailable)) return status;
		var samples = infos[0].NoOfSamples;
		if (samples > 0)
		{
			for (var i = 1; i < count; i++)
				if (infos[i].NoOfSamples != samples || infos[i].StartIndex != infos[0].StartIndex)
					throw new InvalidOperationException("The channels of the stream are not in step (different sample counts reported by the PicoSDK)");
			callback(samples, (uint)infos[0].StartIndex, trigger.AutoStop != 0);
		}
		if (status == WaitingForDataBuffers)
		{
			// the registered buffers are full and were just read: register them again so that the stream goes on
			for (var c = 0; c < _enabled.Length; c++)
				if (_enabled[c] && _buffers[c] is { } buffer)
				{
					var again = Register(handle, c, buffer);
					if (again != 0) return again;
				}
		}
		return 0;
	}

	public uint Stop(short handle) => (uint)PS6000a.Stop(handle);
	public uint Close(short handle) => (uint)PS6000a.CloseUnit(handle);

	// the 6000a library has no GetChannelInformation (as far as the wrapper shows); 6000E units take 10 mV to 20 V at 1 MOhm
	public int[]? Ranges(short handle) => null;
	public int[] SeriesRanges => PicoRanges.UpTo(10);

	public bool HasSignalGenerator => false;
	public uint SetSignal(short handle, double frequency, uint peakToPeakMicrovolts) => throw new NotSupportedException("The signal generator of the 6000a series is not supported");
}
