using System.Diagnostics;
using System.Text.Json;

namespace LabOrchestra.Tray.Core.Updates;

/// <summary>Something that does not work with a version: <c>What</c> names it the same way in every version.</summary>
public sealed record PreflightProblem(string What, string Message);

/// <summary>What changing to a version would do to the lab's setup: what works now and would not, and what does not work now either.</summary>
public sealed record Findings(IReadOnlyList<PreflightProblem> WouldBreak, IReadOnlyList<PreflightProblem> BrokenAlready);

/// <summary>Asks a server whether it would work with the setup (<c>--preflight</c>, see the server's Preflight.cs), while the running one keeps
/// running.</summary>
public static class PreflightRunner
{
	private const string Marker = "LABORCHESTRA-PREFLIGHT ";

	/// <summary>The check of the new version; only if it finds something, also the one of the current version, to tell what is new.</summary>
	public static async Task<Findings> CompareAsync(string newRelease, string newServer, string currentRelease, string currentServer, string configFile, IProgress<string>? progress, CancellationToken cancel)
	{
		var after = await AskAsync(newRelease, newServer, configFile, progress, cancel);
		if (after.Count == 0) return new([], []);
		progress?.Report("Comparing with the current version…");
		var now = (await AskAsync(currentRelease, currentServer, configFile, null, cancel)).Select(p => p.What).ToHashSet();
		return new(after.Where(p => !now.Contains(p.What)).ToList(), after.Where(p => now.Contains(p.What)).ToList());
	}

	private static bool Answers(string releaseFolder)
	{
		try
		{
			using var document = JsonDocument.Parse(File.ReadAllText(Path.Combine(releaseFolder, "release.json")));
			return document.RootElement.TryGetProperty("preflight", out var p) && p.TryGetInt32(out var version) && version >= 1;
		}
		catch (Exception e) when (e is IOException or JsonException or InvalidOperationException) { return false; }
	}

	public static async Task<IReadOnlyList<PreflightProblem>> AskAsync(string releaseFolder, string server, string configFile, IProgress<string>? progress, CancellationToken cancel)
	{
		// a server that does not know the question would simply start, beside the running one: it is never asked
		if (!Answers(releaseFolder)) throw new UpdateException($"The version in {releaseFolder} cannot check the setup, so it cannot be installed from here.");
		var info = new ProcessStartInfo(server) { UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true, WorkingDirectory = releaseFolder };
		foreach (var argument in new[] { "--preflight", "--config_file", configFile }) info.ArgumentList.Add(argument);
		using var process = new Process { StartInfo = info };
		string? answer = null;
		var errors = new Queue<string>();
		process.OutputDataReceived += (_, e) =>
		{
			if (e.Data is null) return;
			if (e.Data.StartsWith(Marker, StringComparison.Ordinal)) answer = e.Data[Marker.Length..];
			else if (e.Data.StartsWith("Checking ", StringComparison.Ordinal)) progress?.Report(e.Data + "…");
		};
		process.ErrorDataReceived += (_, e) =>
		{
			if (e.Data is null) return;
			lock (errors) { errors.Enqueue(e.Data); while (errors.Count > 10) errors.Dequeue(); }
		};
		process.Start();
		process.BeginOutputReadLine();
		process.BeginErrorReadLine();
		using var limit = CancellationTokenSource.CreateLinkedTokenSource(cancel);
		limit.CancelAfter(TimeSpan.FromMinutes(15)); // building environments may download a lot
		try { await process.WaitForExitAsync(limit.Token); }
		catch (OperationCanceledException)
		{
			try { process.Kill(entireProcessTree: true); }
			catch (Exception e) when (e is InvalidOperationException or System.ComponentModel.Win32Exception) { }
			if (cancel.IsCancellationRequested) throw;
			throw new UpdateException("The check of the setup did not finish in 15 minutes.");
		}
		if (process.ExitCode != 0 || answer is null)
		{
			string text;
			lock (errors) text = string.Join('\n', errors);
			throw new UpdateException($"The check of the setup failed (code {process.ExitCode}). {text}");
		}
		try
		{
			using var document = JsonDocument.Parse(answer);
			return document.RootElement.GetProperty("problems").EnumerateArray().Select(p => new PreflightProblem(p.GetProperty("what").GetString()!, p.GetProperty("message").GetString()!)).ToList();
		}
		catch (Exception e) when (e is JsonException or KeyNotFoundException or InvalidOperationException) { throw new UpdateException($"The answer of the check cannot be read: {e.Message}"); }
	}
}
