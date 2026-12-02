using System.Text.Json;
using System.Text.Json.Serialization;
using LabOrchestra.Tray.Core.Updates;

namespace LabOrchestra.Tray.Core;

internal sealed record StatusLine(string probe, ServerStatus? status, string? busy);
internal sealed record WatchLine(string state, int? pid, string? error);
internal sealed record UpdateLine(string state, string? installed, string? version, string? notes, string? download, string? problem);

/// <summary>The JSON of the commands, made at build time: a trimmed app cannot find the fields of a type while it runs.</summary>
[JsonSerializable(typeof(ServerStatus))]
[JsonSerializable(typeof(NetworkStatus))]
[JsonSerializable(typeof(StatusLine))]
[JsonSerializable(typeof(WatchLine))]
[JsonSerializable(typeof(UpdateLine))]
internal sealed partial class CommandJson : JsonSerializerContext;

/// <summary>The same actions as the tray menu, without a window: for scripts and tests. <c>LabOrchestra --command start|status|stop|watch|login-url|check-update</c>.</summary>
public static class Commands
{
	/// <param name="Report">take-over: where to say how it went.</param>
	/// <param name="Version">rollback: the version to go back to.</param>
	/// <param name="Anyway">update, rollback: also if something of the setup would stop working.</param>
	/// <param name="Windows">update, rollback: the version switched to starts as the tray app with its icon (the release test on a screen).</param>
	/// <param name="Downgrade">update: also to an older version (what the stable channel offers to somebody who ran a test version).</param>
	/// <param name="Folder">restore: a backup folder.</param>
	public sealed record Arguments(string? Report = null, string? Version = null, bool Anyway = false, bool Windows = false, string? Folder = null, bool Downgrade = false);

	private static async Task<int> ChangeVersionAsync(string command, ServerController server, string? configFile, Arguments arguments)
	{
		var checker = UpdateSource.Create(server.Program, server.Config.UpdateUrl, server.Config.UpdateChannel) ?? throw new InvalidOperationException("This is not a release: there is nothing to update.");
		var (installation, why) = Installation.Detect(Environment.ProcessPath!);
		if (installation is null) throw new InvalidOperationException(why);
		var installer = new UpdateInstaller(installation, checker.Installed, server.Config);
		var progress = new Said();
		Prepared prepared;
		if (command == "update")
		{
			var update = await checker.CheckAsync();
			if (update.State == UpdateState.Older && !arguments.Downgrade)
				throw new InvalidOperationException($"The newest {server.Config.UpdateChannel} version, {update.Version}, is older than {update.Installed}. Use --downgrade to switch to it all the same.");
			if (update.State is not (UpdateState.Available or UpdateState.Older)) throw new InvalidOperationException(update.Problem ?? $"{update.Installed} is the newest version.");
			prepared = await installer.PrepareUpdateAsync(update, progress, CancellationToken.None);
		}
		else prepared = await installer.PrepareRollbackAsync(arguments.Version ?? installation.Kept(checker.Installed.Version).FirstOrDefault() ?? throw new InvalidOperationException("No other version is kept."), progress, CancellationToken.None);
		foreach (var p in prepared.Findings.BrokenAlready) Console.WriteLine($"does not work now either: {p.What}: {p.Message}");
		foreach (var p in prepared.Findings.WouldBreak) Console.WriteLine($"would stop working: {p.What}: {p.Message}");
		if (prepared.Findings.WouldBreak.Count > 0 && !arguments.Anyway)
		{
			Console.Error.WriteLine($"Nothing was changed: parts of the setup would stop working with {prepared.To} (--anyway to switch all the same).");
			return 3;
		}
		if ((await server.ProbeAsync()).Status?.Busy is { } busy) throw new InvalidOperationException($"{busy} Nothing was changed.");
		installer.HandOver(prepared, configFile, headless: !arguments.Windows, hidden: true);
		Console.WriteLine($"switching to {prepared.To}; the outcome will be in {Path.Combine(server.Config.DataDir, UpdateOutcome.FileName)}");
		return 0;
	}

	private sealed class Said : IProgress<string>
	{
		private string _last = "";
		public void Report(string value)
		{
			if (value.StartsWith("Downloading", StringComparison.Ordinal) && _last.StartsWith("Downloading", StringComparison.Ordinal) && !value.EndsWith("100 %", StringComparison.Ordinal)) return;
			Console.WriteLine(_last = value);
		}
	}

	public static async Task<int> RunAsync(string command, ServerController server, string? configFile, Arguments arguments)
	{
		try
		{
			switch (command)
			{
				case "start":
					Console.WriteLine(JsonSerializer.Serialize(await server.StartAsync(), CommandJson.Default.ServerStatus));
					return 0;
				case "status":
					var (probe, status) = await server.ProbeAsync();
					Console.WriteLine(JsonSerializer.Serialize(new StatusLine(probe.ToString(), status, status?.Busy), CommandJson.Default.StatusLine));
					return 0;
				case "stop":
					await server.StopAsync();
					return 0;
				case "watch": // supervises like the tray app does, one line per change, until stdin ends
					var supervisor = new Supervisor(server);
					supervisor.Changed += s => Console.WriteLine(JsonSerializer.Serialize(new WatchLine(s.State.ToString(), s.Status?.Pid, s.Error?.Split('\n')[0]), CommandJson.Default.WatchLine));
					var updates = UpdateSource.Create(server.Program, server.Config.UpdateUrl, server.Config.UpdateChannel) is { } checker ? new UpdateWatcher(checker, TimeSpan.Zero) : null;
					await supervisor.StartAsync();
					var end = Task.Run(() => Console.In.ReadToEnd());
					while (!end.IsCompleted)
					{
						await Task.Delay(300);
						await supervisor.TickAsync();
						if (updates is null) continue;
						await updates.TickAsync(server.Config.UpdateCheckEnabled);
						if (supervisor.Current is { State: ServerState.Running, Status: { } running }) await updates.TellAsync(server, running, server.Config.UpdateCheckEnabled);
					}
					return 0;
				case "check-update": // one check, whatever the setting says: it was asked for
					var update = UpdateSource.Create(server.Program, server.Config.UpdateUrl, server.Config.UpdateChannel) is { } source ? await source.CheckAsync() : null;
					Console.WriteLine(JsonSerializer.Serialize(update is null ? new UpdateLine("NotARelease", null, null, null, null, null)
						: new UpdateLine(update.State.ToString(), update.Installed, update.Version, update.Notes, update.Download, update.Problem), CommandJson.Default.UpdateLine));
					return 0;
				case "update" or "rollback": // as the tray menu does it, without windows; the switching goes on after this command has ended
					return await ChangeVersionAsync(command, server, configFile, arguments);
				case "version":
					Console.WriteLine(AppVersion.Text);
					return 0;
				case "backup": // the copy of the settings that an update makes before it changes versions
					Console.WriteLine(Backup.Create(server.Config, "manual", DateTime.Now).Folder);
					return 0;
				case "restore": // puts such a copy back; only while no server runs
					if ((await server.ProbeAsync()).Probe != Probe.Nothing) throw new InvalidOperationException("Stop the server first.");
					Backup.Open(arguments.Folder ?? throw new InvalidOperationException("restore needs --folder <a backup folder>")).Restore();
					return 0;
				case "take-over": // what the updater asks of the version it switches to: start the server and say whether it runs
					var report = arguments.Report ?? throw new InvalidOperationException("take-over needs --report <file>");
					try { HandoverReport.Write(report, true, (await server.StartAsync()).Pid, null); }
					catch (Exception e) when (e is InvalidOperationException or System.ComponentModel.Win32Exception or IOException)
					{
						HandoverReport.Write(report, false, 0, e.Message);
						return 1;
					}
					return 0;
				case "autostart-on" or "autostart-off" or "autostart-status":
					var autostart = new Autostart(InstallLayout.StartPath(Environment.ProcessPath!), ["--hidden", "--config", server.Config.File]);
					if (command != "autostart-status") autostart.Set(command == "autostart-on");
					Console.WriteLine(autostart.IsEnabled ? "on" : "off");
					return 0;
				case "browser-command": // what "Open Dashboard" would run here
					var (program, opening) = Browser.Command(server.Config.BaseUrl + "/");
					Console.WriteLine(program);
					foreach (var a in opening) Console.WriteLine(a);
					return 0;
				case "installed-app": // the installed web app that "Open Dashboard" would use, or nothing
					Console.WriteLine(InstalledApp.Find(server.Config.BaseUrl) ?? "");
					return 0;
				case "login-url":
					Console.WriteLine(await server.LoginUrlAsync());
					return 0;
				default:
					Console.Error.WriteLine($"Unknown command '{command}' (start, status, stop, watch, login-url, version, check-update, update, rollback, backup, restore, autostart-on, autostart-off, autostart-status)");
					return 2;
			}
		}
		catch (Exception e) when (e is InvalidOperationException or UpdateException)
		{
			Console.Error.WriteLine(e.Message);
			return 1;
		}
	}
}
