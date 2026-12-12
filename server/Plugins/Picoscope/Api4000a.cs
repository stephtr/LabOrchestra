using System.Text;
using PS4000AImports;

namespace LabOrchestra.Plugins.Picoscope;

internal sealed class Api4000a : IPicoApi
{
	public string LibraryName => "ps4000a";

	public uint Open(out short handle, string? serial) => Imports.OpenUnit(out handle, serial is null ? null! : new StringBuilder(serial));

	// After the power source is settled, as the first driver did, and its result was ignored there: units with a fixed resolution answer
	// with an error, which must not make the unit unusable.
	public uint AfterOpen(short handle) => Imports.SetDeviceResolution(handle, Imports.DeviceResolution.PS4000A_DR_14BIT);

	public string? Variant(short handle)
	{
		var text = new StringBuilder(64);
		return Imports.GetUnitInfo(handle, text, (short)text.Capacity, out _, (uint)PicoStatus.PicoInfo.PICO_VARIANT_INFO) == 0 ? text.ToString() : null;
	}

	public IEnumerable<string> Serials()
	{
		var text = new StringBuilder(2048);
		var length = (short)text.Capacity;
		Imports.EnumerateUnits(out _, text, ref length);
		return text.ToString().Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
	}

	public uint ChangePowerSource(short handle, uint status) => Imports.ps4000aChangePowerSource(handle, status);

	public uint SetChannel(short handle, int channel, bool enabled, bool dc, int rangeInMillivolts) =>
		Imports.SetChannel(handle, (Imports.Channel)channel, enabled ? (short)1 : (short)0, dc ? Imports.Coupling.DC : Imports.Coupling.AC,
			(Imports.Range)PicoRanges.Index(rangeInMillivolts, 13), 0);

	public uint MaximumValue(short handle, out short value) => Imports.MaximumValue(handle, out value);

	public uint SetDataBuffer(short handle, int channel, short[] buffer) =>
		Imports.SetDataBuffer(handle, (Imports.Channel)channel, buffer, buffer.Length, 0, Imports.DownSamplingMode.None);

	public uint DisableTrigger(short handle) => Imports.SetSimpleTrigger(handle, 0, 0, 0, Imports.ThresholdDirection.None, 0, 0);

	public uint RunStreaming(short handle, ref uint sampleIntervalNanoseconds, uint bufferLength) =>
		Imports.RunStreaming(handle, ref sampleIntervalNanoseconds, Imports.ReportedTimeUnits.NanoSeconds, 0, bufferLength, 0, 1, Imports.DownSamplingMode.None, bufferLength);

	public uint GetLatestValues(short handle, StreamingReady callback) =>
		Imports.GetStreamingLatestValues(handle, (_, count, start, _, _, _, autoStop, _) => callback(count, start, autoStop != 0), IntPtr.Zero);

	public uint Stop(short handle) => Imports.Stop(handle);
	public uint Close(short handle) => Imports.CloseUnit(handle);

	[System.Runtime.InteropServices.DllImport("ps4000a", EntryPoint = "ps4000aGetChannelInformation")]
	private static extern uint GetChannelInformation(short handle, int info, int probe, [System.Runtime.InteropServices.Out] int[] ranges, ref int length, int channels);

	public int[]? Ranges(short handle) => PicoChannelInfo.Ranges(handle, GetChannelInformation, 13);
	public int[] SeriesRanges => PicoRanges.UpTo(13);

	public bool HasSignalGenerator => false; // the 4000a series has no built-in signal generator
	public uint SetSignal(short handle, double frequency, uint peakToPeakMicrovolts) => throw new NotSupportedException("The 4000a series has no built-in signal generator");
}
