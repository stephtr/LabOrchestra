using LabOrchestra.Server.Events;
using LabOrchestra.Server.Mcp;

namespace LabOrchestra.Server.Supervision;

/// <summary>Keeps the files that tools need next to the workspace up to date, without anyone asking: its folders and a <c>.gitignore</c> when it has none (<see cref="WorkspaceSkeleton"/>), the debug configurations of the Python devices
/// in <c>.vscode/launch.json</c> (<see cref="VsCodeSetup"/>) and the guides for AI assistants (<see cref="AiDocs"/>: skills, and <c>AGENTS.md</c> /
/// <c>CLAUDE.md</c> when they are missing), and the list of improvements for the lab's device files (<see cref="Improvements"/>, rewritten when a device
/// has started), and the types of the devices for editors (<see cref="Stubs"/>, rewritten when a device has started). It runs a little after the server has started (so a new version brings its newer skills) and again
/// whenever devices.json changes; and the Claude Code hook that runs <c>laborchestra check</c> after each edit (<c>.claude/settings.local.json</c>,
/// <see cref="VsCodeSetup.WriteCheckHookAsync"/>). What is not ours is never touched: a launch.json with comments, a skill edited by hand, the lab's AGENTS.md.
/// <c>"workspace_files": false</c> in config.json switches it off.</summary>
public sealed class WorkspaceFiles(Workspace workspace, VsCodeSetup vsCode, AiDocs aiDocs, Improvements improvements, Stubs stubs, EventBus bus, IConfiguration config, ILogger<WorkspaceFiles> log) : BackgroundService
{
	private readonly SemaphoreSlim _changed = new(0, 1);
	private readonly SemaphoreSlim _started = new(0, 1);

	protected override async Task ExecuteAsync(CancellationToken stop)
	{
		if (bool.TryParse(config["workspace_files"], out var on) && !on) return;
		void Notify() { try { _changed.Release(); } catch (SemaphoreFullException) { } }
		workspace.Changed += Notify; // a hand edit or a git pull
		workspace.Edited += Notify; // the dashboard's own edit
		void Started(DeviceEvent e)
		{
			if (e.Kind == "status" && e.Data.GetValueOrDefault("status") as string == "ready") try { _started.Release(); } catch (SemaphoreFullException) { }
		}
		bus.Published += Started; // a device that has started has checked its file
		TrySkeleton();
		var listing = KeepImprovementsAsync(stop);
		try
		{
			await Task.Delay(TimeSpan.FromSeconds(5), stop); // the devices come first
			if (Directory.Exists(workspace.Path)) TryGuides();
			while (!stop.IsCancellationRequested)
			{
				if (Directory.Exists(workspace.Path)) { await TryVsCodeAsync(stop); TryStubs(); }
				await _changed.WaitAsync(stop);
				await Task.Delay(TimeSpan.FromSeconds(2), stop); // a burst of edits is one change
			}
		}
		catch (OperationCanceledException) { }
		finally { bus.Published -= Started; }
		await listing;
	}

	private async Task KeepImprovementsAsync(CancellationToken stop)
	{
		try
		{
			await Task.Delay(TimeSpan.FromSeconds(5), stop);
			var sample = false;
			while (!stop.IsCancellationRequested)
			{
				if (Directory.Exists(workspace.Path))
				{
					if (!sample)
						try { if (improvements.Write()) log.LogInformation("The list of improvements for the lab's device files was updated: {File}", Improvements.RelativePath); }
						catch (Exception e) when (e is IOException or UnauthorizedAccessException) { log.LogWarning("The list of improvements was not written: {Reason}", e.Message); }
					TryStubs();
				}
				// a minute without a device starting: look at the states again, so the types learn what values a field takes (None now and then)
				sample = !await _started.WaitAsync(TimeSpan.FromMinutes(1), stop);
				if (!sample) await Task.Delay(TimeSpan.FromSeconds(2), stop); // devices start in a burst
			}
		}
		catch (OperationCanceledException) { }
	}

	/// <summary>The workspace's folders and its .gitignore (<see cref="WorkspaceSkeleton"/>), at once: someone may open the folder right after the first start.</summary>
	private void TrySkeleton()
	{
		try
		{
			var made = WorkspaceSkeleton.Ensure(workspace.Path);
			if (made.Count > 0) log.LogInformation("Made in the workspace: {Files}", string.Join(", ", made));
		}
		catch (Exception e) when (e is IOException or UnauthorizedAccessException) { log.LogWarning("The workspace's folders were not made: {Reason}", e.Message); }
	}

	/// <summary>The types of the lab's devices for editors (<see cref="Stubs"/>): after a device has started (its schema and state are known) and after devices.json changed.</summary>
	private void TryStubs()
	{
		try
		{
			var written = stubs.Write();
			if (written.Count > 0) log.LogDebug("Types of the devices written: {Files}", string.Join(", ", written));
		}
		catch (Exception e) when (e is IOException or UnauthorizedAccessException) { log.LogWarning("The types of the devices were not written: {Reason}", e.Message); }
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
		try { vsCode.WriteTools(); }
		catch (Exception e) when (e is IOException or UnauthorizedAccessException) { log.LogWarning("The tools for laborchestra check were not written: {Reason}", e.Message); }
		if (!bool.TryParse(config["claude_check_hook"], out var hook) || hook)
			try { await vsCode.WriteCheckHookAsync(stop); }
			catch (Exception e) when (e is InvalidOperationException or ArgumentException or IOException or UnauthorizedAccessException) { log.LogWarning("The check after each edit was not set up for Claude Code: {Reason}", e.Message); }
	}
}
