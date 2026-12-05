using System.Diagnostics;
using System.Text.Json;
using LabOrchestra.Server.Auth;
using LabOrchestra.Server.Devices;
using LabOrchestra.Server.Logging;

namespace LabOrchestra.Server.Supervision;

/// <summary>
/// A device that runs in an editor: <c>laborchestra dev devices/gauge.py</c> (also what the debug configuration of VS Code runs) starts the
/// device's worker in <b>its own process</b>, so that a debugger can stop in it and its output and errors appear in that terminal. To the server
/// it is the device, connected as any worker is. While it runs, the server's own worker of that device is stopped (a serial port cannot be
/// opened twice) and nothing restarts it. Only from this computer.
/// <para>The session ends when the editor's process ends (a stopped debugger kills it: the server watches the process id, so a long pause at a
/// breakpoint never counts), when "Stop editing" is pressed, when the device is removed, or when the editor never connects. The server's worker
/// then starts again. A restart of the server ends every session (the token is gone with it).</para>
/// </summary>
public sealed class EditorSessions(
	Workspace workspace, WorkerSupervisor supervisor, EnvironmentManager environments, TokenService tokens, SettingsStore settings,
	ServerInfo info, DeviceRegistry registry, LogStore logs, ILogger<EditorSessions> log) : BackgroundService
{
	private static readonly TimeSpan NeverConnected = TimeSpan.FromMinutes(15);
	private static readonly TimeSpan EditorEnds = TimeSpan.FromSeconds(6);

	private sealed record Session(int Pid, DateTime Started, int Registrations);

	private readonly Dictionary<string, Session> _sessions = new();
	private readonly object _lock = new();

	public bool IsActive(string id)
	{
		lock (_lock) return _sessions.ContainsKey(id);
	}

	private static bool SamePath(string a, string b) =>
		string.Equals(Path.GetFullPath(a), Path.GetFullPath(b), OperatingSystem.IsWindows() || OperatingSystem.IsMacOS() ? StringComparison.OrdinalIgnoreCase : StringComparison.Ordinal);

	/// <summary>Which device, and in which environment it has to run: nothing is changed. Names the device by its <paramref name="file"/> (the
	/// full path) or by <paramref name="id"/>.</summary>
	public async Task<Dictionary<string, object?>> PrepareAsync(string? file, string? id, CancellationToken cancel)
	{
		var (deviceId, device) = Find(file, id);
		var python = device.Package is not null
			? await environments.GetPackagePythonAsync("_editor", device.Package, device.Python, cancel)
			: await environments.GetPythonAsync("_editor", Workspace.ResolveFile(workspace.Path, device.File!), device.Python, cancel);
		return new()
		{
			["id"] = deviceId, ["python"] = python, ["workspace"] = workspace.Path,
			["target"] = device.Package is not null ? $"entry:{device.Entry}" : Workspace.ResolveFile(workspace.Path, device.File!),
		};
	}

	private (string Id, DeviceConfig Device) Find(string? file, string? id)
	{
		if (id is null)
		{
			if (string.IsNullOrWhiteSpace(file)) throw new ArgumentException("Name the device file, or its id");
			var found = workspace.Devices.Where(d => d.Value.File is not null && SamePath(Workspace.ResolveFile(workspace.Path, d.Value.File), file)).Select(d => d.Key).Order().ToList();
			if (found.Count == 0) throw new ArgumentException($"{file} is not a device of this server: add it to devices.json first (Devices page, “Add existing…”)");
			if (found.Count > 1) throw new ArgumentException($"{Path.GetFileName(file)} is used by the devices {string.Join(", ", found)}: say which one (--id)");
			id = found[0];
		}
		if (!workspace.Devices.TryGetValue(id, out var device)) throw new ArgumentException($"There is no device '{id}'");
		if (device.Driver is not null) throw new ArgumentException($"'{id}' is a C# device, which runs inside the server: attach a debugger to the server instead");
		if (device.Remote == true) throw new ArgumentException($"'{id}' runs on another machine: start its worker there");
		return (id, device);
	}

	/// <summary>The device is the editor's from now on. Returns what its process needs to run as that device: the options (secrets resolved),
	/// the saved settings, and a token that is good for this device only.</summary>
	public async Task<Dictionary<string, object?>> BeginAsync(string id, int pid)
	{
		var (_, device) = Find(null, id);
		try { using var _ = Process.GetProcessById(pid); }
		catch (ArgumentException) { throw new ArgumentException($"There is no process {pid}"); }
		lock (_lock) if (_sessions.ContainsKey(id)) throw new InvalidOperationException($"The device '{id}' runs in an editor already: end that first");
		var config = supervisor.ResolveConfig(device); // before anything is stopped: a secret that is not defined says so now
		await supervisor.HoldAsync(id);
		lock (_lock) _sessions[id] = new(pid, DateTime.UtcNow, registry.Get(id)?.Registrations ?? 0);
		var token = tokens.IssueDeviceToken(id);
		logs.Add($"device:{id}", "INFO", "supervisor", $"Running in an editor (process {pid})");
		log.LogInformation("The device {Device} runs in an editor (process {Pid})", id, pid);
		return new()
		{
			["device_id"] = id, ["url"] = info.WorkerUrl, ["token"] = token,
			["config"] = Plain.FromJson(JsonDocument.Parse(config).RootElement),
			["settings"] = settings.Load(id) is { } saved ? Plain.FromJson(JsonDocument.Parse(saved).RootElement) : new Dictionary<string, object?>(),
		};
	}

	/// <summary>Ends the session: the editor's process is given a moment to stop (it notices by itself), then the server's worker starts again.</summary>
	public async Task EndAsync(string id, string why, bool waitForEditor)
	{
		Session? session;
		lock (_lock) { _sessions.Remove(id, out session); }
		if (session is null) return;
		tokens.RevokeDeviceTokens(id); // from now on the editor's process cannot take part any more
		if (waitForEditor) await WaitForEndAsync(session.Pid);
		logs.Add($"device:{id}", "INFO", "supervisor", $"The editor session ended: {why}");
		log.LogInformation("The editor session of {Device} ended: {Why}", id, why);
		await supervisor.ReleaseAsync(id);
	}

	private static async Task WaitForEndAsync(int pid)
	{
		var end = DateTime.UtcNow + EditorEnds;
		while (DateTime.UtcNow < end && IsRunning(pid)) await Task.Delay(200);
	}

	private static bool IsRunning(int pid)
	{
		try
		{
			using var process = Process.GetProcessById(pid);
			return !process.HasExited;
		}
		catch (ArgumentException) { return false; }
		catch (InvalidOperationException) { return false; }
	}

	protected override async Task ExecuteAsync(CancellationToken stoppingToken)
	{
		using var timer = new PeriodicTimer(TimeSpan.FromSeconds(2));
		try
		{
			while (await timer.WaitForNextTickAsync(stoppingToken))
			{
				List<(string Id, Session Session)> sessions;
				lock (_lock) sessions = _sessions.Select(s => (s.Key, s.Value)).ToList();
				foreach (var (id, session) in sessions)
				{
					string? why = null;
					if (!IsRunning(session.Pid)) why = "the editor's process ended";
					else if (!workspace.Devices.ContainsKey(id)) why = "the device was removed";
					else if (DateTime.UtcNow - session.Started > NeverConnected && (registry.Get(id)?.Registrations ?? 0) == session.Registrations) why = "the editor never connected";
					if (why is not null) await EndAsync(id, why, waitForEditor: false);
				}
			}
		}
		catch (OperationCanceledException) { }
	}
}
