using System.Runtime.InteropServices;
using LabOrchestra.Sdk;

namespace LabOrchestra.Plugins.Picoscope;

/// <summary>The few calls of a PicoSDK driver library that streaming needs. The 4000a and 5000a wrappers have the same shape under
/// different names and enums; one adapter each hides that, so the acquisition is written once.</summary>
internal interface IPicoApi
{
	string LibraryName { get; }
	/// <summary>Opens the unit with that serial number, or the first one found (at 14 bit where the series has it); returns the status and the handle.</summary>
	uint Open(out short handle, string? serial);
	/// <summary>The serial numbers of the units that are connected and not open.</summary>
	IEnumerable<string> Serials();
	/// <summary>Settings after the unit is open and powered (the 4000a's resolution). A failure is logged, not fatal.</summary>
	uint AfterOpen(short handle);
	/// <summary>The model, such as "3406B" (null when the unit does not say).</summary>
	string? Variant(short handle);
	uint ChangePowerSource(short handle, uint status);
	uint SetChannel(short handle, int channel, bool enabled, bool dc, int rangeInMillivolts);
	uint MaximumValue(short handle, out short value);
	uint SetDataBuffer(short handle, int channel, short[] buffer);
	uint DisableTrigger(short handle);
	/// <summary>Starts streaming with the given sample interval in ns (the driver may change it).</summary>
	uint RunStreaming(short handle, ref uint sampleIntervalNanoseconds, uint bufferLength);
	uint GetLatestValues(short handle, StreamingReady callback);
	uint Stop(short handle);
	uint Close(short handle);
	/// <summary>The input ranges this unit has (millivolts), as the unit says; null when it cannot say (then the series' table is used).</summary>
	int[]? Ranges(short handle);
	/// <summary>The ranges of the series that the adapter can program (millivolts): used when the unit does not say.</summary>
	int[] SeriesRanges { get; }
	/// <summary>Whether the unit has a built-in signal generator.</summary>
	bool HasSignalGenerator { get; }
	/// <summary>Signal of the given frequency and peak-to-peak voltage (microvolts; 0 switches the output off) on the generator output.</summary>
	uint SetSignal(short handle, double frequency, uint peakToPeakMicrovolts);
}

internal static class PicoUnits
{
	/// <summary>The connected units of a series, as a list to pick from. A missing library is an error that says what to install.</summary>
	public static List<Choice> Find(string series, IPicoApi api)
	{
		PicoLibrary.Install();
		try { return api.Serials().Select(s => new Choice(s, $"{series} · {s}")).ToList(); }
		catch (Exception e) when (e is DllNotFoundException or EntryPointNotFoundException or BadImageFormatException) { throw PicoLibrary.Missing(api.LibraryName, e); }
	}
}

internal static class PicoModels
{
	/// <summary>The number of analogue channels from the model number: the second digit (2205A, 3204A, 4224, 4824, 5442D, 6403E, 3406B).</summary>
	public static int? Channels(string? variant)
	{
		var digits = new string((variant ?? "").Where(char.IsDigit).Take(4).ToArray());
		return digits.Length == 4 ? digits[1] switch { '2' => 2, '4' => 4, '8' => 8, _ => null } : null;
	}
}

/// <summary>Asks a unit for its input ranges: <c>psXGetChannelInformation(handle, CI_RANGES, probe 0, ranges, ref length, channel A)</c>, the same
/// call in the 2000a, 3000a, 4000a and 5000a libraries. It returns the series' range numbers (the index in <see cref="PicoRanges.Millivolts"/>).
/// Anything unexpected (no such function, a status, a number outside the table) gives null, and the series' table is used.</summary>
internal static class PicoChannelInfo
{
	public delegate uint Call(short handle, int info, int probe, int[] ranges, ref int length, int channels);

	public static int[]? Ranges(short handle, Call call, int highest)
	{
		try
		{
			var indices = new int[32];
			var length = indices.Length;
			if (call(handle, 0, 0, indices, ref length, 0) != 0 || length <= 0 || length > indices.Length) return null;
			var found = indices.Take(length).ToArray();
			return found.All(i => i >= 0 && i <= highest) ? [.. found.Distinct().Order().Select(i => PicoRanges.Millivolts[i])] : null;
		}
		catch (Exception e) when (e is EntryPointNotFoundException or DllNotFoundException) { return null; }
	}
}

internal delegate void StreamingReady(int sampleCount, uint startIndex, bool autoStop);

internal static class PicoRanges
{
	public static readonly int[] Millivolts = [10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000, 50000, 100000, 200000];

	/// <summary>The ranges a series' enum has, from the smallest up to <paramref name="highest"/> (an index).</summary>
	public static int[] UpTo(int highest) => [.. Millivolts.Take(highest + 1)];

	public static int Index(int millivolts, int highest)
	{
		var index = Array.IndexOf(Millivolts, millivolts);
		if (index < 0 || index > highest) throw new ArgumentException($"The range {millivolts} mV does not exist; use one of {string.Join(", ", Millivolts.Take(highest + 1))}");
		return index;
	}
}

/// <summary>Finds the PicoSDK driver libraries, which are installed by the user (they are not shipped with LabOrchestra).</summary>
internal static class PicoLibrary
{
	private static int _installed;

	public const string Download = "https://www.picotech.com/downloads";

	public static void Install()
	{
		if (Interlocked.Exchange(ref _installed, 1) == 1) return;
		NativeLibrary.SetDllImportResolver(typeof(PicoLibrary).Assembly, (name, _, _) => Find(name));
	}

	private static nint Find(string name)
	{
		foreach (var path in Candidates(name))
			if (File.Exists(path) && NativeLibrary.TryLoad(path, out var handle)) return handle;
		return 0; // the default search (PATH, system folders) follows
	}

	private static IEnumerable<string> Candidates(string name)
	{
		var stem = Path.GetFileNameWithoutExtension(name);
		if (stem.StartsWith("lib")) stem = stem[3..];
		var folders = new List<string>();
		if (OperatingSystem.IsWindows())
		{
			foreach (var root in new[] { Environment.GetEnvironmentVariable("ProgramFiles"), Environment.GetEnvironmentVariable("ProgramFiles(x86)") }.Where(r => r is not null))
			{
				folders.Add(Path.Combine(root!, "Pico Technology", "SDK", "lib"));
				if (Directory.Exists(Path.Combine(root!, "Pico Technology")))
					folders.AddRange(Directory.GetDirectories(Path.Combine(root!, "Pico Technology"), "PicoScope*"));
			}
			yield return Path.Combine(AppContext.BaseDirectory, stem + ".dll");
			foreach (var folder in folders) yield return Path.Combine(folder, stem + ".dll");
		}
		else if (OperatingSystem.IsMacOS())
		{
			foreach (var folder in new[] { "/Applications/PicoScope 7 T&M.app/Contents/Resources/lib", "/Applications/PicoScope 6.app/Contents/Resources/lib", "/Library/Application Support/PicoScope/lib", "/usr/local/lib", "/opt/homebrew/lib" })
				yield return Path.Combine(folder, "lib" + stem + ".dylib");
		}
		else
		{
			foreach (var folder in new[] { "/opt/picoscope/lib", "/usr/local/lib", "/usr/lib", "/usr/lib/x86_64-linux-gnu" })
				yield return Path.Combine(folder, "lib" + stem + ".so");
		}
	}

	/// <summary>A missing library is a normal state of a PC that has no Picoscope: say what to install.</summary>
	public static Exception Missing(string library, Exception inner) => new InvalidOperationException(
		$"The PicoSDK driver library '{library}' was not found. Install the PicoSDK (or PicoScope 7) from {Download} and restart the device. LabOrchestra does not ship the library.", inner);
}
