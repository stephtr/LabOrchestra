using Avalonia;
using LabOrchestra.Tray;
using LabOrchestra.Tray.Core;

// LabOrchestra                      the tray app
// LabOrchestra --command <name>     the same without a window (see Commands)
// options: --config <config.json>, --server <the server program>, --hidden (started at login: open nothing)
// LabOrchestra --ui-check <folder> --config <new file>   opens the windows once, saves pictures of them and ends (release test)
string? Option(string name)
{
	var at = Array.IndexOf(args, name);
	return at >= 0 && at + 1 < args.Length ? args[at + 1] : null;
}

var configFile = Option("--config") ?? Environment.GetEnvironmentVariable("LABORCHESTRA_CONFIG_FILE");
var serverProgram = ServerLocator.Find(Option("--server"));

if (Option("--command") is { } command)
{
	try
	{
		using var server = new ServerController(LauncherConfig.Load(configFile), serverProgram);
		return await Commands.RunAsync(command, server);
	}
	catch (InvalidOperationException e)
	{
		Console.Error.WriteLine(e.Message);
		return 1;
	}
}

// one tray app per settings file; a second start just opens the dashboard of the first one's server
var uiCheck = Option("--ui-check");
using var instance = uiCheck is null ? SingleInstance.TryTake(configFile) : null;
if (uiCheck is null && instance is null)
{
	try
	{
		using var server = new ServerController(LauncherConfig.Load(configFile), serverProgram);
		if ((await server.ProbeAsync()).Probe == Probe.Running) Browser.Open(await server.LoginUrlAsync());
	}
	catch (Exception e) { Console.Error.WriteLine(e.Message); }
	return 0;
}

App.Startup = new(configFile, serverProgram, Hidden: args.Contains("--hidden"), Arguments: args, UiCheck: uiCheck);
return AppBuilder.Configure<App>().UsePlatformDetect().With(new MacOSPlatformOptions { ShowInDock = false }).LogToTrace().StartWithClassicDesktopLifetime(args);
