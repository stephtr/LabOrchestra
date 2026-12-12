using System.Text;
using PS3000AImports;

namespace LabOrchestra.Plugins.Picoscope;

/// <summary>The PicoScope 3000A series (flat API like the 5000a): streaming into 16 bit buffers, a signal generator on most models.</summary>
internal sealed class Api3000a : IPicoApi
{
	public string LibraryName => "ps3000a";

	public uint Open(out short handle, string? serial) => Imports.OpenUnit(out handle, serial is null ? null! : new StringBuilder(serial));

	public uint AfterOpen(short handle) => 0; // 8 bit, fixed

	public string? Variant(short handle)
	{
		var text = new StringBuilder(64);
		var status = Imports.GetUnitInfo(handle, text, (short)text.Capacity, out _, (int)PicoStatus.PicoInfo.PICO_VARIANT_INFO);
		return status == 0 ? text.ToString() : null;
	}

	public IEnumerable<string> Serials()
	{
		var text = new StringBuilder(2048);
		var length = (short)text.Capacity;
		Imports.EnumerateUnits(out _, text, ref length);
		return text.ToString().Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
	}

	public uint ChangePowerSource(short handle, uint status) => Imports.ChangePowerSource(handle, status);

	public uint SetChannel(short handle, int channel, bool enabled, bool dc, int rangeInMillivolts) =>
		Imports.SetChannel(handle, (Imports.Channel)channel, enabled ? (short)1 : (short)0, dc ? Imports.Coupling.DC : Imports.Coupling.AC,
			(Imports.Range)PicoRanges.Index(rangeInMillivolts, 11), 0);

	public uint MaximumValue(short handle, out short value)
	{
		value = Imports.MaxValue; // the 3000 series' converter is 8 bit, left aligned in 16 bit: 32512
		return 0;
	}

	public uint SetDataBuffer(short handle, int channel, short[] buffer) =>
		Imports.SetDataBuffer(handle, (Imports.Channel)channel, buffer, buffer.Length, 0, Imports.RatioMode.None);

	public uint DisableTrigger(short handle) => Imports.SetSimpleTrigger(handle, 0, 0, 0, Imports.ThresholdDirection.Above, 0, 0);

	public uint RunStreaming(short handle, ref uint sampleIntervalNanoseconds, uint bufferLength) =>
		Imports.RunStreaming(handle, ref sampleIntervalNanoseconds, Imports.ReportedTimeUnits.NanoSeconds, 0, bufferLength, false, 1, Imports.RatioMode.None, bufferLength);

	public uint GetLatestValues(short handle, StreamingReady callback) =>
		Imports.GetStreamingLatestValues(handle, (_, count, start, _, _, _, autoStop, _) => callback(count, start, autoStop != 0), IntPtr.Zero);

	public uint Stop(short handle) => Imports.Stop(handle);
	public uint Close(short handle) => Imports.CloseUnit(handle);

	[System.Runtime.InteropServices.DllImport("ps3000a", EntryPoint = "ps3000aGetChannelInformation")]
	private static extern uint GetChannelInformation(short handle, int info, int probe, [System.Runtime.InteropServices.Out] int[] ranges, ref int length, int channels);

	public int[]? Ranges(short handle) => PicoChannelInfo.Ranges(handle, GetChannelInformation, 11);
	public int[] SeriesRanges => PicoRanges.UpTo(11);

	public bool HasSignalGenerator => true;

	public uint SetSignal(short handle, double frequency, uint peakToPeakMicrovolts) =>
		Imports.SetSigGenBuiltInV2(handle, 0, peakToPeakMicrovolts, Imports.WaveType.PS3000A_SINE, frequency, frequency, 0, 0, Imports.SweepType.PS3000A_UP, 0, 0xFFFFFFFF, 0, 0, Imports.SigGenTrigSource.PS3000A_SIGGEN_NONE, 0);
}
