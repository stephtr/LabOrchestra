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
	public static async Task<int> RunAsync(string command, ServerController server)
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
					var updates = UpdateSource.Create(server.Program, server.Config.UpdateUrl) is { } checker ? new UpdateWatcher(checker, TimeSpan.Zero) : null;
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
					var update = UpdateSource.Create(server.Program, server.Config.UpdateUrl) is { } source ? await source.CheckAsync() : null;
					Console.WriteLine(JsonSerializer.Serialize(update is null ? new UpdateLine("NotARelease", null, null, null, null, null)
						: new UpdateLine(update.State.ToString(), update.Installed, update.Version, update.Notes, update.Download, update.Problem), CommandJson.Default.UpdateLine));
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
					Console.Error.WriteLine($"Unknown command '{command}' (start, status, stop, watch, login-url, check-update, autostart-on, autostart-off, autostart-status)");
					return 2;
			}
		}
		catch (InvalidOperationException e)
		{
			Console.Error.WriteLine(e.Message);
			return 1;
		}
	}
}
