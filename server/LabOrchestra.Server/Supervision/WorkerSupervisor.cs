using System.Text;
using System.Diagnostics;
using System.Text.Json;
using LabOrchestra.Server.Auth;
using LabOrchestra.Server.Devices;
using LabOrchestra.Server.Logging;

namespace LabOrchestra.Server.Supervision;

public sealed record ServerInfo(string WorkerUrl);

/// <summary>
/// Keeps one Python worker process per device of devices.json: starts it, restarts it with increasing delays when
/// it ends, and follows changes of the file (new devices start, removed ones stop, changed ones restart). The server
/// keeps each worker's stdin open: when the server dies, the operating system closes it and the worker stops by itself.
/// </summary>
public sealed class WorkerSupervisor(
	Workspace workspace,
	DeviceRegistry registry,
	LogStore logs,
	SettingsStore settings,
	SecretStore secrets,
	EnvironmentManager environments,
	Drivers.DriverCatalog drivers,
	TokenService tokens,
	Recording.RecordingService recordings,
	WorkerGuard guard,
	WorkerResources resources,
	ServerInfo info,
	ILogger<WorkerSupervisor> log) : BackgroundService
{
	private static readonly TimeSpan MaxDelay = TimeSpan.FromSeconds(30);
	private static readonly TimeSpan StopGrace = TimeSpan.FromSeconds(4);

	private sealed record Runner(DeviceConfig Config, string Signature, CancellationTokenSource Cancel, Task Task);

	private readonly Dictionary<string, Runner> _runners = new();
	private readonly SemaphoreSlim _gate = new(1, 1);
	private readonly Dictionary<string, DateTime> _loaded = new(); // the time of the file each worker started from
	private readonly HashSet<string> _held = new(); // devices that run in an editor: no worker of ours, and nothing restarts them
	private readonly HashSet<string> _suspended = new(); // devices that are stopped for a moment (their plugin is replaced)
	private readonly HashSet<string> _stopped = new(); // devices that somebody stopped by hand: they stay so until started (not saved: a server start starts all)
	private CancellationToken _stop;
	private bool _waitingForRecording;

	private readonly CancellationTokenSource _stopDevices = new();

	/// <summary>Tells every device to stop (part of the server's shutdown, after the procedures and the recording).</summary>
	public void StopDevices() => _stopDevices.Cancel();

	protected override async Task ExecuteAsync(CancellationToken stoppingToken)
	{
		// The workers are stopped as soon as the shutdown has done what needs them (see StopDevices), not when this service's turn comes: the web
		// server is stopped first and waits for the workers' connections, which only close once the workers have been told to stop.
		using var combined = CancellationTokenSource.CreateLinkedTokenSource(stoppingToken, _stopDevices.Token);
		var stop = _stop = combined.Token;
		guard.KillLeftovers(); // before any device opens its hardware again
		await ReconcileAsync();
		workspace.Changed += () => _ = ReconcileAsync();
		try { await WatchSourcesAsync(stop); } catch (OperationCanceledException) { }
		log.LogInformation("Stopping the workers");
		await _gate.WaitAsync(CancellationToken.None);
		try { await Task.WhenAll(_runners.Values.Select(r => r.Task)); } finally { _gate.Release(); }
		log.LogInformation("All workers stopped");
	}

	private bool IsHeldCore(string id) { lock (_held) return _held.Contains(id) || _suspended.Contains(id) || _stopped.Contains(id); }

	public bool IsHeld(string id) => IsHeldCore(id);

	/// <summary>The device is to run in an editor (see EditorSessions): its worker ends and nothing starts a new one until <see cref="ReleaseAsync"/>.
	/// What the editor then connects as is the device; the server does not tell the two apart.</summary>
	public async Task HoldAsync(string id)
	{
		await _gate.WaitAsync();
		try
		{
			if (!_runners.TryGetValue(id, out var runner)) throw new InvalidOperationException($"There is no device '{id}'");
			lock (_held) if (!_held.Add(id)) throw new InvalidOperationException($"The device '{id}' runs in an editor already");
			await StopRunnerAsync(id); // its hardware is free when this returns
			var cancel = CancellationTokenSource.CreateLinkedTokenSource(_stop);
			_runners[id] = new Runner(runner.Config, runner.Signature, cancel, Task.Run(() => SuperviseHeldAsync(id, cancel.Token), CancellationToken.None));
			registry.SetHeld(id, true);
			logs.Add($"device:{id}", "INFO", "supervisor", "The device runs in an editor now: the server does not start a worker of its own");
		}
		finally { _gate.Release(); }
	}

	/// <summary>The editor is done: the server starts the device again from devices.json.</summary>
	public async Task ReleaseAsync(string id)
	{
		await _gate.WaitAsync();
		try
		{
			lock (_held) if (!_held.Remove(id)) return;
			await StopRunnerAsync(id);
			tokens.RevokeDeviceTokens(id);
			registry.SetHeld(id, false);
			if (!workspace.Devices.TryGetValue(id, out var device)) { registry.Remove(id); return; }
			logs.Add($"device:{id}", "INFO", "supervisor", "The editor is done: starting the device again");
			StartRunner(id, device, SignatureOf(device));
		}
		finally { _gate.Release(); }
	}

	private static string SignatureOf(DeviceConfig device) => JsonSerializer.Serialize(device with { Description = null, AutoRestart = null }); // neither restarts anything

	/// <summary>Stops these devices for a moment, with a status that says why (their plugin is replaced). They keep their place; <see cref="ResumeAsync"/> starts them.</summary>
	public async Task SuspendAsync(IEnumerable<string> ids, string message)
	{
		await _gate.WaitAsync();
		try
		{
			foreach (var id in ids)
			{
				if (!_runners.TryGetValue(id, out var runner)) continue;
				lock (_held) if (_held.Contains(id) || _stopped.Contains(id) || !_suspended.Add(id)) continue;
				await StopRunnerAsync(id);
				var cancel = CancellationTokenSource.CreateLinkedTokenSource(_stop);
				_runners[id] = new Runner(runner.Config, runner.Signature, cancel, Task.Run(() => SuperviseHeldAsync(id, cancel.Token, message), CancellationToken.None));
				logs.Add($"device:{id}", "INFO", "supervisor", message);
			}
		}
		finally { _gate.Release(); }
	}

	public async Task ResumeAsync(IEnumerable<string> ids)
	{
		await _gate.WaitAsync();
		try
		{
			foreach (var id in ids)
			{
				lock (_held) if (!_suspended.Remove(id)) continue;
				await StopRunnerAsync(id);
				if (workspace.Devices.TryGetValue(id, out var device)) StartRunner(id, device, SignatureOf(device));
				else registry.Remove(id);
			}
		}
		finally { _gate.Release(); }
	}

	/// <summary>Devices with a C# driver of this name that are in the status "error": started again at once (a plugin has appeared that provides it).</summary>
	public async Task RestartFailedDriverDevicesAsync(IReadOnlyCollection<string> drivers)
	{
		foreach (var (id, device) in workspace.Devices.Where(d => d.Value.Driver is not null && drivers.Contains(d.Value.Driver)).ToList())
			if (registry.Get(id)?.Status is "error" or "stopped") await RestartAsync(id);
	}

	private async Task SuperviseHeldAsync(string id, CancellationToken stop, string? message = null)
	{
		registry.Declare(id);
		registry.SetStatus(id, "waiting", message ?? "Waiting for the editor: start the device with “laborchestra dev” (or its debug configuration in VS Code)");
		try { await Task.Delay(Timeout.Infinite, stop); } catch (OperationCanceledException) { }
		registry.SetStatus(id, "stopped");
	}

	/// <summary>Notices when a device's file changed after its worker started; with auto_restart the device starts again.</summary>
	private async Task WatchSourcesAsync(CancellationToken stop)
	{
		using var timer = new PeriodicTimer(TimeSpan.FromSeconds(1));
		while (await timer.WaitForNextTickAsync(stop))
		{
			List<(string Id, bool Auto)> changed = [];
			await _gate.WaitAsync(stop);
			try
			{
				foreach (var (id, runner) in _runners)
				{
					if (IsHeldCore(id)) continue; // the editor has its own copy of the file
					if (runner.Config.File is null || !_loaded.TryGetValue(id, out var loaded)) continue;
					var path = Workspace.ResolveFile(workspace.Path, runner.Config.File);
					var missing = !File.Exists(path); // removed or renamed: the device runs on what it loaded; the page says so, and nothing restarts it into an error
					registry.SetFileMissing(id, missing);
					var now = missing ? loaded : File.GetLastWriteTimeUtc(path);
					var isChanged = now != loaded;
					registry.SetChanged(id, isChanged);
					// a service restarts by itself unless told otherwise: it has no hardware that a restart could touch
					var isService = (registry.Get(id)?.Schema as Dictionary<string, object?>)?.GetValueOrDefault("kind") as string == "service";
					if (isChanged && (runner.Config.AutoRestart ?? isService)) changed.Add((id, true));
				}
			}
			finally { _gate.Release(); }
			// a restart cuts the device out of a recording that is going on: it waits (the file still differs, so the next look finds it again)
			if (changed.Count > 0 && recordings.Status().ContainsKey("name"))
			{
				if (!_waitingForRecording) log.LogInformation("A device file changed: waiting for the recording to end before {Devices} restart(s)", string.Join(", ", changed.Select(c => c.Id)));
				_waitingForRecording = true;
				continue;
			}
			_waitingForRecording = false;
			foreach (var (id, _) in changed)
			{
				logs.Add($"device:{id}", "INFO", "supervisor", "The device file changed; restarting (auto_restart)");
				await RestartAsync(id);
			}
		}
	}

	/// <summary>Makes the running workers match devices.json.</summary>
	public async Task ReconcileAsync()
	{
		await _gate.WaitAsync();
		try
		{
			var wanted = workspace.Devices;
			foreach (var id in _runners.Keys.Except(wanted.Keys).ToList())
			{
				lock (_held) { _held.Remove(id); _suspended.Remove(id); _stopped.Remove(id); }
				registry.SetHeld(id, false);
				await StopRunnerAsync(id);
				registry.Remove(id);
				log.LogInformation("Device {Device} removed", id);
			}
			foreach (var (id, device) in wanted)
			{
				var signature = SignatureOf(device);
				if (IsHeldCore(id)) continue; // what the device is when the editor is done is read then
				if (_runners.TryGetValue(id, out var running))
				{
					if (running.Signature == signature) continue;
					logs.Add($"device:{id}", "INFO", "supervisor", "The configuration changed, restarting");
					await StopRunnerAsync(id);
				}
				StartRunner(id, device, signature);
			}
		}
		finally { _gate.Release(); }
	}

	/// <summary>Stops a device by hand (its worker ends, nothing restarts it, not even a changed file or a changed configuration) until
	/// <see cref="StartAsync"/>. False: there is no such device. The state is not saved: when the server starts, every device starts.</summary>
	public async Task<bool> StopAsync(string id)
	{
		await _gate.WaitAsync();
		try
		{
			if (!_runners.TryGetValue(id, out var runner)) return false;
			if (IsHeldCore(id)) throw new InvalidOperationException($"The device '{id}' is in an editor or being replaced: end that first");
			logs.Add($"device:{id}", "INFO", "supervisor", "Stopped by hand");
			lock (_held) _stopped.Add(id);
			await StopRunnerAsync(id);
			var cancel = CancellationTokenSource.CreateLinkedTokenSource(_stop);
			_runners[id] = new Runner(runner.Config, runner.Signature, cancel, Task.Run(() => SuperviseStoppedAsync(id, cancel.Token), CancellationToken.None));
			return true;
		}
		finally { _gate.Release(); }
	}

	/// <summary>Starts a device that was stopped by hand. False: there is no such device (a device that runs is left alone).</summary>
	public async Task<bool> StartAsync(string id)
	{
		await _gate.WaitAsync();
		try
		{
			if (!_runners.TryGetValue(id, out var runner)) return false;
			lock (_held) if (!_stopped.Remove(id)) return true;
			logs.Add($"device:{id}", "INFO", "supervisor", "Started by hand");
			await StopRunnerAsync(id);
			// what devices.json says now (it may have changed while the device was stopped)
			if (workspace.Devices.TryGetValue(id, out var device)) StartRunner(id, device, SignatureOf(device));
			else registry.Remove(id);
			return true;
		}
		finally { _gate.Release(); }
	}

	private async Task SuperviseStoppedAsync(string id, CancellationToken stop)
	{
		registry.Declare(id);
		registry.SetStatus(id, "stopped"); // no text: it is not an error (the field for the message is shown in red)
		try { await Task.Delay(Timeout.Infinite, stop); } catch (OperationCanceledException) { }
	}

	public async Task<bool> RestartAsync(string id)
	{
		await _gate.WaitAsync();
		try
		{
			if (!_runners.TryGetValue(id, out var runner)) return false;
			if (IsHeldCore(id)) throw new InvalidOperationException($"The device '{id}' runs in an editor: end that first (the debugger, or “Stop editing” on its card)");
			logs.Add($"device:{id}", "INFO", "supervisor", "Restart requested");
			await StopRunnerAsync(id);
			StartRunner(id, runner.Config, runner.Signature);
			return true;
		}
		finally { _gate.Release(); }
	}

	/// <summary>Devices that use the secret start again, so that a newly defined secret takes effect at once.</summary>
	public async Task SecretChangedAsync(string name)
	{
		string[] affected;
		await _gate.WaitAsync();
		try { affected = _runners.Where(r => UsesSecret(r.Value.Config, name)).Select(r => r.Key).ToArray(); }
		finally { _gate.Release(); }
		foreach (var id in affected) await RestartAsync(id);
	}

	private static bool UsesSecret(DeviceConfig device, string name) =>
		device.Config?.Values.Any(v => SecretName(v) == name) == true;

	private void StartRunner(string id, DeviceConfig device, string signature)
	{
		var cancel = CancellationTokenSource.CreateLinkedTokenSource(_stop);
		_runners[id] = new Runner(device, signature, cancel, Task.Run(() => device.Remote == true ? SuperviseRemoteAsync(id, cancel.Token) : RunsPython(device) ? SuperviseAsync(id, device, cancel.Token) : SuperviseDriverAsync(id, device, cancel.Token), CancellationToken.None));
	}

	/// <summary>Whether a device runs in a Python worker: a file, a package, or a Python driver that ships with LabOrchestra (<c>"driver"</c> names those
	/// and C# drivers alike; a name that is both is refused when the device starts).</summary>
	private bool RunsPython(DeviceConfig device) => device.Driver is null || (Workspace.IsShippedPython(device) && drivers.Find(device.Driver) is null);

	private async Task StopRunnerAsync(string id)
	{
		if (!_runners.Remove(id, out var runner)) return;
		runner.Cancel.Cancel();
		try { await runner.Task; } catch (Exception e) { log.LogWarning("Stopping {Device}: {Message}", id, e.Message); }
		runner.Cancel.Dispose();
	}

	/// <summary>The same loop for a C# device: it runs inside the server, and is started again with increasing delays when it fails.</summary>
	private async Task SuperviseDriverAsync(string id, DeviceConfig device, CancellationToken stop)
	{
		var delay = TimeSpan.FromMilliseconds(250);
		string? lost = null; // why the instrument could not be reached: while it stays away the device stays "offline" and the log says it once
		registry.Declare(id);
		while (!stop.IsCancellationRequested)
		{
			var started = DateTime.UtcNow;
			try
			{
				if (lost is null) registry.SetStatus(id, "starting");
				var type = drivers.Find(device.Driver!) ?? throw new InvalidOperationException(drivers.Missing(device.Driver!));
				if (Workspace.ShippedPythonFile(device.Driver!) is not null)
					throw new InvalidOperationException($"'{device.Driver}' is both a C# driver (of a plugin) and a Python driver that ships with LabOrchestra: give the plugin's driver another name ([Driver(\"...\")])");
				if (lost is null) logs.Add($"device:{id}", "INFO", "supervisor", $"Starting the driver '{device.Driver}'");
				await new Drivers.InProcessDevice(id, device with { Config = ResolvedOptions(device) }, type, registry, logs, settings) // secrets resolved, as for a worker
				{
					Connected = () =>
					{
						if (lost is null) return;
						lost = null;
						logs.Add($"device:{id}", "INFO", "supervisor", "Online again");
					},
				}.RunAsync(stop);
				break; // stopped
			}
			catch (OperationCanceledException) when (stop.IsCancellationRequested) { break; }
			catch (Exception e) when (Drivers.ErrorTypes.IsConnectionLoss(e))
			{
				// the instrument cannot be reached: offline, not a broken driver (as a ConnectionError of a Python device); said once, then tried
				// again quietly until it answers or the reason changes
				registry.SetStatus(id, "offline", e.Message);
				if (lost != e.Message)
					logs.Add($"device:{id}", "WARNING", "supervisor", $"Connection lost: {e.Message}; trying again by itself (at least every {MaxDelay.TotalSeconds.ToString("0.#", System.Globalization.CultureInfo.InvariantCulture)} s)");
				lost = e.Message;
			}
			catch (Exception e)
			{
				lost = null;
				registry.SetStatus(id, "error", e.Message);
				log.LogWarning("The device {Device} failed: {Message}", id, e.Message);
				logs.Add($"device:{id}", "ERROR", "supervisor", $"{e.GetType().Name}: {e.Message}; starting again in {delay.TotalSeconds.ToString("0.#", System.Globalization.CultureInfo.InvariantCulture)} s", Tracebacks.Tidy(e.ToString()));
			}
			if (DateTime.UtcNow - started > TimeSpan.FromSeconds(30)) delay = TimeSpan.FromMilliseconds(250);
			try { await Task.Delay(delay, stop); } catch (OperationCanceledException) { break; }
			delay = TimeSpan.FromMilliseconds(Math.Min(delay.TotalMilliseconds * 2, MaxDelay.TotalMilliseconds));
			if (lost is null) registry.Declare(id); // offline stays offline (with its reason) while it is tried again
		}
		registry.SetStatus(id, "stopped");
	}

	/// <summary>A device whose worker runs on another machine: nothing to start here, the worker connects with a token (create_token).</summary>
	private async Task SuperviseRemoteAsync(string id, CancellationToken stop)
	{
		registry.Declare(id);
		registry.SetStatus(id, "waiting", "Waiting for a worker on another machine: create a token for this device and start the worker with it");
		logs.Add($"device:{id}", "INFO", "supervisor", "Waiting for a remote worker");
		try { await Task.Delay(Timeout.Infinite, stop); } catch (OperationCanceledException) { }
		registry.SetStatus(id, "stopped");
	}

	private async Task SuperviseAsync(string id, DeviceConfig device, CancellationToken stop)
	{
		var delay = TimeSpan.FromMilliseconds(250);
		var kindHint = device.File is { } f && (f.StartsWith("services/") || f.StartsWith("services\\")) ? "service" : null;
		registry.Declare(id, kindHint);
		while (!stop.IsCancellationRequested)
		{
			var tail = new Queue<string>();
			var started = DateTime.UtcNow;
			var registrations = registry.Get(id)?.Registrations ?? 0;
			Process? process = null;
			WorkerOutput? output = null;
			try
			{
				registry.SetStatus(id, "preparing");
				string python;
				if (device.Package is not null) python = await environments.GetPackagePythonAsync(id, device.Package, device.Python, stop);
				else
				{
					var file = workspace.PythonFile(device) ?? throw new InvalidOperationException($"There is no driver '{device.Driver}'");
					if (!File.Exists(file))
						throw new FileNotFoundException($"The file {device.File} does not exist: it was removed or renamed. Put it back, change \"file\" of the device in devices.json (or on the Devices page), or remove the device.");
					lock (_loaded) _loaded[id] = File.Exists(file) ? File.GetLastWriteTimeUtc(file) : DateTime.MinValue;
					python = await environments.GetPythonAsync(id, file, device.Python, stop);
				}
				registry.SetMissingPackages(id, null);
				registry.SetStatus(id, "starting");
				// log records are left out: the worker sends them over the hub (and if it never registers, they are added from the tail below)
				output = new WorkerOutput(e => { if (!e.Record) logs.Add($"device:{id}", e.Level, "process", e.Message, e.Trace); });
				process = Start(id, device, python, tokens.IssueDeviceToken(id), tail, output);
				resources.Watch(id, process);
				log.LogInformation("Started the worker of {Device} (pid {Pid})", id, process.Id);
				logs.Add($"device:{id}", "INFO", "supervisor", $"Started the worker (pid {process.Id})");
				await process.WaitForExitAsync(stop);
				output.Flush();
				string[] lines;
				lock (tail) lines = tail.ToArray();
				var records = WorkerOutput.Group(lines).Where(e => e.Record);
				if ((registry.Get(id)?.Registrations ?? 0) != registrations)
				{
					// it came up and sent its records over the hub, but those of its last moments may not have gone out before it ended:
					// keep those the device's log does not have
					var known = logs.Get($"device:{id}", null, 0, 500).Select(e => e["message"] as string).ToHashSet();
					records = records.Where(e => !known.Contains(e.Message)).ToList();
				}
				// never came up: its log records were not sent over the hub, so keep them all (the rest of its output is in the log already)
				foreach (var entry in records) logs.Add($"device:{id}", entry.Level, "process", entry.Message, entry.Trace);
				var crash = WorkerOutput.NativeCrash(process.ExitCode);
				var message = $"The worker ended with exit code {process.ExitCode}"
					+ (crash is null ? "" : $": {crash}, a crash inside native code (a vendor library the driver calls), not a Python error")
					+ (lines.Length > 0 ? ":\n" + string.Join('\n', lines.TakeLast(15)) : "");
				if (lines.Any(l => l.Contains("No module named 'laborchestra'") || l.Contains("No module named laborchestra")))
					message += "\nThis Python does not have the laborchestra package. Install uv (https://docs.astral.sh/uv/) to get an environment per device, or pip install laborchestra into it.";
				registry.SetStatus(id, "error", message);
				log.LogWarning("The worker of {Device} ended with exit code {Code}", id, process.ExitCode);
				logs.Add($"device:{id}", "WARNING", "supervisor", $"The worker ended with exit code {process.ExitCode}; restarting in {delay.TotalSeconds:0.#} s");
			}
			catch (OperationCanceledException)
			{
				await StopAsync(id, process);
				break;
			}
			catch (Exception e)
			{
				if (e is MissingPackagesException missing) registry.SetMissingPackages(id, missing.Packages);
				registry.SetStatus(id, "error", $"Could not start the worker: {e.Message}");
				log.LogInformation("Could not start the worker of {Device}: {Message}", id, e.Message); // the device's own log has it as an ERROR
				logs.Add($"device:{id}", "ERROR", "supervisor", $"Could not start the worker: {e.Message}; trying again in {delay.TotalSeconds:0.#} s");
			}
			finally
			{
				tokens.RevokeDeviceTokens(id);
				if (process is not null) resources.Forget(id, process);
				output?.Dispose();
			}
			if (DateTime.UtcNow - started > TimeSpan.FromSeconds(30)) delay = TimeSpan.FromMilliseconds(250);
			try { await Task.Delay(delay, stop); } catch (OperationCanceledException) { break; }
			delay = TimeSpan.FromMilliseconds(Math.Min(delay.TotalMilliseconds * 2, MaxDelay.TotalMilliseconds));
			registry.Declare(id, kindHint);
		}
		registry.SetStatus(id, "stopped");
	}

	/// <summary>The options as JSON; {"secret": "name"} is replaced by the secret's value.</summary>
	public string ResolveConfig(DeviceConfig device) => JsonSerializer.Serialize(ResolvedOptions(device), new JsonSerializerOptions { Encoder = StrictJson.Encoder });

	/// <summary>The options with each secret reference replaced by the secret's value: for a Python worker and for a C# device alike.</summary>
	public Dictionary<string, JsonElement> ResolvedOptions(DeviceConfig device)
	{
		var resolved = new Dictionary<string, JsonElement>();
		foreach (var (key, value) in device.Config ?? [])
			resolved[key] = SecretName(value) is { } secret
				? JsonSerializer.SerializeToElement(secrets.Get(secret) ?? throw new InvalidOperationException($"The secret '{secret}' (option '{key}') is not defined: set it on the Settings page, tab Python, Secrets"))
				: value;
		return resolved;
	}

	/// <summary>The name of the secret an option refers to: only an object with exactly one key, <c>secret</c>, whose value is text, is a reference
	/// (an option whose value is an object that happens to have a key "secret" among others is the driver's own).</summary>
	public static string? SecretName(JsonElement value) =>
		value.ValueKind == JsonValueKind.Object && value.EnumerateObject().Count() == 1 && value.TryGetProperty("secret", out var name) && name.ValueKind == JsonValueKind.String ? name.GetString() : null;

	private Process Start(string id, DeviceConfig device, string python, string token, Queue<string> tail, WorkerOutput output)
	{
		var startInfo = new ProcessStartInfo(python)
		{
			WorkingDirectory = workspace.Path,
			RedirectStandardInput = true,
			RedirectStandardOutput = true,
			RedirectStandardError = true,
			UseShellExecute = false,
		};
		foreach (var arg in new[] { "-u", "-m", "laborchestra.worker", device.Package is not null ? $"entry:{device.Entry}" : workspace.PythonFile(device)! })
			startInfo.ArgumentList.Add(arg);
		startInfo.Environment["LABORCHESTRA_URL"] = info.WorkerUrl;
		startInfo.Environment["LABORCHESTRA_TOKEN"] = token;
		startInfo.Environment["LABORCHESTRA_DEVICE_ID"] = id;
		startInfo.Environment["PYTHONFAULTHANDLER"] = "1"; // a crash in native code prints the Python stack of every thread
		startInfo.Environment["LABORCHESTRA_CONFIG"] = ResolveConfig(device);
		startInfo.Environment["LABORCHESTRA_WATCH_STDIN"] = "1";
		if (settings.LoadText(id) is { } saved) startInfo.Environment["LABORCHESTRA_SETTINGS"] = saved;
		startInfo.Environment["LABORCHESTRA_DIE_WITH_PARENT"] = "1"; // Linux: the kernel kills the worker when the server ends
		startInfo.Environment["PYTHONUNBUFFERED"] = "1";
		var process = new Process { StartInfo = startInfo, EnableRaisingEvents = true };
		process.OutputDataReceived += (_, e) => Line(e.Data, tail, output);
		process.ErrorDataReceived += (_, e) => Line(e.Data, tail, output);
		guard.Start(process, id);
		process.BeginOutputReadLine();
		process.BeginErrorReadLine();
		return process;
	}

	/// <summary>A line of the worker's output: kept for the error text if the worker ends, and put into the device's log (<see cref="WorkerOutput"/>).</summary>
	private static void Line(string? line, Queue<string> tail, WorkerOutput output)
	{
		if (string.IsNullOrWhiteSpace(line)) return;
		lock (tail)
		{
			tail.Enqueue(line);
			while (tail.Count > 60) tail.Dequeue();
		}
		output.Add(line);
	}

	private async Task StopAsync(string id, Process? process)
	{
		if (process is null || process.HasExited) return;
		log.LogInformation("Stopping the worker of {Device}", id);
		try
		{
			process.StandardInput.Close(); // end of input = stop
			using var grace = new CancellationTokenSource(StopGrace);
			await process.WaitForExitAsync(grace.Token);
		}
		catch (OperationCanceledException)
		{
			log.LogWarning("The worker of {Device} did not stop in time and is killed", id);
			process.Kill(entireProcessTree: true);
		}
		catch (Exception e)
		{
			log.LogWarning("Stopping the worker of {Device}: {Message}", id, e.Message);
		}
	}
}
