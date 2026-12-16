using System.Text.RegularExpressions;
using LabOrchestra.Server;
using LabOrchestra.Server.Auth;
using LabOrchestra.Server.Devices;
using LabOrchestra.Server.Events;
using LabOrchestra.Server.Recording;
using LabOrchestra.Server.Streaming;
using LabOrchestra.Server.Hubs;
using LabOrchestra.Server.Logging;
using LabOrchestra.Server.Network;
using Microsoft.AspNetCore.SignalR;
using LabOrchestra.Server.Supervision;
using Microsoft.AspNetCore.Authentication;
using Microsoft.Extensions.FileProviders;

ToolPath.Apply(); // before anything looks for a program (uv, Python, an editor)
var install = Install.Current;
// a release reads its settings from its own folder, not from whatever folder it was started in
// (the framework keeps its own copy of the command line, and would take an address in it for one more to listen on: see Listeners)
// "--preflight" asks whether this version would work with the setup, and ends (see Preflight)
var preflight = args.Contains(Preflight.Option);
args = [.. args.Where(a => a != Preflight.Option)];
var builder = WebApplication.CreateBuilder(new WebApplicationOptions { Args = WithoutUrls(args), ContentRootPath = install.IsRelease ? install.Root : null });
// settings, the later ones winning: config.json (see ServerConfigFile), LABORCHESTRA_WORKSPACE, _PYTHON, _PASSPHRASE, ..., the command line
var named = new ConfigurationBuilder().AddEnvironmentVariables("LABORCHESTRA_").AddCommandLine(args, ServerConfigFile.SwitchMappings).Build()["config_file"];
var configFile = named ?? (install.IsRelease ? ServerConfigFile.DefaultPath : null);
var unknownSettings = new List<string>(); // names in config.json that are no setting: reported once the log is there
if (configFile is not null)
{
	try { builder.Configuration.AddInMemoryCollection(ServerConfigFile.Read(Path.GetFullPath(configFile), unknownSettings)); }
	catch (Exception e) when (e is InvalidOperationException or IOException or UnauthorizedAccessException)
	{
		Console.Error.WriteLine(e.Message);
		return 2;
	}
}
builder.Configuration.AddEnvironmentVariables("LABORCHESTRA_");
builder.Configuration.AddCommandLine(args, ServerConfigFile.SwitchMappings);
var config = builder.Configuration;

var urls = config["urls"] ?? "http://127.0.0.1:5095";
var firstUrl = urls.Split(';')[0];
var workerUrl = Regex.Replace(firstUrl, @"://(\*|\+|0\.0\.0\.0|\[::\])", "://127.0.0.1").TrimEnd('/');

var dataDir = config["data_dir"] ?? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "LabOrchestra");
if (preflight) return await Preflight.RunAsync(config, dataDir, install); // before anything is written
var passphrase = TokenService.LoadOrCreatePassphrase(config["passphrase"], dataDir);

// access for other computers is a listener of its own, HTTPS only; the local one stays as it is
var network = new NetworkAccess(config, dataDir, passphrase, urls);
var listeners = new Listeners(urls, network.ListeningPort);
((IConfigurationBuilder)builder.Configuration).Add(listeners);
builder.Configuration[WebHostDefaults.ServerUrlsKey] = ""; // they are among the listeners now; else Kestrel warns that it overrides them
// the network's certificate, asked for at every connection (a renewed one counts at once); not where the user's urls have https of their own
if (!urls.Contains("https:", StringComparison.OrdinalIgnoreCase)) builder.WebHost.ConfigureKestrel(kestrel => kestrel.ConfigureHttpsDefaults(https => https.ServerCertificateSelector = (_, _) => network.Certificate));
builder.Services.AddSingleton(network);
builder.Services.AddSingleton<UpdateNotices>();
// reads the settings again as at the start (config.json, then the environment, then the command line) and applies what can change while running
builder.Services.AddSingleton(new NetworkReload(network, listeners, () =>
{
	var now = new ConfigurationBuilder();
	if (configFile is not null) now.AddInMemoryCollection(ServerConfigFile.Read(Path.GetFullPath(configFile)));
	return now.AddEnvironmentVariables("LABORCHESTRA_").AddCommandLine(args, ServerConfigFile.SwitchMappings).Build();
}));
// ASP.NET Core logs every request with its full address, and a browser's WebSocket has the token in it (?access_token=)
builder.Logging.AddFilter("Microsoft.AspNetCore", LogLevel.Warning);
// every failed hub call was an ERROR with a stack, also a refused one (a user's mistake): HubErrors logs them instead
builder.Logging.AddFilter("Microsoft.AspNetCore.SignalR.Internal.DefaultHubDispatcher", LogLevel.None);

Workspace workspace;
try
{
	var folder = Path.GetFullPath(config["workspace"] ?? install.DefaultWorkspace(Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments)));
	Directory.CreateDirectory(folder); // the first start: an empty workspace, filled through the UI
	workspace = Workspace.Load(folder);
}
catch (Exception e) when (e is InvalidOperationException or IOException or UnauthorizedAccessException)
{
	Console.Error.WriteLine(e.Message);
	return 2;
}

var clientDir = config["client_dir"] ?? install.ClientDir;
var logStore = new LogStore(Path.Combine(dataDir, "logs"));
builder.Logging.AddProvider(new LogStoreProvider(logStore));
// A crash that nothing catches (an exception on a thread of our own, or in a callback from a native library) ends the process at once;
// without this the log says nothing about why the server restarted.
AppDomain.CurrentDomain.UnhandledException += (_, e) =>
{
	try { logStore.Add("server", "CRITICAL", "LabOrchestra.Crash", $"The server stops because of an unhandled exception{(e.IsTerminating ? "" : " (not fatal)")}: {(e.ExceptionObject as Exception)?.Message ?? e.ExceptionObject}", e.ExceptionObject?.ToString()); }
	catch { /* nothing more can be done while crashing */ }
};
TaskScheduler.UnobservedTaskException += (_, e) =>
{
	try { logStore.Add("server", "WARNING", "LabOrchestra.Tasks", $"A background task failed and nobody was waiting for it: {e.Exception.GetBaseException().Message}", e.Exception.ToString()); }
	catch { }
};
builder.Services.AddSingleton(logStore);
// saved settings say what they were made for (file, driver, package), so that an id used for another device does not get them
builder.Services.AddSingleton(new SettingsStore(Path.Combine(dataDir, "settings"), id => SettingsStore.SourceOf(workspace.Devices.GetValueOrDefault(id)), logStore));
builder.Services.AddSingleton(new SecretStore(Path.Combine(dataDir, "secrets.json")));
var tokenStore = new TokenStore(dataDir);
builder.Services.AddSingleton(tokenStore);
builder.Services.AddSingleton(new TokenService(passphrase, tokenStore));
builder.Services.AddSingleton(workspace);
builder.Services.AddSingleton<ViewStore>(sp => new ViewStore(workspace.Path, dataDir, sp.GetRequiredService<ILogger<ViewStore>>()));
builder.Services.AddSingleton(new ServerInfo(workerUrl));
builder.Services.AddSingleton(sp => new EnvironmentManager(config, dataDir, sp.GetRequiredService<LogStore>(), sp.GetRequiredService<ILogger<EnvironmentManager>>(), workspace.Path));
builder.Services.AddSingleton<EventBus>();
builder.Services.AddHostedService(sp => sp.GetRequiredService<EventLog>());
builder.Services.AddSingleton<StreamManager>();
builder.Services.AddSingleton<LabOrchestra.Server.Events.ServerEvents>();
builder.Services.AddSingleton<DeviceRegistry>();
builder.Services.AddSingleton(sp => new LabOrchestra.Server.Mcp.McpSettings(dataDir));
builder.Services.AddSingleton<LabOrchestra.Server.Mcp.McpServer>();
builder.Services.AddSingleton<LabOrchestra.Server.Devices.ActionInvoker>();
// plugins: the server's own folder is loaded as it is; the workspace's and those of plugin_dirs (more folders, separated by ";", for example the
// build output of a plugin) are watched: a plugin that appears is loaded, and with plugin_reload one that changes is replaced while the server runs
builder.Services.AddSingleton(sp => new LabOrchestra.Server.Drivers.DriverCatalog(PluginFolders(config, workspace.Path), sp.GetRequiredService<ILogger<LabOrchestra.Server.Drivers.DriverCatalog>>(),
	reload: bool.TryParse(config["plugin_reload"], out var reloadPlugins) && reloadPlugins, shadowRoot: Path.Combine(dataDir, "plugin-copies")));
builder.Services.AddHostedService<LabOrchestra.Server.Drivers.PluginReloader>();
// measured data belongs where people look for it and back it up, not into an application's data folder. A server with a data folder of its own
// (tests, a second instance) and a source checkout keep everything together there.
var defaultRecordings = install.IsRelease && config["data_dir"] is null
	? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "LabOrchestra-Recordings")
	: Path.Combine(dataDir, "recordings");
// the browser can change the folder: saved in config.json, without one in the data folder. Set on the command line or in the environment, it stays so.
var recordingsFixed = new ConfigurationBuilder().AddEnvironmentVariables("LABORCHESTRA_").AddCommandLine(args, ServerConfigFile.SwitchMappings).Build()["recordings_dir"] is not null
	? "set with the option recordings_dir (command line or LABORCHESTRA_RECORDINGS_DIR) that the server was started with" : null;
var recordingsFile = Path.Combine(dataDir, "recordings.json");
var recordingsPattern = config["recordings_dir"] ?? (configFile is null ? ReadSetting(recordingsFile, "recordings_dir") : null) ?? defaultRecordings;
var numberingFixed = new ConfigurationBuilder().AddEnvironmentVariables("LABORCHESTRA_").AddCommandLine(args, ServerConfigFile.SwitchMappings).Build()["recording_numbering"] is not null
	? "set with the option recording_numbering that the server was started with" : null;
var numbering = !bool.TryParse(config["recording_numbering"] ?? (configFile is null ? ReadSetting(recordingsFile, "recording_numbering") : null), out var set) || set; // on, as before
// the size limit of the event log: changed in the browser (saved like the recording folder), fixed when given on the command line or in the environment
var eventLimitFixed = new ConfigurationBuilder().AddEnvironmentVariables("LABORCHESTRA_").AddCommandLine(args, ServerConfigFile.SwitchMappings).Build()["event_log_max_mb"] is not null
	? "set with the option event_log_max_mb (command line or LABORCHESTRA_EVENT_LOG_MAX_MB) that the server was started with" : null;
double eventLimitMb, historyDays, historyInterval, floatInterval;
try
{
	// a setting that is not a number says which one and what it takes, instead of a stack trace
	eventLimitMb = Number("event_log_max_mb", config["event_log_max_mb"] ?? (configFile is null ? ReadSetting(recordingsFile, "event_log_max_mb") : null), 1024, "a size in megabytes (0 = no limit)");
	historyDays = Number("history_days", config["history_days"] ?? (configFile is null ? ReadSetting(recordingsFile, "history_days") : null), 30, "a number of days");
	historyInterval = Number("history_interval_s", config["history_interval_s"], 10, "a time in seconds");
	floatInterval = Number("recording_float_interval_s", config["recording_float_interval_s"], 1, "a time in seconds");
	Number("abort_grace_s", config["abort_grace_s"], 30, "a time in seconds");
}
catch (InvalidOperationException e)
{
	Console.Error.WriteLine(e.Message);
	return 2;
}
var historyDaysFixed = new ConfigurationBuilder().AddEnvironmentVariables("LABORCHESTRA_").AddCommandLine(args, ServerConfigFile.SwitchMappings).Build()["history_days"] is not null
	? "set with the option history_days (command line or LABORCHESTRA_HISTORY_DAYS) that the server was started with" : null;
builder.Services.AddSingleton(sp => new EventLog(dataDir, sp.GetRequiredService<EventBus>(), historyInterval,sp.GetRequiredService<ILogger<EventLog>>(),
	(long)(eventLimitMb * EventLog.BytesPerMb), eventLimitFixed, (name, value) => ServerConfigFile.Update(configFile is null ? recordingsFile : Path.GetFullPath(configFile), new Dictionary<string, object?> { [name] = value }),
	historyDays, historyDaysFixed));
builder.Services.AddSingleton(sp => new RecordingDirectory(Path.GetFullPath(recordingsPattern), recordingsFixed, numbering, numberingFixed,
	(name, value) => ServerConfigFile.Update(configFile is null ? recordingsFile : Path.GetFullPath(configFile), new Dictionary<string, object?> { [name] = value }),
	dataDir, sp.GetRequiredService<DeviceRegistry>(), sp.GetRequiredService<ILoggerFactory>().CreateLogger("LabOrchestra.Recordings")));
builder.Services.AddSingleton(sp => new RecordingService(sp.GetRequiredService<RecordingDirectory>(), sp.GetRequiredService<DeviceRegistry>(), sp.GetRequiredService<IHubContext<ControlHub>>(), sp.GetRequiredService<ILogger<RecordingService>>()) { ContinuousInterval = TimeSpan.FromSeconds(floatInterval) });
builder.Services.AddSingleton(sp => new WorkerGuard(dataDir, sp.GetRequiredService<ILogger<WorkerGuard>>()));
builder.Services.AddSingleton(sp => new LabOrchestra.Server.Network.InstrumentNetwork(dataDir, sp.GetRequiredService<ILogger<LabOrchestra.Server.Network.InstrumentNetwork>>()));
builder.Services.AddSingleton<LabOrchestra.Server.Network.Dhcp.DhcpService>();
builder.Services.AddHostedService(sp => sp.GetRequiredService<LabOrchestra.Server.Network.Dhcp.DhcpService>());
builder.Services.AddSingleton<WorkerResources>();
builder.Services.AddHostedService(sp => sp.GetRequiredService<WorkerResources>());
builder.Services.AddSingleton<WorkerSupervisor>();
builder.Services.AddSingleton<EditorSessions>();
builder.Services.AddHostedService(sp => sp.GetRequiredService<EditorSessions>());
builder.Services.AddSingleton<VsCodeSetup>();
builder.Services.AddSingleton<DeviceCatalog>();
builder.Services.AddSingleton<LabOrchestra.Server.Devices.Scaffolder>();
builder.Services.AddSingleton<LabOrchestra.Server.Mcp.AiDocs>();
builder.Services.AddSingleton<Improvements>();
builder.Services.AddSingleton<WorkspaceProblems>();
builder.Services.AddSingleton<Stubs>();
builder.Services.AddHostedService<WorkspaceFiles>();
builder.Services.AddSingleton<LabOrchestra.Server.Devices.FileOpener>();
builder.Services.AddSingleton(sp => new LabOrchestra.Server.Procedures.ProcedureService(
	sp.GetRequiredService<Workspace>(), sp.GetRequiredService<EnvironmentManager>(), sp.GetRequiredService<LabOrchestra.Server.Devices.DeviceCatalog>(), sp.GetRequiredService<TokenService>(),
	sp.GetRequiredService<RecordingService>(), sp.GetRequiredService<DeviceRegistry>(), sp.GetRequiredService<LogStore>(), sp.GetRequiredService<WorkerGuard>(), sp.GetRequiredService<ServerInfo>(),
	config, sp.GetRequiredService<LabOrchestra.Server.Events.ServerEvents>(), sp.GetRequiredService<IHubContext<ControlHub>>(), dataDir, sp.GetRequiredService<ILogger<LabOrchestra.Server.Procedures.ProcedureService>>()));
builder.Services.AddHostedService(sp => sp.GetRequiredService<LabOrchestra.Server.Procedures.ProcedureService>());
builder.Services.AddSingleton(new LabOrchestra.Server.Widgets.ClientDirectory(clientDir is null ? null : Path.GetFullPath(clientDir)));
builder.Services.AddSingleton<LabOrchestra.Server.Widgets.WidgetService>();
builder.Services.AddHostedService(sp => sp.GetRequiredService<LabOrchestra.Server.Widgets.WidgetService>());
builder.Services.AddHostedService(sp => sp.GetRequiredService<WorkerSupervisor>());
builder.Services.AddSignalR(o => { o.MaximumReceiveMessageSize = 16 * 1024 * 1024; o.AddFilter<LabOrchestra.Server.Hubs.HubErrors>(); }).AddMessagePackProtocol();
// SignalR runs the invocations of one connection one after the other by default: then a stop could not reach a device while a
// long move of the same client is running. Calls of the control hub are independent, so they run in parallel.
builder.Services.AddSignalR().AddHubOptions<ControlHub>(o => o.MaximumParallelInvocationsPerClient = 64);
builder.Services.AddAuthentication(TokenAuthHandler.SchemeName)
	.AddScheme<AuthenticationSchemeOptions, TokenAuthHandler>(TokenAuthHandler.SchemeName, null);
builder.Services.AddAuthorization();

var app = builder.Build();

// Browsers may only open the hubs from the page served by this server (or from listed origins, e.g. a dev server).
var allowedOrigins = (config["allowed_origins"] ?? "").Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
app.Use(async (context, next) =>
{
	if (context.Request.Path.StartsWithSegments("/hub") && context.Request.Query.TryGetValue("protocol", out var asked)
		&& !(int.TryParse(asked, out var version) && Protocol.IsSupported(version)))
	{
		context.Response.StatusCode = StatusCodes.Status426UpgradeRequired;
		await context.Response.WriteAsJsonAsync(new { error = Protocol.Mismatch(asked.ToString()), protocol = Protocol.Current, version = Install.VersionText });
		return;
	}
	if (context.Request.Path.StartsWithSegments("/hub") && context.Request.Headers.TryGetValue("Origin", out var origin))
	{
		var sameOrigin = Uri.TryCreate(origin.ToString(), UriKind.Absolute, out var uri) && uri.Authority == context.Request.Host.Value;
		if (!sameOrigin && !allowedOrigins.Contains(origin.ToString()))
		{
			context.Response.StatusCode = StatusCodes.Status403Forbidden;
			return;
		}
	}
	await next();
});
{
	var marker = new RunMarker(dataDir);
	marker.Begin(Install.VersionText);
	var startup = app.Services.GetRequiredService<ILoggerFactory>().CreateLogger("LabOrchestra.Startup");
	// the first entry of every run: the tray app's log window shows "since the last start" from here (keep the words: it looks for them)
	startup.LogInformation("Server started: LabOrchestra {Version}, process {Pid}", Install.VersionText, Environment.ProcessId);
	if (marker.PreviousRunProblem is { } problem) startup.LogWarning("{Problem}", problem);
	if (unknownSettings.Count > 0)
		startup.LogWarning("{File} has settings that this LabOrchestra does not know, which are ignored (a typing mistake? names are case-sensitive): {Names}", configFile, string.Join(", ", unknownSettings));
	app.Lifetime.ApplicationStopped.Register(marker.End); // after the devices and everything else are stopped: a crash on the way leaves the marker
}
app.Services.GetRequiredService<RecordingService>().RepairInterrupted();
{
	var serverEvents = app.Services.GetRequiredService<LabOrchestra.Server.Events.ServerEvents>();
	app.Services.GetRequiredService<RecordingService>().Events = serverEvents;
	app.Services.GetRequiredService<DeviceRegistry>().OnError = (id, error) => serverEvents.Publish("device.error", new() { ["device"] = id, ["error"] = error });
}
workspace.Watch(app.Services.GetRequiredService<ILoggerFactory>().CreateLogger("LabOrchestra.Workspace"));
var controlHub = app.Services.GetRequiredService<IHubContext<ControlHub>>();
workspace.ProblemChanged += () => _ = controlHub.Clients.All.SendAsync("info", ControlHub.Info(workspace));
var views = app.Services.GetRequiredService<ViewStore>();
views.Watch();
views.Changed += () => _ = controlHub.Clients.All.SendAsync("views", views.Texts());
app.Services.GetRequiredService<LabOrchestra.Server.Network.InstrumentNetwork>().Changed += () => _ = controlHub.Clients.All.SendAsync("instrument_network");
app.Services.GetRequiredService<UpdateNotices>().Changed += notice => _ = controlHub.Clients.All.SendAsync("update_available", notice);
logStore.Added += entry => _ = controlHub.Clients.Group("logs:" + entry["source"]).SendAsync("log", entry);
app.MapGet("/api/protocol", () => new { protocol = Protocol.Current, supported = new[] { Protocol.Current } });
app.UseAuthentication();
app.UseAuthorization();
LabOrchestra.Server.Mcp.McpServer.Map(app);
// the public part of the certificate, for a computer that wants to trust it (what makes that safe is comparing the fingerprint)
app.MapGet("/api/certificate", (NetworkAccess access) => access.Certificate is { } certificate
	? Results.File(System.Text.Encoding.ASCII.GetBytes(certificate.ExportCertificatePem() + "\n"), "application/x-pem-file", "laborchestra.crt")
	: Results.NotFound());
// the licenses of the third-party code a release ships (made by packaging/notices.py; a source checkout has none: its lockfiles say it)
app.MapGet("/api/third-party-notices", () => Install.Current is { IsRelease: true } install && File.Exists(Path.Combine(install.Root, "licenses", "THIRD-PARTY-NOTICES.txt"))
	? Results.File(Path.Combine(install.Root, "licenses", "THIRD-PARTY-NOTICES.txt"), "text/plain; charset=utf-8")
	: Results.Text("This is not a release: the third-party notices are made when a release is packaged (packaging/notices.py).\n", "text/plain; charset=utf-8", statusCode: 404));
{
	var log = app.Services.GetRequiredService<ILoggerFactory>().CreateLogger("LabOrchestra.Network");
	NetworkReload.Report(network, log);
	foreach (var address in urls.Split(';', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries))
		if (Uri.TryCreate(Regex.Replace(address, @"://(\*|\+)", "://0.0.0.0"), UriKind.Absolute, out var uri) && uri.Scheme == "http" && !uri.IsLoopback)
			log.LogWarning("The setting urls makes {Address} reachable without encryption: tokens travel readable over the network. Use network access instead", address);
}
LocalControl.Map(app, passphrase);
app.MapHub<DeviceHub>("/hub/devices");
app.MapHub<ControlHub>("/hub/control");
app.MapHub<StreamHub>("/hub/streaming");

if (clientDir is not null && Directory.Exists(clientDir))
{
	var files = new PhysicalFileProvider(Path.GetFullPath(clientDir));
	app.UseDefaultFiles(new DefaultFilesOptions { FileProvider = files });
	app.UseStaticFiles(new StaticFileOptions { FileProvider = files });
	app.MapFallbackToFile("index.html", new StaticFileOptions { FileProvider = files });
}

// The order of a shutdown (Ctrl+C, the tray app, the system): what needs the devices happens first, while they and the server still answer.
app.Lifetime.ApplicationStopping.Register(() =>
{
	var log = app.Services.GetRequiredService<ILoggerFactory>().CreateLogger("LabOrchestra.Shutdown");
	try
	{
		// 1. procedures are aborted: their cleanup brings devices into a safe state (and may close their recordings)
		app.Services.GetRequiredService<LabOrchestra.Server.Procedures.ProcedureService>().AbortAllAsync().GetAwaiter().GetResult();
		// 2. a recording that is still open is closed, with the devices' own data, and says why
		var recordings = app.Services.GetRequiredService<RecordingService>();
		if (recordings.Status().TryGetValue("name", out _)) recordings.StopForShutdown();
	}
	catch (Exception e) { log.LogError(e, "The shutdown could not finish the procedures or the recording"); }
	finally { app.Services.GetRequiredService<WorkerSupervisor>().StopDevices(); } // 3. the devices
});

app.Lifetime.ApplicationStarted.Register(() =>
{
	Console.WriteLine($"\nLabOrchestra is running at {firstUrl}");
	Console.WriteLine($"Login: {firstUrl}/#token={passphrase}");
	if (network.Active)
	{
		Console.WriteLine($"Other computers: {string.Join(", ", network.Names.Select(n => NetworkNames.Url(n, network.Port)))}");
		Console.WriteLine($"Certificate fingerprint (SHA-256): {ServerCertificate.Fingerprint(network.Certificate!)}");
	}
	else if (network.Problem is not null) Console.WriteLine($"Network access does not work: {network.Problem}");
	Console.WriteLine($"Workspace: {workspace.Path} ({(workspace.HasDevicesFile ? $"{workspace.Devices.Count} device(s)" : "no devices.json yet")})");
	Console.WriteLine($"Recordings: {app.Services.GetRequiredService<RecordingDirectory>().Pattern}");
	if (configFile is not null) Console.WriteLine($"Settings: {Path.GetFullPath(configFile)}{(File.Exists(configFile) ? "" : " (not there yet: defaults)")}");
	Console.WriteLine(clientDir is null ? "No client found (build it with 'pnpm build' in client/)\n" : $"Client: {Path.GetFullPath(clientDir)}\n");
});

app.Run();
return 0;

static List<LabOrchestra.Server.Drivers.PluginFolder> PluginFolders(IConfiguration config, string workspacePath) =>
[
	new(Path.Combine(AppContext.BaseDirectory, "plugins"), Dynamic: false),
	new(Path.GetFullPath(Path.Combine(workspacePath, "plugins")), Dynamic: true),
	.. (config["plugin_dirs"] ?? "").Split(';', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries).Select(d => new LabOrchestra.Server.Drivers.PluginFolder(Path.GetFullPath(d, workspacePath), Dynamic: true)),
];

static string[] WithoutUrls(string[] args)
{
	var kept = new List<string>();
	for (var i = 0; i < args.Length; i++)
		if (args[i].Equals("--urls", StringComparison.OrdinalIgnoreCase)) i++;
		else if (!args[i].StartsWith("--urls=", StringComparison.OrdinalIgnoreCase)) kept.Add(args[i]);
	return [.. kept];
}

/// <summary>A setting that is a number (a point for decimals), or its default; anything else is an error that names the setting and what it takes.</summary>
static double Number(string name, string? text, double fallback, string takes)
{
	if (string.IsNullOrWhiteSpace(text)) return fallback;
	if (double.TryParse(text, System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out var value) && double.IsFinite(value) && value >= 0) return value;
	throw new InvalidOperationException($"The setting {name} is \"{text}\", but it takes {takes}, such as {fallback.ToString(System.Globalization.CultureInfo.InvariantCulture)} (in config.json, LABORCHESTRA_{name.ToUpperInvariant()} or --{name.Replace('_', '-')})");
}

static string? ReadSetting(string file, string name)
{
	try { return ServerConfigFile.Read(file).GetValueOrDefault(name); }
	catch (InvalidOperationException e)
	{
		Console.Error.WriteLine(e.Message + " (it is ignored)");
		return null;
	}
}
