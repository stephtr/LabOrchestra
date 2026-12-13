using System.Text;

namespace LabOrchestra.Server.Supervision;

/// <summary>One entry made of a worker's output: its first line, the lines that belong to it (a traceback), and whether it is a log record.</summary>
/// <param name="Record">A line the worker's logging wrote ("INFO lab.pressure: ..."): the worker also sends it over the hub, so it is not logged from the output a second time.</param>
internal sealed record OutputEntry(string Level, string Message, string? Trace, bool Record);

/// <summary>
/// Puts the output (stdout and stderr) of a device's worker or a procedure's run into log entries. Lines that belong together stay one entry,
/// as a C# error does: a traceback with its exception, a log record with its traceback. Besides log records, the output has what the code
/// printed and what Python wrote on its own (an uncaught exception in a thread, a fatal error).
/// </summary>
internal sealed class WorkerOutput : IDisposable
{
	/// <summary>Lines that come closer together than this are read as one piece of output.</summary>
	private static readonly TimeSpan Quiet = TimeSpan.FromMilliseconds(150);

	private readonly Action<OutputEntry> _emit;
	private readonly List<string> _pending = [];
	private readonly Timer _timer;

	public WorkerOutput(Action<OutputEntry> emit)
	{
		_emit = emit;
		_timer = new Timer(_ => Flush());
	}

	public void Add(string line)
	{
		lock (_pending)
		{
			_pending.Add(line);
			if (_pending.Count >= 500) FlushLocked();
			else _timer.Change(Quiet, Timeout.InfiniteTimeSpan);
		}
	}

	public void Flush()
	{
		lock (_pending) FlushLocked();
	}

	private void FlushLocked()
	{
		if (_pending.Count == 0) return;
		foreach (var entry in Group(_pending)) _emit(entry);
		_pending.Clear();
	}

	public void Dispose()
	{
		Flush();
		_timer.Dispose();
	}

	private static readonly string[] Levels = ["CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"];

	private static bool IsRecord(string line) => Levels.Any(l => line.Length > l.Length && line.StartsWith(l, StringComparison.Ordinal) && line[l.Length] == ' ');

	/// <summary>A crash in native code (faulthandler, PYTHONFAULTHANDLER): everything after it is its report (threads, their stacks), one entry.</summary>
	private static bool IsFatal(string line) => line.StartsWith("Fatal Python error", StringComparison.Ordinal);

	/// <summary>Words for an exit code that means the process was ended by a crash in native code (an access violation in a vendor library), or null.</summary>
	internal static string? NativeCrash(int exitCode) => exitCode switch
	{
		-1073741819 => "an access violation (0xC0000005)", // Windows
		-1073740940 => "a heap corruption (0xC0000374)",
		-11 or 139 => "a segmentation fault (SIGSEGV)", // POSIX: -signal or 128 + signal
		-6 or 134 => "an abort (SIGABRT)",
		-7 or 135 or -10 or 138 => "a bus error (SIGBUS)",
		_ => null,
	};

	private static bool StartsTraceback(string line) => line.StartsWith("Traceback (most recent call last)", StringComparison.Ordinal);

	private static bool ChainsTraceback(string line) =>
		line.StartsWith("During handling of the above exception", StringComparison.Ordinal) || line.StartsWith("The above exception was the direct cause", StringComparison.Ordinal);

	/// <summary>Groups lines: an indented line, a traceback (up to and with its exception line) and the chained tracebacks after it belong to the entry
	/// before them. A traceback goes with the line before it only when that line waits for one (a log record, "Exception in thread ...:");
	/// otherwise it is an entry of its own (two errors one after the other stay two).</summary>
	internal static List<OutputEntry> Group(IEnumerable<string> lines)
	{
		var groups = new List<(List<string> Lines, bool InTraceback, bool HasTraceback)>();
		foreach (var line in lines)
		{
			var indented = line.Length > 0 && char.IsWhiteSpace(line[0]);
			var last = groups.Count > 0 ? groups[^1] : default;
			var continues = groups.Count > 0 && (indented || ChainsTraceback(line) || last.InTraceback || IsFatal(last.Lines[0])
				|| (StartsTraceback(line) && !last.HasTraceback && (IsRecord(last.Lines[0]) || last.Lines[0].EndsWith(':'))));
			if (continues)
			{
				last.Lines.Add(line);
				// a traceback ends with its first line that is not indented (the exception); a chained one starts anew
				groups[^1] = (last.Lines, StartsTraceback(line) || ChainsTraceback(line) || (last.InTraceback && indented), last.HasTraceback || StartsTraceback(line));
			}
			else groups.Add(([line], StartsTraceback(line), StartsTraceback(line)));
		}
		return groups.Select(g => Entry(g.Lines)).ToList();
	}

	private static OutputEntry Entry(List<string> lines)
	{
		var head = lines[0];
		if (IsRecord(head)) return new(Levels.First(l => head.StartsWith(l, StringComparison.Ordinal)), head, Trace(lines.Skip(1)), true);
		var traceback = lines.Any(StartsTraceback);
		var error = traceback || head.StartsWith("Exception in thread", StringComparison.Ordinal) || head.StartsWith("Fatal Python error", StringComparison.Ordinal)
			|| head.StartsWith("Exception ignored", StringComparison.Ordinal);
		// a bare traceback reads best by its exception, as a logged error does: "ValueError: ..." with the traceback under it
		if (StartsTraceback(head) && lines.LastOrDefault(l => l.Length > 0 && !char.IsWhiteSpace(l[0]) && !StartsTraceback(l) && !ChainsTraceback(l)) is { } exception)
			return new("ERROR", exception, Trace(lines), false);
		return new(error ? "ERROR" : "INFO", head, Trace(lines.Skip(1)), false);
	}

	private static string? Trace(IEnumerable<string> lines)
	{
		var text = string.Join('\n', lines).TrimEnd();
		return text.Length == 0 ? null : text;
	}
}
