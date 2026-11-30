using System.Text.Json;

namespace LabOrchestra.Tray.Core;

/// <summary>The same actions as the tray menu, without a window: for scripts and tests. <c>LabOrchestra --command start|status|stop|watch|login-url</c>.</summary>
public static class Commands
{
	public static async Task<int> RunAsync(string command, ServerController server)
	{
		try
		{
			switch (command)
			{
				case "start":
					Console.WriteLine(JsonSerializer.Serialize(await server.StartAsync()));
					return 0;
				case "status":
					var (probe, status) = await server.ProbeAsync();
					Console.WriteLine(JsonSerializer.Serialize(new { probe = probe.ToString(), status, busy = status?.Busy }));
					return 0;
				case "stop":
					await server.StopAsync();
					return 0;
				case "watch": // supervises like the tray app does, one line per change, until stdin ends
					var supervisor = new Supervisor(server);
					supervisor.Changed += s => Console.WriteLine(JsonSerializer.Serialize(new { state = s.State.ToString(), pid = s.Status?.Pid, error = s.Error?.Split('\n')[0] }));
					await supervisor.StartAsync();
					var end = Task.Run(() => Console.In.ReadToEnd());
					while (!end.IsCompleted)
					{
						await Task.Delay(300);
						await supervisor.TickAsync();
					}
					return 0;
				case "autostart-on" or "autostart-off" or "autostart-status":
					var autostart = new Autostart(Environment.ProcessPath!, ["--hidden", "--config", server.Config.File]);
					if (command != "autostart-status") autostart.Set(command == "autostart-on");
					Console.WriteLine(autostart.IsEnabled ? "on" : "off");
					return 0;
				case "login-url":
					Console.WriteLine(await server.LoginUrlAsync());
					return 0;
				default:
					Console.Error.WriteLine($"Unknown command '{command}' (start, status, stop, watch, login-url, autostart-on, autostart-off, autostart-status)");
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
