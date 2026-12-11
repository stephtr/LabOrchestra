using System.Globalization;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace LabOrchestra.Tray.Core;

public enum LogSeverity { Debug, Info, Warning, Error, Critical }

/// <summary>The logs the window can show: the server's (<c>logs/&lt;day&gt;.jsonl</c>, every device and procedure too), the tray app's own, the updater's,
/// and what the server program printed since this app started it (the only thing there is when the server cannot start its own log).</summary>
public enum LogKind { Server, Tray, Updates, Output }

/// <param name="Detail">Further lines of the entry (a traceback), shown under it.</param>
/// <param name="Logger">Who wrote it inside the program (the server's category), where the log says.</param>
public sealed record LogLine(DateTime Time, LogSeverity Level, string Source, string Message, string? Detail = null, string? Logger = null)
{
	public string Text => Detail is null ? Message : Message + "\n" + Detail;
}

/// <summary>Reads the log files for the window. No window code in here: it is tested through <c>--ui-check</c>, which cannot run a test project in the trimmed release.</summary>
public static class LogReader
{
	/// <summary>How much of the end of a file is read: enough for the last few thousand entries, little enough to read again every second.</summary>
	public const long TailBytes = 1_000_000;
	/// <summary>How much of the server's day files is read in all, from today back.</summary>
	public const long ServerBytes = 3_000_000;
	public const int MostLines = 3000;

	public static string Title(LogKind kind) => kind switch
	{
		LogKind.Server => "Server and devices", LogKind.Tray => "This app", LogKind.Updates => "Updates", _ => "Server output",
	};

	public static LogSeverity Level(string? name) => name?.Trim().ToUpperInvariant() switch
	{
		"DEBUG" or "TRACE" or "DBUG" or "TRCE" => LogSeverity.Debug,
		"WARNING" or "WARN" => LogSeverity.Warning,
		"ERROR" or "FAIL" => LogSeverity.Error,
		"CRITICAL" or "CRIT" => LogSeverity.Critical,
		_ => LogSeverity.Info,
	};

	/// <summary>The newest entries of a kind of log, oldest first. A missing file is an empty log.</summary>
	public static List<LogLine> Read(LogKind kind, string logsDir, string serverOutput = "") => Read(kind, logsDir, serverOutput, out _);

	/// <param name="older">Whether there is more in the files than was read (older entries), so that the window can say it shows only the newest.</param>
	public static List<LogLine> Read(LogKind kind, string logsDir, string serverOutput, out bool older)
	{
		older = false;
		switch (kind)
		{
			case LogKind.Output:
				return ParseOutput(serverOutput.Split('\n'));
			case LogKind.Tray:
				return ReadPlain(out older, Path.Combine(logsDir, "tray.log.1"), Path.Combine(logsDir, "tray.log"));
			case LogKind.Updates:
				return ReadPlain(out older, Path.Combine(logsDir, "update.log"));
			default:
				if (!Directory.Exists(logsDir)) return [];
				// from today back, day by day, until there are enough entries; never past a file that was read only in part, so the list has no gap
				var days = Directory.GetFiles(logsDir, "*.jsonl").OrderBy(f => f, StringComparer.Ordinal).ToList();
				var all = new List<LogLine>();
				var budget = ServerBytes;
				var i = days.Count - 1;
				var partly = false;
				for (; i >= 0 && all.Count < MostLines && budget > 0; i--)
				{
					var lines = TailLines(days[i], budget, out var read, out var cut);
					all.InsertRange(0, ParseServer(lines));
					budget -= read;
					if (cut) { partly = true; break; }
				}
				// days left unread (when the loop ended by itself, i is the next one) that have something in them
				older = partly || all.Count > MostLines || days.Take(Math.Max(0, i + 1)).Any(f => { try { return new FileInfo(f).Length > 0; } catch (IOException) { return false; } });
				return all.TakeLast(MostLines).ToList();
		}
	}

	/// <summary>Changes whenever a log has more in it; the window reads again only then.</summary>
	public static string Signature(LogKind kind, string logsDir, string serverOutput = "")
	{
		if (kind == LogKind.Output) return serverOutput.Length.ToString(CultureInfo.InvariantCulture) + ":" + serverOutput.GetHashCode();
		var names = kind switch
		{
			LogKind.Tray => new[] { "tray.log.1", "tray.log" },
			LogKind.Updates => ["update.log"],
			_ => Directory.Exists(logsDir) ? Directory.GetFiles(logsDir, "*.jsonl").OrderBy(f => f, StringComparer.Ordinal).TakeLast(3).Select(f => Path.GetFileName(f) ?? "").ToArray() : [],
		};
		var sb = new StringBuilder();
		foreach (var name in names)
			try { var info = new FileInfo(Path.Combine(logsDir, name)); if (info.Exists) sb.Append(name).Append(':').Append(info.Length).Append(';'); }
			catch (IOException) { }
		return sb.ToString();
	}

	/// <summary>The lines of the end of a file, read while somebody else writes to it. A start in the middle of a line is dropped.</summary>
	public static List<string> TailLines(string path) => TailLines(path, TailBytes, out _, out _);

	/// <param name="read">How many bytes were read.</param>
	/// <param name="cut">Whether the file has more before what was read.</param>
	public static List<string> TailLines(string path, long most, out long read, out bool cut)
	{
		read = 0;
		cut = false;
		try
		{
			using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
			var start = Math.Max(0, stream.Length - most);
			read = stream.Length - start;
			cut = start > 0;
			stream.Seek(start, SeekOrigin.Begin);
			using var reader = new StreamReader(stream, Encoding.UTF8);
			if (start > 0) reader.ReadLine();
			var lines = new List<string>();
			while (reader.ReadLine() is { } line) lines.Add(line);
			return lines;
		}
		catch (Exception e) when (e is IOException or UnauthorizedAccessException) { return []; }
	}

	/// <summary>The server's own format: one JSON object per line (time in UTC, level, source, logger, message, traceback). A line that is not complete yet is skipped.</summary>
	public static List<LogLine> ParseServer(IEnumerable<string> lines)
	{
		var entries = new List<LogLine>();
		foreach (var line in lines)
		{
			if (line.Length == 0 || line[0] != '{') continue;
			try
			{
				using var doc = JsonDocument.Parse(line);
				var root = doc.RootElement;
				string Text(string name) => root.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() ?? "" : "";
				var time = DateTime.TryParse(Text("time"), CultureInfo.InvariantCulture, DateTimeStyles.AdjustToUniversal | DateTimeStyles.AssumeUniversal, out var t) ? t.ToLocalTime() : default;
				var traceback = Text("traceback");
				entries.Add(new LogLine(time, Level(Text("level")), Text("source"), Text("message"), traceback.Length > 0 ? traceback.TrimEnd() : null, Text("logger")));
			}
			catch (JsonException) { }
		}
		return entries;
	}

	private static readonly Regex PlainLine = new(@"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:\.\d+)?) +(?:(DEBUG|INFO|WARNING|ERROR|CRITICAL) +)?(.*)$", RegexOptions.Compiled);

	/// <summary>The tray app's and the updater's text files: <c>time LEVEL message</c> (the updater writes no level: INFO). A line without a time goes with the entry above it (a stack trace).</summary>
	public static List<LogLine> ParsePlain(IEnumerable<string> lines, string source)
	{
		var entries = new List<LogLine>();
		foreach (var line in lines)
		{
			var m = PlainLine.Match(line);
			if (m.Success)
			{
				DateTime.TryParse(m.Groups[1].Value, CultureInfo.InvariantCulture, DateTimeStyles.AssumeLocal, out var time);
				entries.Add(new LogLine(time, Level(m.Groups[2].Value), source, m.Groups[3].Value));
			}
			else if (entries.Count > 0 && line.Length > 0)
			{
				var last = entries[^1];
				entries[^1] = last with { Detail = last.Detail is null ? line : last.Detail + "\n" + line };
			}
		}
		return entries;
	}

	private static List<LogLine> ReadPlain(out bool older, params string[] files)
	{
		var source = Path.GetFileNameWithoutExtension(files[^1]);
		var all = new List<LogLine>();
		older = false;
		foreach (var file in files)
		{
			all.AddRange(ParsePlain(TailLines(file, TailBytes, out _, out var cut), source));
			older |= cut;
		}
		older |= all.Count > MostLines;
		return all.TakeLast(MostLines).ToList();
	}

	/// <summary>What the server program printed: ASP.NET's console lines start with <c>info:</c>, <c>warn:</c>, <c>fail:</c>, <c>crit:</c>; anything else (a crash, a
	/// stack trace, a message before logging starts) is an error if it looks like one, else information. Lines that do not start an entry belong to the one above.</summary>
	public static List<LogLine> ParseOutput(IEnumerable<string> lines)
	{
		var entries = new List<LogLine>();
		foreach (var raw in lines)
		{
			var line = raw.TrimEnd('\r');
			if (line.Length == 0) continue;
			var colon = line.IndexOf(':');
			var head = colon is > 0 and <= 5 ? line[..colon] : "";
			if (head is "dbug" or "trce" or "info" or "warn" or "fail" or "crit")
				entries.Add(new LogLine(default, Level(head), "server", line[(colon + 1)..].Trim()));
			else if (entries.Count > 0 && (line.StartsWith(' ') || line.StartsWith('\t') || entries[^1].Level >= LogSeverity.Error))
			{
				var last = entries[^1];
				entries[^1] = last with { Detail = last.Detail is null ? line : last.Detail + "\n" + line.TrimEnd() };
			}
			else
				entries.Add(new LogLine(default, line.Contains("Unhandled exception", StringComparison.OrdinalIgnoreCase) || line.Contains("Exception", StringComparison.Ordinal) ? LogSeverity.Error : LogSeverity.Info, "server", line));
		}
		return entries;
	}

	/// <summary>When the program whose log this is started last, from the entry each start writes first: the server's "Server started" (logger
	/// <c>LabOrchestra.Startup</c>), the tray app's "Tray app … started". Without one among the entries read (an older server, or a start longer ago
	/// than the entries read go back): the start the server noted in <c>running.json</c> next to the logs while it runs, else null. The server's console
	/// output and the updater's log have no starts (null: everything).</summary>
	public static DateTime? LastStart(LogKind kind, IReadOnlyList<LogLine> lines, string logsDir)
	{
		Func<LogLine, bool>? isStart = kind switch
		{
			LogKind.Server => l => l.Logger == "LabOrchestra.Startup" && l.Message.StartsWith("Server started", StringComparison.Ordinal),
			LogKind.Tray => l => l.Message.StartsWith("Tray app ", StringComparison.Ordinal) && l.Message.Contains(" started (process", StringComparison.Ordinal),
			_ => null,
		};
		if (isStart is null) return null;
		for (var i = lines.Count - 1; i >= 0; i--)
			if (isStart(lines[i])) return lines[i].Time;
		if (kind != LogKind.Server) return null;
		try
		{
			var marker = Path.Combine(Path.GetDirectoryName(Path.GetFullPath(logsDir))!, "running.json");
			if (!File.Exists(marker)) return null;
			using var doc = JsonDocument.Parse(File.ReadAllText(marker));
			return doc.RootElement.TryGetProperty("startedUtc", out var started) && started.TryGetDateTime(out var utc) ? utc.ToLocalTime() : null;
		}
		catch (Exception e) when (e is IOException or UnauthorizedAccessException or JsonException) { return null; }
	}

	/// <summary>The entries at <paramref name="minimum"/> or above, no older than <paramref name="within"/> before <paramref name="now"/> and not before
	/// <paramref name="since"/> (null: any age; an entry without a time, such as the server's console output, is never left out for its age), that contain
	/// <paramref name="search"/> (any case, in the text, the source or the further lines).</summary>
	public static List<LogLine> Filter(IEnumerable<LogLine> lines, LogSeverity minimum, string search, TimeSpan? within = null, DateTime? now = null, DateTime? since = null)
	{
		var needle = search.Trim();
		var from = within is { } span ? (now ?? DateTime.Now) - span : (DateTime?)null;
		if (since is { } start && (from is null || start > from)) from = start;
		return lines.Where(l => l.Level >= minimum && (from is null || l.Time == default || l.Time >= from) && (needle.Length == 0
			|| l.Message.Contains(needle, StringComparison.OrdinalIgnoreCase) || l.Source.Contains(needle, StringComparison.OrdinalIgnoreCase)
			|| (l.Detail?.Contains(needle, StringComparison.OrdinalIgnoreCase) ?? false))).ToList();
	}

	/// <summary>One entry as a line of text, for the window and for the clipboard.</summary>
	public static string Header(LogLine l) =>
		$"{(l.Time == default ? "              " : l.Time.ToString("MM-dd HH:mm:ss", CultureInfo.InvariantCulture))} {l.Level.ToString().ToUpperInvariant(),-8} {(l.Source.Length > 0 ? l.Source + ": " : "")}{l.Message}";

	public static string Format(LogLine l) => l.Detail is null ? Header(l) : Header(l) + "\n" + l.Detail;
}
