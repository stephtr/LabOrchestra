using Avalonia;
using LabOrchestra.Tray;
using LabOrchestra.Tray.Core;

// LabOrchestra                      the tray app
// LabOrchestra --command <name>     the same without a window (see Commands)
// options: --config <config.json>, --server <the server program>, --hidden (started at login: open nothing)
// LabOrchestra --updated <report>   started by the updater after it switched to this version: say whether the server runs
// LabOrchestra --apply-update <plan>  the updater itself (see Core/Updates/UpdateApplier)
// LabOrchestra --ui-check <folder> --config <new file>   opens the windows once, saves pictures of them and ends (release test)
string? Option(string name)
{
	var at = Array.IndexOf(args, name);
	return at >= 0 && at + 1 < args.Length ? args[at + 1] : null;
}

// the copy of the app that switches versions: it gets everything from its plan
if (Option("--apply-update") is { } plan) return await LabOrchestra.Tray.Core.Updates.UpdateApplier.RunAsync(plan);

var configFile = Option("--config") ?? Environment.GetEnvironmentVariable("LABORCHESTRA_CONFIG_FILE");
var serverProgram = ServerLocator.Find(Option("--server"));

if (Option("--command") is { } command)
{
	try
	{
		using var server = new ServerController(LauncherConfig.Load(configFile), serverProgram);
		return await Commands.RunAsync(command, server, configFile, new(Option("--report"), Option("--version"), args.Contains("--anyway"), args.Contains("--windows"), Option("--folder"), args.Contains("--downgrade")));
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

// the tray app's own log (the settings file may be unreadable: then the default folder)
try { TrayLog.Start(LauncherConfig.Load(configFile).DataDir); }
catch (InvalidOperationException) { TrayLog.Start(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "LabOrchestra")); }
App.Startup = new(configFile, serverProgram, Hidden: args.Contains("--hidden"), Arguments: args, UiCheck: uiCheck, Report: Option("--updated"));
return AppBuilder.Configure<App>().UsePlatformDetect().With(new MacOSPlatformOptions { ShowInDock = false }).LogToTrace().StartWithClassicDesktopLifetime(args);
