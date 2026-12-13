using System.Text.Json;
using LabOrchestra.Server.Devices;
using LabOrchestra.Server.Drivers;
using LabOrchestra.Server.Logging;
using LabOrchestra.Server.Procedures;
using LabOrchestra.Server.Supervision;

namespace LabOrchestra.Server;

/// <summary>
/// <c>LabOrchestra.Server --preflight --config_file …</c>: would this version work with the lab's setup? Asked by the tray app before it
/// installs an update (of the new version) or goes back (of the old one), while the other server keeps running. It reads the workspace, loads
/// the plugins, builds the Python environments of the devices and procedures and loads their classes in them. It <b>starts no device</b> (no
/// hardware is opened: loading a device file must not do that) and writes nothing into the workspace or the server's data, except
/// environments, which are only ever added.
/// <para>Prints one line <c>LABORCHESTRA-PREFLIGHT {"format": 1, "problems": [{"what": …, "message": …}]}</c>. <c>what</c> names the thing that
/// does not work (<c>device:pressure</c>) the same way in every version, so that the answers of two versions can be compared. <b>A part of the
/// contract between versions: only add to it.</b></para>
/// </summary>
public static class Preflight
{
	public const string Option = "--preflight";
	public const string Marker = "LABORCHESTRA-PREFLIGHT ";

	private sealed record Problem(string what, string message);

	private sealed class Warnings : ILogger
	{
		public List<string> Lines { get; } = [];
		public IDisposable? BeginScope<TState>(TState state) where TState : notnull => null;
		public bool IsEnabled(LogLevel level) => level >= LogLevel.Warning;
		public void Log<TState>(LogLevel level, EventId id, TState state, Exception? exception, Func<TState, Exception?, string> format)
		{
			if (IsEnabled(level)) Lines.Add(format(state, exception));
		}
	}

	private sealed class Logger<T>(ILogger inner) : ILogger<T>
	{
		public IDisposable? BeginScope<TState>(TState state) where TState : notnull => inner.BeginScope(state);
		public bool IsEnabled(LogLevel level) => inner.IsEnabled(level);
		public void Log<TState>(LogLevel level, EventId id, TState state, Exception? exception, Func<TState, Exception?, string> format) => inner.Log(level, id, state, exception, format);
	}

	public static async Task<int> RunAsync(IConfiguration config, string dataDir, Install install)
	{
		var problems = new List<Problem>();
		Environment.SetEnvironmentVariable("PYTHONDONTWRITEBYTECODE", "1"); // no __pycache__ in the workspace from only looking
		var logFolder = Directory.CreateTempSubdirectory("laborchestra-preflight-");
		try { await CheckAsync(config, dataDir, install, new LogStore(logFolder.FullName), problems); }
		catch (Exception e) { problems.Add(new("server", $"The check could not be finished: {e.Message}")); }
		finally
		{
			try { logFolder.Delete(recursive: true); }
			catch (IOException) { }
		}
		Console.WriteLine(Marker + JsonSerializer.Serialize(new { format = 1, problems }));
		return 0;
	}

	private static async Task CheckAsync(IConfiguration config, string dataDir, Install install, LogStore logs, List<Problem> problems)
	{
		var folder = Path.GetFullPath(config["workspace"] ?? install.DefaultWorkspace(Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments)));
		if (!Directory.Exists(folder)) return; // nothing there yet that could stop working
		Workspace workspace;
		try { workspace = Workspace.Load(folder); }
		catch (Exception e) when (e is InvalidOperationException or IOException or UnauthorizedAccessException)
		{
			problems.Add(new("workspace", e.Message));
			return;
		}
		using var _ = workspace;
		if (workspace.Problem is { } broken)
		{
			problems.Add(new("workspace", broken));
			return;
		}
		problems.AddRange(ViewStore.Problems(folder).Select(p => new Problem($"view:{p.Id}", p.Message)));
		if (new PresetStore(folder).List().Problem is { } presets) problems.Add(new("presets", presets));

		var warnings = new Warnings();
		var drivers = new DriverCatalog([new(Path.Combine(AppContext.BaseDirectory, "plugins"), false), new(Path.Combine(folder, "plugins"), false),
			.. (config["plugin_dirs"] ?? "").Split(';', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries).Select(d => new PluginFolder(Path.GetFullPath(d, folder), false))], new Logger<DriverCatalog>(warnings));
		problems.AddRange(drivers.Failed.Select(f => new Problem($"plugin:{f.Plugin}", f.Message)));

		var environments = new EnvironmentManager(config, dataDir, logs, new Logger<EnvironmentManager>(warnings), folder);
		async Task TryAsync(string what, Func<Task> work)
		{
			try { await work(); }
			catch (Exception e) { problems.Add(new(what, e.Message)); } // whatever goes wrong is the answer
		}
		foreach (var (id, device) in workspace.Devices.OrderBy(d => d.Key, StringComparer.Ordinal))
		{
			Console.WriteLine($"Checking the device {id}");
			if (device.Remote == true) continue; // its worker runs elsewhere, with its own installation
			await TryAsync($"device:{id}", async () =>
			{
				if (device.Driver is not null && !Workspace.IsShippedPython(device))
				{
					var type = drivers.Find(device.Driver) ?? throw new InvalidOperationException(drivers.Missing(device.Driver));
					DriverSchema.Build(device.Driver, type); // a plugin built against another version of the SDK fails here
					return;
				}
				var file = workspace.PythonFile(device);
				var python = file is null
					? await environments.GetPackagePythonAsync("_preflight", device.Package!, device.Python, CancellationToken.None)
					: await environments.GetPythonAsync("_preflight", file, device.Python, CancellationToken.None);
				// loads the class, as "Look inside" of the Devices page does; it does not start the device
				var target = file ?? (device.Entry is null ? null : $"entry:{device.Entry}");
				if (target is not null) await DeviceCatalog.RunModuleAsync(folder, python, "laborchestra.worker", [target, "--describe"], "LABORCHESTRA-SCHEMA ", device.File ?? device.Driver ?? device.Package!, CancellationToken.None);
			});
		}
		var procedures = Path.Combine(folder, "procedures");
		if (!Directory.Exists(procedures)) return;
		foreach (var file in Directory.EnumerateFiles(procedures, "*.py").Where(f => Workspace.IsVisible(f) && !Path.GetFileName(f).StartsWith('_')).Order(StringComparer.Ordinal))
		{
			var name = Path.GetFileName(file);
			Console.WriteLine($"Checking the procedure file {name}");
			await TryAsync($"procedure:{name}", async () =>
			{
				var python = await environments.GetPythonAsync("_preflight", file, null, CancellationToken.None);
				await DeviceCatalog.RunModuleAsync(folder, python, "laborchestra.procedure_runner", [file, "--describe"], "LABORCHESTRA-PROCEDURES ", name, CancellationToken.None);
			});
		}
	}
}
