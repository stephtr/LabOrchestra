using System.Diagnostics;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using Microsoft.AspNetCore.SignalR;
using Microsoft.Data.Sqlite;
using LabOrchestra.Server.Auth;
using LabOrchestra.Server.Devices;
using LabOrchestra.Server.Hubs;
using LabOrchestra.Server.Logging;
using LabOrchestra.Server.Recording;
using LabOrchestra.Server.Supervision;

namespace LabOrchestra.Server.Procedures;

/// <summary>One run of a procedure: what was asked, what is happening, how it ended. Kept in memory while it runs and in <c>runs.db</c> after.</summary>
public sealed class Run
{
	public required string Id { get; init; }
	public required string Procedure { get; init; }
	public required string File { get; init; }
	public required string SourceHash { get; init; }
	public required Dictionary<string, object?> Params { get; init; }
	public required string[] Devices { get; init; }
	public required string Caller { get; init; }
	public DateTimeOffset Started { get; init; } = DateTimeOffset.UtcNow;
	public DateTimeOffset? Ended { get; set; }
	/// <summary>preparing, starting, running, paused, aborting, then finished, failed, aborted or crashed (the process died without saying how it ended).</summary>
	public string Status { get; set; } = "preparing";
	public Dictionary<string, object?>? Progress { get; set; }
	public string? Message { get; set; }
	public Dictionary<string, object?>? Error { get; set; }
	public object? Result { get; set; }
	public string? Reason { get; set; }

	internal Process? Process { get; set; }
	internal string? ConnectionId { get; set; }
	internal bool AbortRequested { get; set; }
	internal string? PendingCommand { get; set; }
	internal bool FinalReceived { get; set; }
	/// <summary>How the run said it ended. It becomes the status only when its process is gone and its devices are free: until then the run is
	/// still going for everyone who looks, so that "finished" means the devices can be used again.</summary>
	public string? Outcome { get; set; }
	internal CancellationTokenSource Cancel { get; } = new();
	internal Queue<string> Tail { get; } = new();

	/// <summary>What the procedure reported with <c>lab.report(...)</c>: <c>{n, time, title, text, image}</c> (image: its MIME type; the bytes are in runs.db).</summary>
	public List<Dictionary<string, object?>> Reports { get; } = [];

	private List<object?> ReportsCopy() { lock (Reports) return Reports.Select(r => (object?)new Dictionary<string, object?>(r)).ToList(); }

	public bool IsActive => Ended is null;
	/// <summary>The id of the preset that started it, if one did.</summary>
	public string? Preset { get; init; }

	public Dictionary<string, object?> Snapshot() => new()
	{
		["id"] = Id, ["procedure"] = Procedure, ["file"] = File, ["source_hash"] = SourceHash, ["params"] = Params, ["devices"] = Devices.Cast<object?>().ToList(),
		["preset"] = Preset, ["caller"] = Caller, ["started"] = Started.ToUnixTimeMilliseconds() / 1000.0, ["ended"] = Ended?.ToUnixTimeMilliseconds() / 1000.0,
		["status"] = Status, ["progress"] = Progress, ["message"] = Message, ["error"] = Error, ["result"] = Result, ["reason"] = Reason,
		["reports"] = ReportsCopy(),
	};
}

/// <summary>Procedures: <c>@procedure</c> functions in <c>&lt;workspace&gt;/procedures/*.py</c>, each run in a process of its own (Python, the same API as a script).
/// This finds them (their parameters make the form), starts and watches runs, passes on pause and abort, keeps devices reserved while a
/// procedure that declared them runs, closes a recording that its run leaves open (also when the run dies), and remembers every run.</summary>
public sealed class ProcedureService(
	Workspace workspace, EnvironmentManager environments, DeviceCatalog catalog, TokenService tokens, RecordingService recordings, DeviceRegistry registry,
	LogStore logs, WorkerGuard guard, ServerInfo info, IConfiguration config, LabOrchestra.Server.Events.ServerEvents events, IHubContext<ControlHub> hub, string dataDir, ILogger<ProcedureService> log) : IHostedService, IDisposable
{
	private static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web);
	private const string StartErrorMarker = "LABORCHESTRA-RUN-ERROR "; // procedure_runner.ERROR_MARKER
	private readonly object _gate = new();
	private readonly Dictionary<string, Run> _runs = [];
	private readonly Dictionary<string, (long Stamp, List<Dictionary<string, object?>> Procedures, string? Error, DateTime At)> _described = [];
	private static readonly TimeSpan RetryFailureAfter = TimeSpan.FromSeconds(15);

	/// <summary>Looks at the files that could not be loaded again now (after Python was downloaded, say) and tells the clients.</summary>
	public void ForgetFailures()
	{
		lock (_gate)
			foreach (var file in _described.Where(d => d.Value.Error is not null).Select(d => d.Key).ToList()) _described.Remove(file);
		Announce();
	}
	private readonly TimeSpan _abortGrace = TimeSpan.FromSeconds(double.Parse(config["abort_grace_s"] ?? "30", System.Globalization.CultureInfo.InvariantCulture));
	private FileSystemWatcher? _watcher, _presetWatcher;
	private Timer? _debounce;
	private string DbPath => Path.Combine(dataDir, "runs.db");
	private string Folder => Path.Combine(workspace.Path, "procedures");
	private static string BuiltInFolder => Path.Combine(AppContext.BaseDirectory, "builtin", "procedures");
	private PresetStore? _presets;
	public PresetStore Presets => _presets ??= new PresetStore(workspace.Path);

	// --- lifecycle -----------------------------------------------------------------------------------------------------
	public Task StartAsync(CancellationToken cancel)
	{
		events.Subscribe(StartTriggeredAsync);
		Directory.CreateDirectory(dataDir);
		using (var db = Open())
		{
			Exec(db, "CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, started REAL NOT NULL, record TEXT NOT NULL)");
			// runs that were going when the server ended did not finish: say so
			foreach (var (id, record) in Query(db, "SELECT id, record FROM runs ORDER BY started DESC LIMIT 500"))
			{
				var node = System.Text.Json.Nodes.JsonNode.Parse(record)!.AsObject();
				if (node["ended"] is not null) continue;
				node["status"] = "crashed";
				node["ended"] = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0;
				node["reason"] = "The server ended while the procedure was running";
				Exec(db, "UPDATE runs SET record = $r WHERE id = $i", ("$r", node.ToJsonString()), ("$i", id));
			}
			Exec(db, "DELETE FROM runs WHERE started < $t", ("$t", DateTimeOffset.UtcNow.AddDays(-180).ToUnixTimeSeconds()));
			Exec(db, "CREATE TABLE IF NOT EXISTS report_images (run TEXT NOT NULL, n INTEGER NOT NULL, mime TEXT NOT NULL, data BLOB NOT NULL, PRIMARY KEY (run, n))");
			Exec(db, "DELETE FROM report_images WHERE run NOT IN (SELECT id FROM runs)");
		}
		recordings.RunInfo = by => by.StartsWith("run:") ? RunInfo(by[4..]) : null;
		Directory.CreateDirectory(Folder);
		_watcher = new FileSystemWatcher(Folder, "*.py") { NotifyFilter = NotifyFilters.LastWrite | NotifyFilters.FileName | NotifyFilters.Size, EnableRaisingEvents = true };
		FileSystemEventHandler changed = (_, _) => { lock (_gate) { _debounce?.Dispose(); _debounce = new Timer(_ => _ = hub.Clients.All.SendAsync("procedures"), null, 300, Timeout.Infinite); } };
		_watcher.Changed += changed;
		_watcher.Created += changed;
		_watcher.Deleted += changed;
		// presets.json may be edited by hand or come with a git pull
		_presetWatcher = new FileSystemWatcher(workspace.Path, "presets.json") { NotifyFilter = NotifyFilters.LastWrite | NotifyFilters.FileName | NotifyFilters.Size, EnableRaisingEvents = true };
		_presetWatcher.Changed += changed;
		_presetWatcher.Created += changed;
		_presetWatcher.Deleted += changed;
		_presetWatcher.Renamed += (s2, e2) => changed(s2, e2);
		_watcher.Renamed += (s, e) => changed(s, e);
		return Task.CompletedTask;
	}

	/// <summary>The server ends: runs get the chance to clean up (their process sees its input end), then they are killed.</summary>
	public Task StopAsync(CancellationToken cancel) => AbortAllAsync();

	private volatile bool _closing;

	/// <summary>Aborts every run, as the first step of the server's shutdown: their cleanup needs the devices and the connection to the server,
	/// which are still there. No new run starts after this (an event of the shutdown, such as a recording that ends, starts nothing).</summary>
	public async Task AbortAllAsync()
	{
		_closing = true;
		List<Run> active;
		lock (_gate) active = _runs.Values.Where(r => r.IsActive).ToList();
		foreach (var run in active) { run.AbortRequested = true; try { run.Process?.StandardInput.Close(); } catch (Exception e) when (e is IOException or InvalidOperationException) { } }
		var deadline = DateTime.UtcNow + TimeSpan.FromSeconds(Math.Min(15, _abortGrace.TotalSeconds));
		while (DateTime.UtcNow < deadline && active.Any(r => r.IsActive)) await Task.Delay(100, CancellationToken.None);
		foreach (var run in active.Where(r => r.IsActive)) { try { run.Process?.Kill(entireProcessTree: true); } catch (Exception e) when (e is InvalidOperationException or System.ComponentModel.Win32Exception) { } }
	}

	public void Dispose() { _watcher?.Dispose(); _presetWatcher?.Dispose(); _debounce?.Dispose(); }

	// --- presets ---------------------------------------------------------------------------------------------------------
	/// <summary>The presets with what a UI needs: the procedure's title and the required parameters a preset leaves open (they are asked at the start),
	/// or why it cannot run (its procedure is gone).</summary>
	public async Task<Dictionary<string, object?>> ListPresetsAsync(CancellationToken cancel)
	{
		var procedures = (await ListAsync(cancel)).Where(p => p.ContainsKey("name")).ToDictionary(p => (string)p["name"]!);
		var (presets, problem) = Presets.List();
		return new()
		{
			["problem"] = problem,
			["presets"] = presets.Select(preset =>
			{
				var found = procedures.GetValueOrDefault(preset.Procedure);
				var given = preset.Params.Select(p => p.Key).ToHashSet();
				var missing = (found?["params"] as List<object?>)?.OfType<Dictionary<string, object?>>()
					.Where(p => p.GetValueOrDefault("required") is true && !given.Contains((string)p["name"]!)).Select(p => p["name"]).ToList() ?? [];
				return (object?)new Dictionary<string, object?>
				{
					["id"] = preset.Id, ["title"] = preset.Title, ["procedure"] = preset.Procedure, ["builtin"] = preset.BuiltIn,
					["params"] = Plain.FromJson(JsonDocument.Parse(preset.Params.ToJsonString()).RootElement),
					["procedure_title"] = found?["title"], ["missing"] = missing,
					["error"] = found is null ? $"There is no procedure '{preset.Procedure}'" : null,
				};
			}).ToList(),
		};
	}

	/// <summary>Starts the procedure of a preset with its parameters; <paramref name="more"/> adds to them or replaces them (a file name, say).</summary>
	public Task<Dictionary<string, object?>> RunPresetAsync(string id, Dictionary<string, object?> more, string caller, CancellationToken cancel)
	{
		var preset = Presets.List().Presets.FirstOrDefault(p => p.Id == id) ?? throw new ArgumentException($"There is no preset '{id}'");
		var parameters = (Dictionary<string, object?>)Plain.FromJson(JsonDocument.Parse(preset.Params.ToJsonString()).RootElement)!;
		foreach (var (key, value) in more) parameters[key] = value;
		return StartAsync(preset.Procedure, parameters, caller, cancel, preset.Id);
	}

	/// <summary>Tells the clients to look at procedures and presets again.</summary>
	public void Announce() => _ = hub.Clients.All.SendAsync("procedures");

	// --- finding procedures ----------------------------------------------------------------------------------------------
	/// <summary>The procedures of the workspace: name, title, doc, devices, parameters. A file that cannot be loaded is listed with its error.</summary>
	public async Task<List<Dictionary<string, object?>>> ListAsync(CancellationToken cancel)
	{
		var result = new List<Dictionary<string, object?>>();
		static IEnumerable<string> Files(string folder) => Directory.Exists(folder) ? Directory.EnumerateFiles(folder, "*.py").Where(f => Workspace.IsVisible(f) && !Path.GetFileName(f).StartsWith('_')).Order() : [];
		// the workspace's first: its procedure of a name replaces a shipped one
		var names = new HashSet<string>();
		foreach (var (file, builtIn) in Files(Folder).Select(f => (f, false)).Concat(Files(BuiltInFolder).Select(f => (f, true))))
		{
			var relative = $"{(builtIn ? "builtin/" : "")}procedures/{Path.GetFileName(file)}";
			var stamp = System.IO.File.GetLastWriteTimeUtc(file).Ticks;
			(long Stamp, List<Dictionary<string, object?>> Procedures, string? Error, DateTime At) found;
			lock (_gate) _described.TryGetValue(file, out found);
			// a failure is not remembered for long: it may be the computer's, not the file's (no Python yet, no network for a dependency)
			if (found.Procedures is null || found.Stamp != stamp || (found.Error is not null && DateTime.UtcNow - found.At > RetryFailureAfter))
			{
				try
				{
					var python = await environments.GetPythonAsync("_describe", file, null, cancel);
					var text = await catalog.RunModuleAsync(python, "laborchestra.procedure_runner", [file, "--describe"], "LABORCHESTRA-PROCEDURES ", relative, cancel);
					var list = JsonSerializer.Deserialize<JsonElement>(text).EnumerateArray().Select(p => (Dictionary<string, object?>)Plain.FromJson(p)!).ToList();
					found = (stamp, list, null, DateTime.UtcNow);
				}
				catch (Exception e) when (e is InvalidOperationException or JsonException)
				{
					found = (stamp, [], e.Message, DateTime.UtcNow);
				}
				lock (_gate) _described[file] = found;
			}
			if (found.Error is not null) result.Add(new() { ["file"] = relative, ["error"] = found.Error });
			foreach (var p in found.Procedures)
				if (names.Add((string)p["name"]!)) result.Add(new Dictionary<string, object?>(p) { ["file"] = relative, ["builtin"] = builtIn });
		}
		return result;
	}

	/// <summary>An event of the server starts every procedure that asked for it (<c>@procedure(on="recording.finished")</c>). It runs in its own process after the
	/// code that published the event has gone on, so a recording is never held up or failed by it. A procedure that cannot start (a device it needs is
	/// reserved, say) is logged; the event is not kept for later.</summary>
	private async Task StartTriggeredAsync(string name, Dictionary<string, object?> data)
	{
		foreach (var procedure in await ListAsync(CancellationToken.None))
		{
			if (!procedure.TryGetValue("on", out var on) || on is not List<object?> list || !list.Contains(name)) continue;
			var procedureName = (string)procedure["name"]!;
			if (procedure.GetValueOrDefault("when") is Dictionary<string, object?> when && !Triggers.Matches(when, data))
			{
				log.LogDebug("The procedure {Procedure} is not started by {Event}: its when= does not match", procedureName, name);
				continue;
			}
			var takesEvent = procedure["params"] is List<object?> parameters && parameters.OfType<Dictionary<string, object?>>().Any(p => (string?)p["name"] == "event");
			try { await StartAsync(procedureName, takesEvent ? new() { ["event"] = data } : new(), $"event:{name}", CancellationToken.None); }
			catch (Exception e) when (e is ArgumentException or ReservationException)
			{
				log.LogWarning("The procedure {Procedure} could not be started by {Event}: {Message}", procedureName, name, e.Message);
			}
		}
	}

	// --- runs ------------------------------------------------------------------------------------------------------------
	public Dictionary<string, object?> Get(string id)
	{
		lock (_gate) if (_runs.TryGetValue(id, out var run)) return run.Snapshot();
		using var db = Open();
		var found = Query(db, "SELECT id, record FROM runs WHERE id = $i", ("$i", id)).FirstOrDefault();
		return found.Record is null ? throw new ArgumentException($"There is no run '{id}'") : (Dictionary<string, object?>)Plain.FromJson(JsonSerializer.Deserialize<JsonElement>(found.Record))!;
	}

	public List<Dictionary<string, object?>> List(int limit)
	{
		var runs = new Dictionary<string, Dictionary<string, object?>>();
		lock (_gate) foreach (var r in _runs.Values) runs[r.Id] = r.Snapshot();
		using (var db = Open())
			foreach (var (id, record) in Query(db, "SELECT id, record FROM runs ORDER BY started DESC LIMIT $l", ("$l", limit)))
				if (!runs.ContainsKey(id)) runs[id] = (Dictionary<string, object?>)Plain.FromJson(JsonSerializer.Deserialize<JsonElement>(record))!;
		return runs.Values.OrderByDescending(r => Convert.ToDouble(r["started"])).Take(limit).ToList();
	}

	/// <summary>Starts a procedure. Refused when a device it declares does not exist or is reserved by another run. The parameters are checked by the run itself
	/// (a wrong one ends the run at once, with the message).</summary>
	public async Task<Dictionary<string, object?>> StartAsync(string name, Dictionary<string, object?> parameters, string caller, CancellationToken cancel, string? preset = null)
	{
		if (_closing) throw new InvalidOperationException("The server is stopping: no new procedure runs");
		var procedure = (await ListAsync(cancel)).FirstOrDefault(p => p.TryGetValue("name", out var n) && (string?)n == name)
			?? throw new ArgumentException($"There is no procedure '{name}' (procedures: {string.Join(", ", (await ListAsync(cancel)).Where(p => p.ContainsKey("name")).Select(p => p["name"]))})");
		var relativeFile = (string)procedure["file"]!;
		var file = relativeFile.StartsWith("builtin/", StringComparison.Ordinal) ? Path.GetFullPath(Path.Combine(AppContext.BaseDirectory, relativeFile)) : Path.GetFullPath(Path.Combine(workspace.Path, relativeFile));
		var declared = ((List<object?>)procedure["devices"]!).Cast<string>().ToArray();
		var missing = declared.Where(d => registry.Get(d) is null).ToList();
		if (missing.Count > 0) throw new ArgumentException($"The procedure '{name}' uses the device(s) {string.Join(", ", missing)}, which do not exist (devices: {string.Join(", ", registry.All().Keys.Order())})");
		var run = new Run
		{
			Id = Guid.NewGuid().ToString("N")[..12], Procedure = name, File = (string)procedure["file"]!, SourceHash = Hash(System.IO.File.ReadAllText(file)),
			Params = parameters, Devices = declared, Caller = caller, Preset = preset,
		};
		lock (_gate)
		{
			foreach (var other in _runs.Values.Where(r => r.IsActive))
				if (other.Devices.Intersect(declared).FirstOrDefault() is { } device)
					throw new ReservationException($"The device '{device}' is reserved by the run {other.Id} of '{other.Procedure}', which is still going. Wait for it, or abort it");
			_runs[run.Id] = run;
		}
		Save(run);
		Announce(run);
		log.LogInformation("Run {Run} of {Procedure} started by {Caller}", run.Id, name, caller);
		_ = Task.Run(() => ExecuteAsync(run, file));
		return run.Snapshot();
	}

	private async Task ExecuteAsync(Run run, string file)
	{
		var source = $"run:{run.Id}";
		try
		{
			var python = await environments.GetPythonAsync(run.Id, file, null, run.Cancel.Token);
			if (run.AbortRequested) { Finish(run, "aborted", reason: "aborted before it started"); return; }
			Set(run, r => r.Status = "starting");
			var start = new ProcessStartInfo(python)
			{
				WorkingDirectory = workspace.Path, RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true, UseShellExecute = false,
			};
			foreach (var a in new[] { "-u", "-m", "laborchestra.procedure_runner", $"{file}:{run.Procedure}", "--run-id", run.Id }) start.ArgumentList.Add(a);
			start.Environment["LABORCHESTRA_URL"] = info.WorkerUrl;
			start.Environment["LABORCHESTRA_TOKEN"] = tokens.IssueRunToken(run.Id);
			start.Environment["LABORCHESTRA_RUN_PARAMS"] = JsonSerializer.Serialize(run.Params, Json);
			start.Environment["LABORCHESTRA_WATCH_STDIN"] = "1";
			start.Environment["LABORCHESTRA_DIE_WITH_PARENT"] = "1";
			start.Environment["PYTHONUNBUFFERED"] = "1";
			start.Environment["PYTHONFAULTHANDLER"] = "1"; // a crash in native code prints the Python stack of every thread
			var process = new Process { StartInfo = start, EnableRaisingEvents = true };
			// the runner writes "LEVEL logger: message"; the entry has level and logger fields of its own, so they are not repeated in the text
			using var output = new WorkerOutput(e =>
			{
				var m = e.Record ? System.Text.RegularExpressions.Regex.Match(e.Message, @"^(DEBUG|INFO|WARNING|ERROR|CRITICAL) ([\w.\-]+): (.*)$") : null;
				if (m is { Success: true }) logs.Add(source, m.Groups[1].Value, m.Groups[2].Value, m.Groups[3].Value, e.Trace);
				else logs.Add(source, e.Level, "procedure", e.Message, e.Trace);
			});
			Dictionary<string, object?>? startError = null; // why it could not start, as the runner says it (its ERROR_MARKER line)
			void Line(string? line)
			{
				if (string.IsNullOrWhiteSpace(line)) return;
				if (line.StartsWith(StartErrorMarker, StringComparison.Ordinal))
				{
					try { startError = Plain.FromJson(JsonDocument.Parse(line[StartErrorMarker.Length..]).RootElement) as Dictionary<string, object?>; } catch (JsonException) { }
					return;
				}
				lock (run.Tail) { run.Tail.Enqueue(line); while (run.Tail.Count > 15) run.Tail.Dequeue(); }
				output.Add(line);
			}
			process.OutputDataReceived += (_, e) => Line(e.Data);
			process.ErrorDataReceived += (_, e) => Line(e.Data);
			run.Process = process;
			guard.Start(process, source);
			logs.Add(source, "INFO", "supervisor", $"Started {run.Procedure} (pid {process.Id}), parameters: {JsonSerializer.Serialize(run.Params, Json)}");
			process.BeginOutputReadLine();
			process.BeginErrorReadLine();
			await process.WaitForExitAsync(CancellationToken.None);
			process.WaitForExit(); // the output has been read to the end
			output.Flush();
			string[] tail;
			lock (run.Tail) tail = [.. run.Tail];
			if (!run.FinalReceived)
			{
				if (process.ExitCode == 2) // it could not start: the file does not load, there is no such procedure, or a parameter is wrong
				{
					var error = startError is null
						? new() { ["type"] = "LoadError", ["message"] = "The procedure could not be started: " + string.Join(" | ", tail.TakeLast(3)) }
						: startError;
					Finish(run, "failed", error: error);
				}
				else
				{
					var crash = Supervision.WorkerOutput.NativeCrash(process.ExitCode);
					var message = $"The procedure's process ended with exit code {process.ExitCode} without reporting how it ended"
						+ (crash is null ? "" : $" ({crash}, a crash inside native code)") + (tail.Length > 0 ? ":\n" + string.Join('\n', tail) : "");
					Finish(run, run.AbortRequested ? "aborted" : "crashed", error: !run.AbortRequested ? new() { ["type"] = "ProcessEnded", ["message"] = message } : null, reason: run.AbortRequested ? run.Reason ?? "killed" : null);
				}
			}
			else Finish(run, run.Outcome ?? "failed");
		}
		catch (Exception e) when (e is OperationCanceledException)
		{
			Finish(run, "aborted", reason: "aborted while the environment was prepared");
		}
		catch (Exception e)
		{
			log.LogError(e, "The run {Run} could not be started", run.Id);
			logs.Add(source, "ERROR", "supervisor", $"Could not start: {e.Message}");
			Finish(run, "failed", error: new() { ["type"] = e.GetType().Name, ["message"] = e.Message });
		}
	}

	/// <summary>The run is over (its process has ended): record it, close a recording it left open, free its devices.</summary>
	private void Finish(Run run, string status, Dictionary<string, object?>? error = null, string? reason = null)
	{
		var by = $"run:{run.Id}";
		var stopped = recordings.StopOwnedBy(by, $"the run {(status == "finished" ? "ended without stopping it" : status)}" + (reason is null ? "" : $": {reason}"));
		if (stopped) logs.Add(by, "WARNING", "supervisor", "The procedure left a recording open: it was stopped");
		tokens.RevokeRunToken(run.Id);
		environments.Release(run.Id);
		Set(run, r =>
		{
			r.Status = status;
			r.Ended = DateTimeOffset.UtcNow;
			r.Error ??= error;
			r.Reason ??= reason;
		});
		Save(run);
		// a failure the procedure reported (or could not start with) is in the run's log as an ERROR already, with its traceback: this summary is INFO
		var reported = run.FinalReceived || error?.ContainsKey("traceback") == true;
		logs.Add(by, status is "finished" or "aborted" || reported ? "INFO" : "ERROR", "supervisor", $"Run {status}" + (run.Reason is null ? "" : $": {run.Reason}") + (run.Error is null ? "" : $": {run.Error.GetValueOrDefault("type")}: {run.Error.GetValueOrDefault("message")}"));
		log.LogInformation("Run {Run} of {Procedure}: {Status}", run.Id, run.Procedure, status);
	}

	// --- what a running procedure reports, and what it is told -----------------------------------------------------------
	public void Attach(string runId, string connectionId)
	{
		Run run;
		lock (_gate) run = _runs.TryGetValue(runId, out var r) ? r : throw new ArgumentException($"There is no run '{runId}'");
		run.ConnectionId = connectionId;
		var pending = run.AbortRequested ? "abort" : run.PendingCommand;
		if (pending is not null) _ = Send(run, pending);
	}

	private DateTime _lastProgress = DateTime.MinValue;

	public void Report(string runId, Dictionary<string, object?> report)
	{
		Run run;
		lock (_gate) run = _runs.TryGetValue(runId, out var r) ? r : throw new ArgumentException($"There is no run '{runId}'");
		var throttle = false;
		Dictionary<string, object?>? added = null;
		Set(run, r =>
		{
			if (report.TryGetValue("progress", out var p) && p is Dictionary<string, object?> progress) { r.Progress = progress; throttle = DateTime.UtcNow - _lastProgress < TimeSpan.FromMilliseconds(200) && report.Count == 1; if (!throttle) _lastProgress = DateTime.UtcNow; }
			if (report.TryGetValue("message", out var m)) r.Message = m as string;
			if (report.TryGetValue("report", out var e) && e is Dictionary<string, object?> entry) added = AddReport(r, entry);
			if (report.TryGetValue("state", out var s) && s is string state && !r.FinalReceived && r.Status is "starting" or "running" or "paused") r.Status = r.AbortRequested ? "aborting" : state;
			if (report.TryGetValue("final", out var f) && f is Dictionary<string, object?> final)
			{
				r.FinalReceived = true;
				r.Result = final.GetValueOrDefault("result");
				r.Error = final.GetValueOrDefault("error") as Dictionary<string, object?>;
				r.Reason = final.GetValueOrDefault("reason") as string;
				r.Outcome = (string?)final.GetValueOrDefault("outcome") ?? "failed";
			}
		}, announce: !throttle);
		if (added is not null)
		{
			Save(run); // a report is kept at once: the run may still die
			_ = hub.Clients.All.SendAsync("report", new Dictionary<string, object?> { ["run"] = run.Id, ["procedure"] = run.Procedure, ["caller"] = run.Caller, ["entry"] = added });
		}
	}

	public const int MaxReports = 50;
	public const int MaxReportImage = 5 * 1024 * 1024;
	public const int MaxReportText = 20_000;
	private static readonly HashSet<string> ReportImageTypes = ["image/png", "image/jpeg", "image/svg+xml"];

	/// <summary>One entry of <c>lab.report(...)</c> (under the lock): text and title, and a picture whose bytes go to runs.db. The worker checks the
	/// same limits and raises in the procedure; here an entry beyond them is left out with a warning.</summary>
	private Dictionary<string, object?>? AddReport(Run run, Dictionary<string, object?> entry)
	{
		if (run.Reports.Count >= MaxReports) { log.LogWarning("Run {Run}: more than {Max} reports, the rest is left out", run.Id, MaxReports); return null; }
		var text = entry.GetValueOrDefault("text") as string;
		if (text is { Length: > MaxReportText }) text = text[..MaxReportText] + "… [cut]";
		string? mime = null;
		if (entry.GetValueOrDefault("data") is byte[] data)
		{
			mime = entry.GetValueOrDefault("mime") as string;
			if (data.Length > MaxReportImage || mime is null || !ReportImageTypes.Contains(mime)) { log.LogWarning("Run {Run}: a report picture was left out ({Mime}, {Bytes} bytes)", run.Id, mime, data.Length); return null; }
			try
			{
				using var db = Open();
				Exec(db, "INSERT OR REPLACE INTO report_images (run, n, mime, data) VALUES ($r, $n, $m, $d)", ("$r", run.Id), ("$n", run.Reports.Count), ("$m", mime), ("$d", data));
			}
			catch (SqliteException e) { log.LogError("Run {Run}: a report picture could not be saved: {Message}", run.Id, e.Message); return null; }
		}
		if (text is null && mime is null) return null;
		var added = new Dictionary<string, object?>
		{
			["n"] = run.Reports.Count, ["time"] = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0, ["title"] = entry.GetValueOrDefault("title") as string, ["text"] = text, ["image"] = mime,
		};
		lock (run.Reports) run.Reports.Add(added);
		return added;
	}

	/// <summary>The picture of a report entry.</summary>
	public (string Mime, byte[] Data) ReportImage(string runId, int n)
	{
		using var db = Open();
		using var command = db.CreateCommand();
		command.CommandText = "SELECT mime, data FROM report_images WHERE run = $r AND n = $n";
		command.Parameters.AddWithValue("$r", runId);
		command.Parameters.AddWithValue("$n", n);
		using var reader = command.ExecuteReader();
		return reader.Read() ? (reader.GetString(0), (byte[])reader["data"]) : throw new ArgumentException($"The run '{runId}' has no picture {n}");
	}

	public async Task AbortAsync(string id, bool force)
	{
		Run run;
		lock (_gate) run = _runs.TryGetValue(id, out var r) && r.IsActive ? r : throw new ArgumentException($"There is no active run '{id}'");
		if (force)
		{
			logs.Add($"run:{id}", "WARNING", "supervisor", "Killed on request");
			Set(run, r => { r.AbortRequested = true; r.Reason = "killed"; });
			try { run.Process?.Kill(entireProcessTree: true); } catch (Exception e) when (e is InvalidOperationException or System.ComponentModel.Win32Exception) { }
			run.Cancel.Cancel();
			return;
		}
		if (run.AbortRequested) return;
		Set(run, r => { r.AbortRequested = true; if (r.Status is "running" or "paused") r.Status = "aborting"; });
		run.Cancel.Cancel(); // while the environment is still being prepared
		await Send(run, "abort");
		_ = Task.Run(async () => // a procedure that does not stop in time is killed
		{
			await Task.Delay(_abortGrace);
			if (run.IsActive && run.Process is { HasExited: false } process)
			{
				logs.Add($"run:{id}", "ERROR", "supervisor", $"The procedure did not stop within {_abortGrace.TotalSeconds:0} s of the abort and is killed");
				Set(run, r => r.Reason ??= "did not stop in time, killed");
				try { process.Kill(entireProcessTree: true); } catch (Exception e) when (e is InvalidOperationException or System.ComponentModel.Win32Exception) { }
			}
		});
	}

	public Task PauseAsync(string id, bool pause)
	{
		Run run;
		lock (_gate) run = _runs.TryGetValue(id, out var r) && r.IsActive ? r : throw new ArgumentException($"There is no active run '{id}'");
		if (run.AbortRequested) throw new InvalidOperationException("The run is being aborted");
		run.PendingCommand = pause ? "pause" : "resume";
		return Send(run, run.PendingCommand);
	}

	private async Task Send(Run run, string command)
	{
		if (run.ConnectionId is null) return; // sent when it attaches
		try { await hub.Clients.Client(run.ConnectionId).SendAsync("run_command", command); }
		catch (Exception e) { log.LogDebug("Could not send {Command} to the run {Run}: {Message}", command, run.Id, e.Message); }
	}

	// --- who may do what -------------------------------------------------------------------------------------------------
	/// <summary>A run may call the devices its procedure declared, and no others.</summary>
	public void CheckAccess(string runId, string device)
	{
		Run? run;
		lock (_gate) _runs.TryGetValue(runId, out run);
		if (run is null) throw new HubException(Errors.Json("PermissionError", $"The run '{runId}' is not active"));
		if (!run.Devices.Contains(device))
			throw new HubException(Errors.Json("PermissionError", $"The procedure '{run.Procedure}' did not declare the device '{device}': @procedure(devices=[..., '{device}']) (declared: {(run.Devices.Length == 0 ? "none" : string.Join(", ", run.Devices))})"));
	}

	public string? ProcedureOf(string runId) { lock (_gate) return _runs.TryGetValue(runId, out var r) ? r.Procedure : null; }

	private Dictionary<string, object?>? RunInfo(string runId)
	{
		Run? run;
		lock (_gate) _runs.TryGetValue(runId, out run);
		if (run is null) return null;
		// as devices.json has them, without what is not set (a header is read by people)
		var devices = run.Devices.Where(workspace.Devices.ContainsKey).ToDictionary(d => d, d => (object?)workspace.Devices[d].Entry()
			.Where(kv => kv.Value is not null and not false).ToDictionary(kv => kv.Key, kv => kv.Value));
		return new() { ["id"] = run.Id, ["procedure"] = run.Procedure, ["preset"] = run.Preset, ["file"] = run.File, ["source_hash"] = run.SourceHash, ["params"] = run.Params, ["started_by"] = run.Caller, ["device_configs"] = devices };
	}

	// --- bookkeeping -----------------------------------------------------------------------------------------------------
	private void Set(Run run, Action<Run> change, bool announce = true)
	{
		lock (_gate) change(run);
		if (announce) Announce(run);
	}

	private void Announce(Run run) => _ = hub.Clients.All.SendAsync("run", run.Snapshot());

	private static string Hash(string text) => Convert.ToHexString(SHA1.HashData(Encoding.UTF8.GetBytes(text)))[..12].ToLowerInvariant();

	private SqliteConnection Open()
	{
		var db = new SqliteConnection($"Data Source={DbPath}");
		db.Open();
		return db;
	}

	private void Save(Run run)
	{
		try
		{
			using var db = Open();
			Exec(db, "INSERT INTO runs (id, started, record) VALUES ($i, $s, $r) ON CONFLICT(id) DO UPDATE SET record = $r", ("$i", run.Id), ("$s", run.Started.ToUnixTimeMilliseconds() / 1000.0), ("$r", JsonSerializer.Serialize(run.Snapshot(), Json)));
		}
		catch (SqliteException e) { log.LogError("The run {Run} could not be saved: {Message}", run.Id, e.Message); }
	}

	private static void Exec(SqliteConnection db, string sql, params (string, object)[] parameters)
	{
		using var command = db.CreateCommand();
		command.CommandText = sql;
		foreach (var (name, value) in parameters) command.Parameters.AddWithValue(name, value);
		command.ExecuteNonQuery();
	}

	private static List<(string Id, string Record)> Query(SqliteConnection db, string sql, params (string, object)[] parameters)
	{
		using var command = db.CreateCommand();
		command.CommandText = sql;
		foreach (var (name, value) in parameters) command.Parameters.AddWithValue(name, value);
		using var reader = command.ExecuteReader();
		var rows = new List<(string, string)>();
		while (reader.Read()) rows.Add((reader.GetString(0), reader.GetString(1)));
		return rows;
	}
}

/// <summary>A device that a procedure needs is reserved by another run.</summary>
public sealed class ReservationException(string message) : Exception(message);
