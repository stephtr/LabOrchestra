using System.Diagnostics;
using System.Text.Json;

namespace LabOrchestra.Server.Supervision;

/// <summary>
/// Tells whether the previous run of the server ended properly. A file in the data folder says "a server is running" from its start until
/// the end of a regular shutdown; if it is still there at the next start, the last server crashed, was killed, or lost its power.
/// </summary>
public sealed class RunMarker
{
	private sealed record Marker(int Pid, DateTime StartedUtc, string Version);

	private static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web);
	private readonly string _file;

	public RunMarker(string dataDir) => _file = Path.Combine(dataDir, "running.json");

	/// <summary>What was left by the previous run, or null when it ended properly (or there was none).</summary>
	public string? PreviousRunProblem { get; private set; }

	/// <summary>Looks at what the previous run left and marks this one as running. Call once, at the start.</summary>
	public void Begin(string version)
	{
		try
		{
			if (File.Exists(_file) && JsonSerializer.Deserialize<Marker>(File.ReadAllText(_file), Json) is { } old && !StillRunning(old))
			{
				var ran = DateTime.UtcNow - old.StartedUtc;
				PreviousRunProblem = $"The server did not shut down properly last time (version {old.Version}, started {old.StartedUtc.ToLocalTime():yyyy-MM-dd HH:mm}): it crashed, was killed, or the computer lost power. "
					+ "A recording that was open is repaired; devices start again as configured. If it crashed, the Windows Event Viewer (Windows Logs, Application) or the crash entries of this log say why.";
			}
		}
		catch (Exception e) when (e is IOException or JsonException or UnauthorizedAccessException) { /* an unreadable marker says nothing; it is replaced below */ }
		try
		{
			using var self = Process.GetCurrentProcess();
			File.WriteAllText(_file, JsonSerializer.Serialize(new Marker(Environment.ProcessId, self.StartTime.ToUniversalTime(), version), Json));
		}
		catch (Exception e) when (e is IOException or UnauthorizedAccessException) { /* without it the next start cannot tell: not worth stopping for */ }
	}

	/// <summary>The regular end: everything is stopped.</summary>
	public void End()
	{
		try { File.Delete(_file); }
		catch (Exception e) when (e is IOException or UnauthorizedAccessException) { }
	}

	// A marker of a server that is still running (a second start on the same data folder) is no crash.
	private static bool StillRunning(Marker marker)
	{
		try
		{
			using var process = Process.GetProcessById(marker.Pid);
			return Math.Abs((process.StartTime.ToUniversalTime() - marker.StartedUtc).TotalSeconds) <= 2;
		}
		catch (ArgumentException) { return false; }
		catch (Exception e) when (e is InvalidOperationException or System.ComponentModel.Win32Exception) { return false; }
	}
}
