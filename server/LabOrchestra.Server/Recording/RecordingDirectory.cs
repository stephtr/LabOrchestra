using System.Globalization;
using System.Text.Json;
using System.Text.RegularExpressions;
using LabOrchestra.Server.Devices;

namespace LabOrchestra.Server.Recording;

/// <summary>Where recordings and snapshots go: set from the browser while the server runs, and a pattern. <c>{year}</c>, <c>{month}</c>, <c>{day}</c> and
/// <c>{date}</c> are the lab's day, which ends at 4 in the morning (a night's measurements stay together); <c>{time}</c> is the time of day;
/// <c>{device.field}</c> is a value of a device's state at that moment (<c>{particle_name.name}</c>, <c>{pressure.channels.1.name}</c>). Every
/// folder that was recorded into is remembered, so that the list of recordings and the repair after a crash still find them.</summary>
public sealed partial class RecordingDirectory
{
	private const int DayEndsAtHour = 4;
	private const int MostRemembered = 500;

	private readonly DeviceRegistry _registry;
	private readonly Action<string, object> _save; // (setting, value: text, a number or true/false)
	private readonly string _rememberedFile;
	private readonly ILogger _log;
	private readonly object _lock = new();
	private List<string> _remembered = [];
	private string _pattern;
	private bool _numbering;

	/// <summary>Whether the names of recordings and snapshots get a running number in front ("12 scan"): per folder, one more than the highest there.</summary>
	public bool Numbering { get { lock (_lock) return _numbering; } }
	/// <summary>Why numbering cannot be changed here, or null.</summary>
	public string? NumberingFixed { get; }

	/// <summary>The server's data folder (where the lists of folders and tags are kept).</summary>
	public string DataDir { get; }

	/// <summary>Why it cannot be changed here (it was set when the server was started), or null.</summary>
	public string? Fixed { get; }

	public RecordingDirectory(string pattern, string? fixedBecause, bool numbering, string? numberingFixed, Action<string, object> save, string dataDir, DeviceRegistry registry, ILogger log)
	{
		(_pattern, Fixed, _numbering, NumberingFixed, _save, _registry, _log) = (pattern, fixedBecause, numbering, numberingFixed, save, registry, log);
		_rememberedFile = Path.Combine(dataDir, "recording_folders.json");
		DataDir = dataDir;
		try { if (File.Exists(_rememberedFile)) _remembered = JsonSerializer.Deserialize<List<string>>(File.ReadAllText(_rememberedFile)) ?? []; }
		catch (Exception e) when (e is JsonException or IOException) { log.LogWarning("Could not read {File}: {Message}", _rememberedFile, e.Message); }
	}

	public string Pattern { get { lock (_lock) return _pattern; } }

	[GeneratedRegex(@"\{([A-Za-z0-9_.]+)\}")]
	private static partial Regex Placeholder();

	private static string Expand(string pattern)
	{
		var home = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
		return pattern == "~" ? home : pattern.StartsWith("~/") || pattern.StartsWith("~\\") ? Path.Combine(home, pattern[2..]) : pattern;
	}

	/// <summary>The folder a pattern means now. A placeholder that has no value stays as its name and is reported: that must never keep someone
	/// from recording.</summary>
	public (string Folder, List<string> Missing) Resolve(string? pattern = null, DateTime? now = null)
	{
		var time = now ?? DateTime.Now;
		var day = time.AddHours(-DayEndsAtHour);
		var missing = new List<string>();
		var folder = Placeholder().Replace(pattern ?? Pattern, match =>
		{
			var name = match.Groups[1].Value;
			var value = Builtin(name, day, time) ?? FromState(name);
			if (value is not null && AsFileName(value) is { Length: > 0 } usable) return usable;
			missing.Add(name);
			return name;
		});
		return (Path.GetFullPath(Expand(folder)), missing);
	}

	private string? FromState(string path)
	{
		var parts = path.Split('.');
		if (parts.Length < 2 || _registry.Get(parts[0]) is not { } device || !DeviceRegistry.IsUp(device.Status)) return null;
		object? node = Plain.Clone(device.State);
		foreach (var key in parts.Skip(1))
			node = node switch
			{
				IDictionary<string, object?> map => map.TryGetValue(key, out var v) ? v : null,
				IList<object?> list => int.TryParse(key, out var i) && i >= 0 && i < list.Count ? list[i] : null,
				_ => null,
			};
		return node switch { string s => s, bool b => b ? "true" : "false", IFormattable f => f.ToString(null, CultureInfo.InvariantCulture), _ => null };
	}

	/// <summary>A value as one part of a folder name: nothing that means something in a path, on any system.</summary>
	private static string AsFileName(string value)
	{
		var clean = new string(value.Select(c => c < 32 || "<>:\"/\\|?*{}".Contains(c) ? '-' : c).ToArray()).Trim().Trim('.').Trim();
		return clean.Length <= 80 ? clean : clean[..80].TrimEnd();
	}

	/// <summary>Why a pattern cannot be used, or null.</summary>
	public static string? Check(string pattern)
	{
		if (string.IsNullOrWhiteSpace(pattern)) return "Give a folder.";
		var rest = Placeholder().Replace(pattern, "x");
		if (rest.Contains('{') || rest.Contains('}')) return "A placeholder is written like {date} or {device.field}: letters, digits, _ and . between the braces.";
		if (!Path.IsPathFullyQualified(Expand(rest))) return $"Give the full path ({(OperatingSystem.IsWindows() ? @"such as D:\Data\{date}" : "such as /data/{date}, or ~/Data/{date}")}).";
		if (ServerConfigFile.FixedPart(Expand(pattern)) is var start && Path.GetPathRoot(start) == start && pattern.Contains('{')) return "A folder name must come before the first placeholder.";
		return null;
	}

	/// <summary>Uses another pattern from now on (a recording that is going on stays where it is) and saves it.</summary>
	public void Set(string pattern)
	{
		if (Fixed is not null) throw new InvalidOperationException($"The recording folder cannot be changed here: it is {Fixed}");
		if (Check(pattern.Trim()) is { } problem) throw new ArgumentException(problem);
		var expanded = Expand(pattern.Trim());
		var start = ServerConfigFile.FixedPart(expanded);
		try
		{
			Directory.CreateDirectory(start); // fails now, with a reason, not at the next recording
			var probe = Path.Combine(start, $".laborchestra-{Guid.NewGuid():N}");
			File.WriteAllText(probe, "");
			File.Delete(probe);
		}
		catch (Exception e) when (e is IOException or UnauthorizedAccessException or NotSupportedException)
		{
			throw new ArgumentException($"The server cannot write to {start}: {e.Message}");
		}
		lock (_lock)
		{
			Remember(Resolve(_pattern).Folder, onlyIfThere: true); // the folder used until now stays in the list of recordings
			_save("recordings_dir", expanded);
			_pattern = expanded;
		}
		_log.LogInformation("Recordings go to {Pattern} from now on", expanded);
	}

	public void SetNumbering(bool numbering)
	{
		if (NumberingFixed is not null) throw new InvalidOperationException($"Numbering cannot be changed here: it is {NumberingFixed}");
		lock (_lock)
		{
			_save("recording_numbering", numbering);
			_numbering = numbering;
		}
	}

	/// <summary>The number the next recording in a folder gets: one more than the highest number that a name there starts with.</summary>
	public static int NextNumber(string folder)
	{
		if (!Directory.Exists(folder)) return 1;
		var highest = Directory.EnumerateFileSystemEntries(folder)
			.Select(entry => LeadingNumber().Match(Path.GetFileName(entry)))
			.Where(m => m.Success && m.Groups[1].Length <= 9)
			.Select(m => int.Parse(m.Groups[1].Value, CultureInfo.InvariantCulture))
			.DefaultIfEmpty(0).Max();
		return highest + 1;
	}

	[GeneratedRegex(@"^(\d+)(?:[ .]|$)")]
	private static partial Regex LeadingNumber();

	/// <summary>A file name with its placeholders filled in (the same ones as in the folder), made of characters that a recording name may have.</summary>
	public string ResolveName(string name, DateTime? now = null)
	{
		if (!name.Contains('{')) return name;
		var time = now ?? DateTime.Now;
		var day = time.AddHours(-DayEndsAtHour);
		return Placeholder().Replace(name, match =>
		{
			var key = match.Groups[1].Value;
			var value = Builtin(key, day, time) ?? FromState(key) ?? key;
			return new string(value.Select(c => char.IsAsciiLetterOrDigit(c) || " _.+-".Contains(c) ? c : '-').ToArray()).Trim(' ', '.');
		});
	}

	private static string? Builtin(string name, DateTime day, DateTime time) => name switch
	{
		"year" => day.ToString("yyyy", CultureInfo.InvariantCulture),
		"month" => day.ToString("MM", CultureInfo.InvariantCulture),
		"day" => day.ToString("dd", CultureInfo.InvariantCulture),
		"date" => day.ToString("yyyy-MM-dd", CultureInfo.InvariantCulture),
		"time" => time.ToString("HH-mm-ss", CultureInfo.InvariantCulture), // no ':' (Windows)
		_ => null,
	};

	public void Remember(string folder, bool onlyIfThere = false)
	{
		if (onlyIfThere && !Directory.Exists(folder)) return;
		lock (_lock)
		{
			if (_remembered.Count > 0 && _remembered[0] == folder) return;
			_remembered = [folder, .. _remembered.Where(f => f != folder).Take(MostRemembered - 1)];
			try
			{
				Directory.CreateDirectory(Path.GetDirectoryName(_rememberedFile)!);
				File.WriteAllText(_rememberedFile, JsonSerializer.Serialize(_remembered, StrictJson.Compact));
			}
			catch (Exception e) when (e is IOException or UnauthorizedAccessException) { _log.LogWarning("Could not write {File}: {Message}", _rememberedFile, e.Message); }
		}
	}

	/// <summary>The folders that hold (or held) recordings, the current one first, those that are there.</summary>
	public List<string> KnownFolders()
	{
		List<string> all;
		lock (_lock) all = [Resolve(_pattern).Folder, .. _remembered];
		return all.Distinct().Where(Directory.Exists).ToList();
	}

	public static long? FreeBytes(string folder)
	{
		try
		{
			var existing = new DirectoryInfo(folder);
			while (existing is not null && !existing.Exists) existing = existing.Parent;
			return existing is null ? null : new DriveInfo(OperatingSystem.IsWindows() ? Path.GetPathRoot(existing.FullName)! : existing.FullName).AvailableFreeSpace;
		}
		catch (Exception e) when (e is IOException or ArgumentException or UnauthorizedAccessException or NotSupportedException) { return null; }
	}

	/// <summary>What the UI shows about a pattern (the current one without argument).</summary>
	public Dictionary<string, object?> Describe(string? pattern = null)
	{
		var used = pattern?.Trim() ?? Pattern;
		var problem = Check(used);
		if (problem is not null) return new() { ["pattern"] = used, ["problem"] = problem, ["fixed"] = Fixed, ["numbering"] = Numbering, ["numbering_fixed"] = NumberingFixed };
		var (folder, missing) = Resolve(used);
		return new() { ["pattern"] = used, ["folder"] = folder, ["missing"] = missing.Cast<object?>().ToList(), ["free_bytes"] = FreeBytes(folder), ["exists"] = Directory.Exists(folder), ["fixed"] = Fixed, ["numbering"] = Numbering, ["numbering_fixed"] = NumberingFixed, ["next_number"] = NextNumber(folder) };
	}
}
