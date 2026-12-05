using LabOrchestra.Server.Mcp;

namespace LabOrchestra.Server.Supervision;

/// <summary>Keeps the files that tools need next to the workspace up to date, without anyone asking: the debug configurations of the Python devices
/// in <c>.vscode/launch.json</c> (<see cref="VsCodeSetup"/>) and the guides for AI assistants (<see cref="AiDocs"/>: skills, and <c>AGENTS.md</c> /
/// <c>CLAUDE.md</c> when they are missing). It runs a little after the server has started (so a new version brings its newer skills) and again
/// whenever devices.json changes. What is not ours is never touched: a launch.json with comments, a skill edited by hand, the lab's AGENTS.md.
/// <c>"workspace_files": false</c> in config.json switches it off.</summary>
public sealed class WorkspaceFiles(Workspace workspace, VsCodeSetup vsCode, AiDocs aiDocs, IConfiguration config, ILogger<WorkspaceFiles> log) : BackgroundService
{
	private readonly SemaphoreSlim _changed = new(0, 1);

	protected override async Task ExecuteAsync(CancellationToken stop)
	{
		if (bool.TryParse(config["workspace_files"], out var on) && !on) return;
		void Notify() { try { _changed.Release(); } catch (SemaphoreFullException) { } }
		workspace.Changed += Notify; // a hand edit or a git pull
		workspace.Edited += Notify; // the dashboard's own edit
		try
		{
			await Task.Delay(TimeSpan.FromSeconds(5), stop); // the devices come first
			if (Directory.Exists(workspace.Path)) TryGuides();
			while (!stop.IsCancellationRequested)
			{
				if (Directory.Exists(workspace.Path)) await TryVsCodeAsync(stop);
				await _changed.WaitAsync(stop);
				await Task.Delay(TimeSpan.FromSeconds(2), stop); // a burst of edits is one change
			}
		}
		catch (OperationCanceledException) { }
	}

	private void TryGuides()
	{
		try
		{
			var done = aiDocs.Scaffold();
			if (((List<string>)done["written"]!).Count > 0) log.LogInformation("Guides for AI assistants written to the workspace: {Files}", string.Join(", ", (List<string>)done["written"]!));
		}
		catch (Exception e) when (e is InvalidOperationException or IOException or UnauthorizedAccessException) { log.LogWarning("The guides for AI assistants were not written to the workspace: {Reason}", e.Message); }
	}

	private async Task TryVsCodeAsync(CancellationToken stop)
	{
		try { await vsCode.WriteAsync(stop); }
		catch (Exception e) when (e is InvalidOperationException or ArgumentException or IOException or UnauthorizedAccessException) { log.LogWarning("The VS Code debug configurations were not updated: {Reason}", e.Message); }
		try { await vsCode.WriteSettingsAsync(stop); }
		catch (Exception e) when (e is InvalidOperationException or ArgumentException or IOException or UnauthorizedAccessException) { log.LogWarning("The Python interpreter of the workspace was not set for VS Code: {Reason}", e.Message); }
	}
}
