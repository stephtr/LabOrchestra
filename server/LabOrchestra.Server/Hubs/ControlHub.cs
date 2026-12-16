using System.Text.Json;
using LabOrchestra.Server.Auth;
using LabOrchestra.Server.Devices;
using LabOrchestra.Server.Events;
using LabOrchestra.Server.Recording;
using LabOrchestra.Server.Logging;
using LabOrchestra.Server.Supervision;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.SignalR;

namespace LabOrchestra.Server.Hubs;

static class DeviceEntryExtensions
{
	/// <summary>A device's entry as devices.json has it (snake_case keys, the config as plain values): for the dialog and for a run's header.</summary>
	public static Dictionary<string, object?> Entry(this DeviceConfig d) =>
		new Dictionary<string, object?> { ["file"] = d.File, ["driver"] = d.Driver, ["python"] = d.Python, ["config"] = d.Config is null ? null : Plain.FromJson(System.Text.Json.JsonSerializer.SerializeToElement(d.Config)), ["description"] = d.Description, ["remote"] = d.Remote == true, ["package"] = d.Package, ["entry"] = d.Entry }.WithAutoRestart(d);

	/// <summary>Adds auto_restart when the entry sets it (an entry that does not say anything looks as before).</summary>
	public static Dictionary<string, object?> WithAutoRestart(this Dictionary<string, object?> map, DeviceConfig device)
	{
		if (device.AutoRestart is { } auto) map["auto_restart"] = auto;
		if (device.Remote == true) map["remote"] = true;
		return map;
	}
}

public static class Errors
{
	/// <summary>Errors cross the wire as JSON text: type, message and optionally the traceback of the original.</summary>
	public static string Json(string type, string message, string? traceback = null) => JsonSerializer.Serialize(new { type, message, traceback });

	/// <summary>Type and message of an error made by <see cref="Json"/> (and of a worker's, which has the same form).</summary>
	public static (string Type, string Message) Parse(string text)
	{
		try
		{
			using var doc = JsonDocument.Parse(text);
			return (doc.RootElement.GetProperty("type").GetString() ?? "Error", doc.RootElement.TryGetProperty("message", out var m) ? m.GetString() ?? "" : "");
		}
		catch (Exception e) when (e is JsonException or KeyNotFoundException or InvalidOperationException) { return ("Error", text); }
	}
}

/// <summary>Connection of browsers, scripts and devices that talk to other devices.</summary>
[Authorize(Roles = $"{Roles.Client},{Roles.Device},{Roles.Run}")]
public sealed class ControlHub(
	DeviceRegistry registry,
	Network.NetworkAccess network,
	UpdateNotices updates,
	EditorSessions editor,
	VsCodeSetup vsCode,
	LogStore logs,
	SecretStore secrets,
	DeviceCatalog catalog,
	Drivers.DriverCatalog drivers,
	WorkerSupervisor supervisor,
	RecordingService recordings,
	Workspace workspace,
	EventLog eventLog,
	ViewStore views,
	Devices.Scaffolder scaffolder,
	Mcp.AiDocs aiDocs,
	Widgets.WidgetService widgets,
	Devices.FileOpener opener,
	Procedures.ProcedureService procedures,
	TokenStore tokenStore,
	Supervision.EnvironmentManager environments,
	ActionInvoker invoker,
	Mcp.McpSettings mcpSettings,
	RecordingDirectory recordingDirectory,
	Network.InstrumentNetwork instrumentNetwork,
	Network.Dhcp.DhcpService dhcp) : Hub
{
	public override Task OnConnectedAsync()
	{
		// clients say what they are (?client=ui, ?client=script) so that changes can be attributed
		var name = Context.GetHttpContext()?.Request.Query["client"].ToString() ?? "";
		Context.Items["client"] = System.Text.RegularExpressions.Regex.IsMatch(name, "^[a-z0-9_-]{1,32}$") ? name : "client";
		return base.OnConnectedAsync();
	}

	/// <summary>Who is calling: "ui", "script", ... for clients, "device:name" for devices.</summary>
	private string Caller() =>
		Context.User?.FindFirst("device_id")?.Value is { } id ? $"device:{id}"
		: Context.User?.FindFirst("run_id")?.Value is { } run ? $"run:{run}"
		: (string)Context.Items["client"]!;

	/// <summary>An ArgumentException is a ValueError for the caller; any other exception gets <paramref name="type"/>.</summary>
	private static HubException Fail(Exception e, string type) => new(Errors.Json(e is ArgumentException ? "ValueError" : type, e.Message));

	/// <summary>A device or a procedure run may stop or discard only the recording it started itself (null: a person or script, who may stop any).</summary>
	private string? OnlyOwn() => Caller() is var caller && (caller.StartsWith("device:") || caller.StartsWith("run:")) ? caller : null;

	/// <summary>Where the server looks for its devices: shown by the client when there are none.</summary>
	[HubMethodName("get_info")]
	public Dictionary<string, object?> GetInfo() => Info(workspace);

	/// <summary>What get_info answers, and what the event <c>info</c> carries when it changes (devices.json became broken or was fixed).</summary>
	public static Dictionary<string, object?> Info(Workspace workspace) => new()
	{
		["workspace"] = workspace.Path,
		["devices_file"] = workspace.HasDevicesFile,
		["version"] = Install.VersionText,
		["workspace_problems"] = WorkspaceProblems.Of(workspace),
	};

	/// <summary>All views of the dashboard by id (shared by every client), each as JSON text.</summary>
	[HubMethodName("list_views")]
	public Dictionary<string, string> ListViews() => views.Texts();

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("save_view")]
	public void SaveView(string id, string json)
	{
		try { views.Save(id, System.Text.Json.Nodes.JsonNode.Parse(json) ?? throw new ArgumentException("empty view")); }
		catch (Exception e) when (e is ArgumentException or InvalidOperationException or System.Text.Json.JsonException or IOException) { throw Fail(e, e is IOException ? "OSError" : "ValueError"); }
	}

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("delete_view")]
	public void DeleteView(string id)
	{
		try { views.Delete(id); }
		catch (Exception e) when (e is ArgumentException or IOException or UnauthorizedAccessException) { throw Fail(e, "OSError"); }
	}

	[HubMethodName("get_recording_directory")]
	public Dictionary<string, object?> GetRecordingDirectory() => recordingDirectory.Describe();

	/// <summary>What a pattern would mean now: the folder, free space, placeholders without a value, or why it cannot be used.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("preview_recording_directory")]
	public Dictionary<string, object?> PreviewRecordingDirectory(string pattern) => recordingDirectory.Describe(pattern);

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("set_recording_directory")]
	public Dictionary<string, object?> SetRecordingDirectory(string pattern)
	{
		try { recordingDirectory.Set(pattern); }
		catch (Exception e) when (e is ArgumentException or InvalidOperationException or IOException or UnauthorizedAccessException) { throw Fail(e, "RecordingError"); }
		return recordingDirectory.Describe();
	}

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("set_recording_numbering")]
	public Dictionary<string, object?> SetRecordingNumbering(bool numbering)
	{
		try { recordingDirectory.SetNumbering(numbering); }
		catch (Exception e) when (e is InvalidOperationException or IOException or UnauthorizedAccessException) { throw Fail(e, "RecordingError"); }
		recordings.SettingsChanged();
		return recordingDirectory.Describe();
	}

	/// <summary>The size limit of the event log and how much it holds now.</summary>
	[HubMethodName("get_event_log_settings")]
	public Dictionary<string, object?> GetEventLogSettings() => Described();

	private Dictionary<string, object?> Described()
	{
		var info = eventLog.Describe();
		var (bytes, files) = logs.DiskUsage();
		info["logs_bytes"] = bytes;
		info["logs_files"] = files;
		info["logs_days"] = (int)LogStore.KeepFiles.TotalDays;
		return info;
	}

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("set_event_log_limit")]
	public Dictionary<string, object?> SetEventLogLimit(double megabytes)
	{
		try { eventLog.SetLimit(megabytes); }
		catch (Exception e) when (e is ArgumentException or InvalidOperationException or IOException or UnauthorizedAccessException) { throw Fail(e, "OSError"); }
		return Described();
	}

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("set_history_days")]
	public Dictionary<string, object?> SetHistoryDays(double days)
	{
		try { eventLog.SetHistoryDays(days); }
		catch (Exception e) when (e is ArgumentException or InvalidOperationException or IOException or UnauthorizedAccessException) { throw Fail(e, "OSError"); }
		return Described();
	}

	[HubMethodName("get_recording")]
	public Dictionary<string, object?> GetRecording() => recordings.Status();

	[HubMethodName("list_recordings")]
	public List<Dictionary<string, object?>> ListRecordings(int limit) => recordings.List(Math.Clamp(limit, 1, 1000));

	[HubMethodName("start_recording")]
	public Dictionary<string, object?> StartRecording(string name, object? tags)
	{
		try { return recordings.Start(name, Plain.From(tags) as Dictionary<string, object?>, Caller()); }
		catch (Exception e) when (e is InvalidOperationException or ArgumentException or IOException) { throw Fail(e, "RecordingError"); }
	}

	/// <summary>Tags that recordings had (keys by use, and the values of text tags), for the suggestions of the record bar.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("get_tag_suggestions")]
	public List<Dictionary<string, object?>> GetTagSuggestions() => recordings.TagUsage.Suggestions();

	/// <summary>Ends the recording and keeps it. A device or procedure may stop only a recording it started.</summary>
	[HubMethodName("stop_recording")]
	public Dictionary<string, object?> StopRecording()
	{
		try { return recordings.Stop(OnlyOwn()); }
		catch (InvalidOperationException e) { throw Fail(e, "RecordingError"); }
	}

	/// <summary>Ends the recording and deletes its files. A device or procedure may discard only a recording it started.</summary>
	[HubMethodName("discard_recording")]
	public Dictionary<string, object?> DiscardRecording()
	{
		try { return recordings.Discard(OnlyOwn()); }
		catch (InvalidOperationException e) { throw Fail(e, "RecordingError"); }
	}

	[HubMethodName("take_snapshot")]
	public Dictionary<string, object?> TakeSnapshot(string name, object? tags)
	{
		try { return recordings.Snapshot(name, Plain.From(tags) as Dictionary<string, object?>, Caller()); }
		catch (Exception e) when (e is InvalidOperationException or ArgumentException or IOException) { throw Fail(e, "RecordingError"); }
	}

	[HubMethodName("list_devices")]
	public Dictionary<string, Dictionary<string, object?>> ListDevices() => registry.All();

	/// <summary>Stops the worker of a device and starts it again (also resets the waiting time after failures). A procedure run may restart only
	/// the devices it declared; a device may not restart others.</summary>
	[Authorize(Roles = $"{Roles.Client},{Roles.Run}")]
	[HubMethodName("restart_device")]
	public async Task RestartDevice(string device)
	{
		if (Context.User?.FindFirst("run_id")?.Value is { } run) procedures.CheckAccess(run, device);
		// it would cut the device out of the recording (and every restart is a status change in it)
		if (recordings.Status().ContainsKey("name") && registry.Get(device) is not null)
			throw new HubException(Errors.Json("ValueError", $"A recording is going on: restarting '{device}' would cut it. Stop the recording first."));
		try
		{
			if (!await supervisor.RestartAsync(device))
				throw new HubException(Errors.Json("LookupError", $"Device '{device}' does not exist"));
		}
		catch (InvalidOperationException e) { throw new HubException(Errors.Json("ValueError", e.Message)); }
	}

	/// <summary>Stops a device until it is started again (the state is not saved: a server start starts all devices).</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("stop_device")]
	public async Task StopDevice(string device)
	{
		// it would cut the device out of the recording
		if (recordings.Status().ContainsKey("name") && registry.Get(device) is not null)
			throw new HubException(Errors.Json("ValueError", $"A recording is going on: stopping '{device}' would cut it. Stop the recording first."));
		try
		{
			if (!await supervisor.StopAsync(device))
				throw new HubException(Errors.Json("LookupError", $"Device '{device}' does not exist"));
		}
		catch (InvalidOperationException e) { throw new HubException(Errors.Json("ValueError", e.Message)); }
	}

	/// <summary>Starts a device that was stopped.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("start_device")]
	public async Task StartDevice(string device)
	{
		try
		{
			if (!await supervisor.StartAsync(device))
				throw new HubException(Errors.Json("LookupError", $"Device '{device}' does not exist"));
		}
		catch (InvalidOperationException e) { throw new HubException(Errors.Json("ValueError", e.Message)); }
	}

	// --- a device that runs in an editor (laborchestra dev; see EditorSessions) -----------------------------------------
	private void RequireLocal()
	{
		if (!IsLocalCaller()) throw new HubException(Errors.Json("PermissionError", "A device runs in an editor on this server's own computer only"));
	}

	private static HubException EditorError(Exception e) => new(Errors.Json(e is ArgumentException ? "ValueError" : "RuntimeError", e.Message));

	/// <summary>Which device a file is, and the Python that runs it (the environment is made if needed). Changes nothing.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("prepare_editor_session")]
	public async Task<Dictionary<string, object?>> PrepareEditorSession(string? file, string? id)
	{
		RequireLocal();
		try { return await editor.PrepareAsync(file, id, Context.ConnectionAborted); }
		catch (Exception e) when (e is ArgumentException or InvalidOperationException) { throw EditorError(e); }
	}

	/// <summary>The device is run by the editor's process <paramref name="pid"/> from now on; the server's own worker stops.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("begin_editor_session")]
	public async Task<Dictionary<string, object?>> BeginEditorSession(string id, int pid)
	{
		RequireLocal();
		try { return await editor.BeginAsync(id, pid); }
		catch (Exception e) when (e is ArgumentException or InvalidOperationException) { throw EditorError(e); }
	}

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("end_editor_session")]
	public async Task EndEditorSession(string id)
	{
		RequireLocal();
		await editor.EndAsync(id, "ended on request", waitForEditor: true);
	}

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("is_editor_session_active")]
	public bool IsEditorSessionActive(string id) => editor.IsActive(id);

	/// <summary>Writes the debug configurations of the Python devices into the workspace's .vscode/launch.json.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("setup_vscode")]
	public async Task<Dictionary<string, object?>> SetupVsCode()
	{
		RequireLocal();
		try { return await vsCode.WriteAsync(Context.ConnectionAborted); }
		catch (Exception e) when (e is ArgumentException or InvalidOperationException or IOException or UnauthorizedAccessException) { throw EditorError(e); }
	}

	private static HubException DeviceFileError(Exception e) => new(Errors.Json(e is ArgumentException ? "ValueError" : "DeviceFileError", e.Message));

	/// <summary>Python files of the workspace that can be devices, with the ids that use them.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("list_device_files")]
	public List<Dictionary<string, object?>> ListDeviceFiles() => catalog.ListFiles();

	/// <summary>Python drivers that ship with LabOrchestra: name, doc.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("list_shipped_drivers")]
	public List<Dictionary<string, object?>> ListShippedDrivers() => catalog.ListShipped();

	/// <summary>The device gets its own copy of the shipped driver it uses (to change it) and uses that; returns the new file.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("customize_shipped_driver")]
	public async Task<string> CustomizeShippedDriver(string device)
	{
		try { return await catalog.CustomizeAsync(device); }
		catch (Exception e) when (e is ArgumentException or IOException) { throw DeviceFileError(e); }
	}

	/// <summary>What a device file offers: class, doc, options (name, type, default, required) and actions. Loads it in its environment.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("describe_device_file")]
	public async Task<object?> DescribeDeviceFile(string file)
	{
		try { return await catalog.DescribeAsync(file, Context.ConnectionAborted); }
		catch (Exception e) when (e is ArgumentException or InvalidOperationException or IOException) { throw DeviceFileError(e); }
	}

	/// <param name="device">{file, python?, config?, description?}</param>
	/// <summary>C# drivers that can be used with {"driver": "name"}: driver, class, doc.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("list_drivers")]
	public List<Dictionary<string, object?>> ListDrivers() => drivers.List();

	/// <summary>The plugin files: what they offer, whether they can be replaced while the server runs, which failed and why.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("list_plugins")]
	public Dictionary<string, object?> ListPlugins() => new() { ["plugins"] = drivers.Plugins(), ["still_loaded"] = drivers.StillLoaded };

	/// <summary>What a driver offers: a C# driver, or a Python driver that ships with LabOrchestra ("driver" names both; the latter is loaded in its
	/// environment, as <c>describe_device_file</c> does).</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("describe_driver")]
	public async Task<object?> DescribeDriver(string driver)
	{
		if (drivers.Find(driver) is { } type) return Drivers.DriverSchema.Build("describe", type);
		if (Workspace.ShippedPythonFile(driver) is null) throw new HubException(Errors.Json("LookupError", drivers.Missing(driver)));
		try { return await catalog.DescribeAsync(Workspace.ShippedPrefix + driver, Context.ConnectionAborted); }
		catch (Exception e) when (e is ArgumentException or InvalidOperationException or IOException) { throw DeviceFileError(e); }
	}

	/// <summary>The list an option is picked from, such as the connected units (value and label of each). <paramref name="request"/>: <c>option</c>,
	/// and either <c>driver</c> (a C# driver) or <c>file</c> / <c>package</c> (+ <c>entry</c>, <c>python</c>) for a Python device, whose own lookup
	/// runs in its environment; <c>options</c>: the options as typed so far, by name, for a list that depends on them
	/// (<c>choices_depend_on</c> of the option).</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("list_choices")]
	public async Task<List<Dictionary<string, string>>> ListChoices(object request)
	{
		var r = Plain.From(request) as Dictionary<string, object?> ?? throw new HubException(Errors.Json("ValueError", "list_choices takes a map"));
		string? Text(string key) => r.TryGetValue(key, out var v) ? v?.ToString() : null;
		var option = Text("option") ?? throw new HubException(Errors.Json("ValueError", "option is missing"));
		var options = r.TryGetValue("options", out var o) && o is Dictionary<string, object?> map
			? map.ToDictionary(kv => kv.Key, kv => kv.Value?.ToString() ?? "") : null;
		try
		{
			if (Text("driver") is { } shipped && drivers.Find(shipped) is null && Workspace.ShippedPythonFile(shipped) is not null)
				return await catalog.ListChoicesAsync(Workspace.ShippedPrefix + shipped, null, null, Text("python"), option, Context.ConnectionAborted);
			if (Text("driver") is { } driver)
			{
				var type = drivers.Find(driver) ?? throw new HubException(Errors.Json("LookupError", drivers.Missing(driver)));
				return await Task.Run(() => Drivers.DriverSchema.Choices(type, option, options));
			}
			return await catalog.ListChoicesAsync(Text("file"), Text("package"), Text("entry"), Text("python"), option, Context.ConnectionAborted);
		}
		catch (Exception e) when (e is ArgumentException or InvalidOperationException) { throw new HubException(Errors.Json("ValueError", e.Message)); }
	}

	/// <summary>The serial ports of the server's computer (value and label), for options that are picked from them.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("list_serial_ports")]
	public Task<List<Dictionary<string, string>>> ListSerialPorts() =>
		Task.Run(() => Devices.SerialPorts.Find().Select(c => new Dictionary<string, string> { ["value"] = c.Value, ["label"] = c.Label }).ToList());

	/// <summary>Looks inside a package (builds its environment the first time, which can take a while): the devices and widgets it offers, and the
	/// options and actions of the chosen device.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("describe_package")]
	public async Task<Dictionary<string, object?>> DescribePackage(string package, string? entry, string? python)
	{
		try { return await catalog.DescribePackageAsync(package, entry, python, Context.ConnectionAborted); }
		catch (Exception e) when (e is ArgumentException or InvalidOperationException) { throw new HubException(Errors.Json("ValueError", e.Message)); }
	}

	/// <summary>Opens a file of the workspace in the editor, or shows it in the file manager ("editor" / "folder"). Works only for a client on
	/// the computer that runs the server; the error then names the path.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("open_file")]
	public string OpenFile(string path, string how)
	{
		var remote = Context.GetHttpContext()?.Connection.RemoteIpAddress is { } ip && !System.Net.IPAddress.IsLoopback(ip);
		try { return opener.Open(path, how, isLocal: !remote); }
		catch (UnauthorizedAccessException e) { throw new HubException(Errors.Json("PermissionError", e.Message)); }
		catch (Exception e) when (e is ArgumentException or InvalidOperationException) { throw new HubException(Errors.Json("ValueError", e.Message)); }
	}

	// --- procedures ------------------------------------------------------------------------------------------------------
	/// <summary>The procedures of the workspace (procedures/*.py): name, title, doc, devices and parameters; a file that cannot be loaded comes with its error.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("list_presets")]
	public Task<Dictionary<string, object?>> ListPresets() => procedures.ListPresetsAsync(Context.ConnectionAborted);

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("save_preset")]
	public void SavePreset(string id, string title, string procedure, object? parameters)
	{
		try
		{
			var json = System.Text.Json.JsonSerializer.SerializeToNode(Plain.From(parameters) as Dictionary<string, object?> ?? new()) as System.Text.Json.Nodes.JsonObject ?? new();
			procedures.Presets.Save(id, title, procedure, json);
		}
		catch (Exception e) when (e is ArgumentException or InvalidOperationException or IOException or UnauthorizedAccessException) { throw new HubException(Errors.Json("ValueError", e.Message)); }
		procedures.Announce();
	}

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("delete_preset")]
	public void DeletePreset(string id)
	{
		try { procedures.Presets.Delete(id); }
		catch (Exception e) when (e is ArgumentException or InvalidOperationException or IOException or UnauthorizedAccessException) { throw new HubException(Errors.Json("ValueError", e.Message)); }
		procedures.Announce();
	}

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("start_preset")]
	public async Task<Dictionary<string, object?>> StartPreset(string id, object? parameters)
	{
		try { return await procedures.RunPresetAsync(id, Plain.From(parameters) as Dictionary<string, object?> ?? new(), Caller(), Context.ConnectionAborted); }
		catch (LabOrchestra.Server.Procedures.ReservationException e) { throw new HubException(Errors.Json("ReservationError", e.Message)); }
		catch (ArgumentException e) { throw new HubException(Errors.Json("ValueError", e.Message)); }
	}

	[HubMethodName("list_procedures")]
	public Task<List<Dictionary<string, object?>>> ListProcedures() => procedures.ListAsync(Context.ConnectionAborted);

	/// <summary>Starts a procedure; returns the run (see get_run). Refused when a device it declares is reserved by another run.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("start_procedure")]
	public async Task<Dictionary<string, object?>> StartProcedure(string name, object? parameters)
	{
		try { return await procedures.StartAsync(name, Plain.From(parameters) as Dictionary<string, object?> ?? [], Caller(), Context.ConnectionAborted); }
		catch (Procedures.ReservationException e) { throw new HubException(Errors.Json("ReservationError", e.Message)); }
		catch (ArgumentException e) { throw new HubException(Errors.Json("ValueError", e.Message)); }
	}

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("list_runs")]
	public List<Dictionary<string, object?>> ListRuns(int limit) => procedures.List(Math.Clamp(limit, 1, 1000));

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("get_run")]
	public Dictionary<string, object?> GetRun(string id)
	{
		try { return procedures.Get(id); }
		catch (ArgumentException e) { throw new HubException(Errors.Json("LookupError", e.Message)); }
	}

	/// <summary>The picture of a report entry of a run (<c>lab.report(fig)</c>): <c>{mime, data}</c>.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("get_report_image")]
	public Dictionary<string, object?> GetReportImage(string runId, int n)
	{
		try { var (mime, data) = procedures.ReportImage(runId, n); return new() { ["mime"] = mime, ["data"] = data }; }
		catch (ArgumentException e) { throw new HubException(Errors.Json("LookupError", e.Message)); }
	}

	/// <summary>Asks the procedure to stop (its finally blocks run); with <paramref name="force"/> its process is killed at once.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("abort_run")]
	public async Task AbortRun(string id, bool force)
	{
		try { await procedures.AbortAsync(id, force); }
		catch (ArgumentException e) { throw new HubException(Errors.Json("LookupError", e.Message)); }
	}

	/// <summary>Pauses a run at its next sleep, step, device call or recording start.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("pause_run")]
	public Task PauseRun(string id) => Pause(id, true);

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("resume_run")]
	public Task ResumeRun(string id) => Pause(id, false);

	private async Task Pause(string id, bool pause)
	{
		try { await procedures.PauseAsync(id, pause); }
		catch (Exception e) when (e is ArgumentException or InvalidOperationException) { throw new HubException(Errors.Json("ValueError", e.Message)); }
	}

	/// <summary>The procedure's process says it is there (so that commands can reach it). Only a run may, and only for itself.</summary>
	[Authorize(Roles = Roles.Run)]
	[HubMethodName("attach_run")]
	public void AttachRun(string runId)
	{
		if (Context.User?.FindFirst("run_id")?.Value != runId) throw new HubException(Errors.Json("PermissionError", "A run may only attach itself"));
		procedures.Attach(runId, Context.ConnectionId);
	}

	[Authorize(Roles = Roles.Run)]
	[HubMethodName("report_run")]
	public void ReportRun(string runId, object? report)
	{
		if (Context.User?.FindFirst("run_id")?.Value != runId) throw new HubException(Errors.Json("PermissionError", "A run may only report for itself"));
		procedures.Report(runId, Plain.From(report) as Dictionary<string, object?> ?? []);
	}

	/// <summary>The runtime widgets (widgets/ in the workspace): name, version (changes with the code), build error; and the version of the stylesheet.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("list_widgets")]
	public Task<Dictionary<string, object?>> ListWidgets() => widgets.ListWhenBuiltAsync();

	/// <summary>The compiled module of a widget (ES module text) or why it did not build.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("get_widget")]
	public Dictionary<string, object?> GetWidget(string name)
	{
		try { return widgets.Get(name); }
		catch (ArgumentException e) { throw new HubException(Errors.Json("LookupError", e.Message)); }
	}

	/// <summary>The stylesheet of the host and all widgets.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("get_widget_css")]
	public string GetWidgetCss() => widgets.Css();

	/// <summary>The templates for "New device": id, title, description, the profile it implements.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("list_device_templates")]
	public List<Dictionary<string, object?>> ListDeviceTemplates() => scaffolder.List();

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("list_service_templates")]
	public List<Dictionary<string, object?>> ListServiceTemplates() => scaffolder.List("service");

	/// <summary>Makes services/&lt;id&gt;.py (a background task) from a template, registers it and starts it. Never overwrites.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("scaffold_service")]
	public async Task<Dictionary<string, object?>> ScaffoldService(string template, string id, string? python)
	{
		try { return await scaffolder.CreateAsync(template, id, "none", python, "service"); }
		catch (ArgumentException e) { throw new HubException(Errors.Json("ValueError", e.Message)); }
	}

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("list_widget_templates")]
	public List<Dictionary<string, object?>> ListWidgetTemplates() => scaffolder.List("widget");

	/// <summary>Makes widgets/&lt;name&gt;.tsx from a template; the server builds it at once and it appears in the picker. Never overwrites.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("scaffold_widget")]
	public async Task<Dictionary<string, object?>> ScaffoldWidget(string template, string name)
	{
		try { return await scaffolder.CreateWidgetAsync(template, name); }
		catch (ArgumentException e) { throw new HubException(Errors.Json("ValueError", e.Message)); }
	}

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("list_procedure_templates")]
	public List<Dictionary<string, object?>> ListProcedureTemplates() => scaffolder.List("procedure");

	/// <summary>Makes procedures/&lt;name&gt;.py from a template; a parameter scan is filled in for one action of a device. Never overwrites.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("scaffold_procedure")]
	public Dictionary<string, object?> ScaffoldProcedure(string template, string name, string? device = null, string? action = null)
	{
		try { return scaffolder.CreateProcedure(template, name, device, action); }
		catch (Exception e) when (e is ArgumentException or IOException) { throw new HubException(Errors.Json("ValueError", e.Message)); }
	}

	/// <summary>Writes the guides for AI assistants into the workspace: skills (replaced when generated by us) and, if missing, AGENTS.md and CLAUDE.md.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("scaffold_ai_guides")]
	public Dictionary<string, object?> ScaffoldAiGuides()
	{
		RequireLocal();
		try { return aiDocs.Scaffold(); }
		catch (Exception e) when (e is InvalidOperationException or IOException or UnauthorizedAccessException) { throw new HubException(Errors.Json("ValueError", e.Message)); }
	}

	/// <summary>Loads the demo setup (simulated instruments, a dashboard, a procedure) into a workspace without devices.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("load_demo")]
	public async Task<Dictionary<string, object?>> LoadDemo()
	{
		try { return await scaffolder.LoadDemoAsync(); }
		catch (Exception e) when (e is ArgumentException or InvalidOperationException or IOException) { throw new HubException(Errors.Json("ValueError", e.Message)); }
	}

	/// <summary>A project for a C# plugin in the workspace (plugin_src/&lt;Name&gt;). Never overwrites.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("scaffold_plugin")]
	public Dictionary<string, object?> ScaffoldPlugin(string name)
	{
		RequireLocal();
		try { return scaffolder.CreatePlugin(name); }
		catch (Exception e) when (e is ArgumentException or InvalidOperationException or IOException or UnauthorizedAccessException) { throw new HubException(Errors.Json("ValueError", e.Message)); }
	}

	/// <summary>Makes devices/&lt;id&gt;.py from a template, registers it and starts it (simulated). Never overwrites.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("scaffold_device")]
	public async Task<Dictionary<string, object?>> ScaffoldDevice(string template, string id, string connection, string? python)
	{
		try { return await scaffolder.CreateAsync(template, id, connection, python); }
		catch (ArgumentException e) { throw new HubException(Errors.Json("ValueError", e.Message)); }
	}

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("add_device")]
	public async Task AddDevice(string id, object device)
	{
		try { await catalog.AddAsync(id, DeviceCatalog.Parse(device)); }
		catch (Exception e) when (e is ArgumentException or InvalidOperationException or IOException) { throw DeviceFileError(e); }
	}

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("update_device")]
	public async Task UpdateDevice(string id, object device)
	{
		try { await catalog.UpdateAsync(id, DeviceCatalog.Parse(device)); }
		catch (Exception e) when (e is ArgumentException or InvalidOperationException or IOException) { throw DeviceFileError(e); }
	}

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("remove_device")]
	public async Task RemoveDevice(string id)
	{
		try { await catalog.RemoveAsync(id); }
		catch (Exception e) when (e is ArgumentException or InvalidOperationException or IOException) { throw DeviceFileError(e); }
	}

	/// <summary>All entries of devices.json: id -> {file, driver, python, config, description}.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("list_device_entries")]
	public Dictionary<string, Dictionary<string, object?>> ListDeviceEntries() =>
		workspace.Devices.ToDictionary(kv => kv.Key, kv => new Dictionary<string, object?>
		{
			["file"] = kv.Value.File, ["driver"] = kv.Value.Driver, ["python"] = kv.Value.Python, ["description"] = kv.Value.Description, ["remote"] = kv.Value.Remote == true, ["package"] = kv.Value.Package, ["entry"] = kv.Value.Entry,
			["config"] = kv.Value.Config is null ? null : Plain.FromJson(System.Text.Json.JsonSerializer.SerializeToElement(kv.Value.Config)),
		}.WithAutoRestart(kv.Value));

	/// <summary>The files of the workspace that use these channels of a device by name (before a label is changed: the name in scripts changes with it).</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("find_channel_name_uses")]
	public Dictionary<string, List<string>> FindChannelNameUses(string device, string[] names) => ChannelUses.Find(workspace.Path, device, names);

	[Authorize(Roles = Roles.Client)]
	/// <summary>The entry of one device in devices.json (see <c>list_device_entries</c>).</summary>
	[HubMethodName("get_device_entry")]
	public Dictionary<string, object?> GetDeviceEntry(string id) =>
		workspace.Devices.TryGetValue(id, out var d)
			? d.Entry()
			: throw new HubException(Errors.Json("LookupError", $"Device '{id}' is not in devices.json"));

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("list_secrets")]
	public List<string> ListSecrets() => secrets.Names();

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("set_secret")]
	public async Task SetSecret(string name, string value)
	{
		secrets.Set(name, value);
		await supervisor.SecretChangedAsync(name);
	}

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("delete_secret")]
	public async Task DeleteSecret(string name)
	{
		secrets.Delete(name);
		await supervisor.SecretChangedAsync(name);
	}

	[HubMethodName("get_device")]
	public Dictionary<string, object?> GetDevice(string device) =>
		registry.Snapshot(device) ?? throw new HubException(Errors.Json("LookupError", $"Device '{device}' does not exist"));

	/// <param name="source">"server", "device:pressure" or null for all; since = 0 returns the latest entries.</param>
	/// <summary>The Python environments on disk (one per set of dependencies, shared by devices that need the same).</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("list_environments")]
	public List<Dictionary<string, object?>> ListEnvironments() => environments.List();

	/// <summary>Removes environments that no device uses and that were not used for the given number of days; returns what was removed.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("clean_up_environments")]
	public Task<List<Dictionary<string, object?>>> CleanUpEnvironments(int olderThanDays) => environments.CleanUpAsync(Math.Max(0, olderThanDays));

	/// <summary>The Pythons that can be named in a device's "python" option.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("list_pythons")]
	public Task<List<Dictionary<string, object?>>> ListPythons() => environments.ListPythonsAsync();

	/// <summary>Downloads a Python for the environments (the user asked for it), then starts the devices again that failed.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("install_python")]
	public async Task InstallPython()
	{
		try { await environments.InstallPythonAsync(Context.ConnectionAborted); }
		catch (InvalidOperationException e) { throw new HubException(Errors.Json("InstallError", e.Message)); }
		procedures.ForgetFailures();
		foreach (var failed in registry.All().Where(d => (string?)d.Value["status"] == "error").Select(d => d.Key).ToList())
			await supervisor.RestartAsync(failed);
	}

	/// <summary>Creates a token for a worker on another machine. It may register the one device (which must be configured with "remote": true),
	/// and call actions of other devices like any device; it may not manage devices, views or recordings of others. The token is returned here once;
	/// only its hash is kept.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("create_worker_token")]
	public Dictionary<string, object?> CreateWorkerToken(string device, string? label)
	{
		if (!workspace.Devices.TryGetValue(device, out var config) || config.Remote != true)
			throw new HubException(Errors.Json("ValueError", $"'{device}' is not a remote device: add it to devices.json with \"remote\": true first"));
		var (token, record) = tokenStore.Create("worker", device, string.IsNullOrWhiteSpace(label) ? $"worker of {device}" : label.Trim());
		return new() { ["token"] = token, ["id"] = record.Id, ["device"] = device, ["label"] = record.Label };
	}

	/// <summary>The tokens that exist (never the tokens themselves).</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("list_tokens")]
	public List<Dictionary<string, object?>> ListTokens() =>
		tokenStore.List().Select(t => new Dictionary<string, object?> { ["id"] = t.Id, ["kind"] = t.Kind, ["device"] = t.Device, ["label"] = t.Label, ["created"] = t.Created.ToUnixTimeSeconds() }).ToList();

	/// <summary>Revokes a token: it cannot connect again (a connection that is open stays until it drops or the device is restarted).</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("revoke_token")]
	public void RevokeToken(string id)
	{
		if (!tokenStore.Revoke(id)) throw new HubException(Errors.Json("LookupError", $"There is no token '{id}'"));
	}

	/// <summary>A newer version of LabOrchestra, if the tray app on the server's computer found one.</summary>
	[HubMethodName("get_update")]
	public Dictionary<string, object?>? GetUpdate() => updates.Describe();

	/// <summary>How other computers reach this server, and whether the certificate needs attention.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("get_network")]
	public Dictionary<string, object?> GetNetwork() => network.Describe();

	// --- instrument network (a DHCP server for the network card of the instruments) ----------------------------------------

	/// <summary>The settings, the allowed devices with the address each has, and the devices that asked and are not allowed (neither allowed nor ignored).</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("get_instrument_network")]
	public Dictionary<string, object?> GetInstrumentNetwork()
	{
		var description = instrumentNetwork.Describe();
		// which devices of devices.json use each address (in any text of their options)
		if (description["devices"] is List<Dictionary<string, object?>> allowed)
			foreach (var row in allowed) row["used_by"] = row["ip"] is string ip ? Network.AddressUses.Find(ip, workspace.Devices) : new List<string>();
		description["socket_problem"] = dhcp.SocketProblem;
		description["local"] = IsLocalCaller(); // the switch is for a browser on this computer
		description["autostart"] = Network.AutostartCheck.IsEnabled(); // devices only get an address while the server runs
		description["experimental"] = !OperatingSystem.IsWindows(); // made for Windows; Linux and macOS have not run with real instruments yet
		description["firewall"] = Network.FirewallRule.Status(); // null without a Windows Firewall
		return description;
	}

	/// <summary>Makes the Windows Firewall rule for the DHCP port (and removes the rules that block LabOrchestra there), with one administrator prompt on
	/// this computer. Returns the firewall's status afterwards.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("allow_dhcp_in_firewall")]
	public Dictionary<string, object?> AllowDhcpInFirewall()
	{
		if (!IsLocalCaller()) throw new HubException(Errors.Json("PermissionError", "The firewall rule is made on the server's own computer only: the administrator prompt appears there"));
		try { return Network.FirewallRule.Allow(); }
		catch (OperationCanceledException e) { throw new HubException(Errors.Json("PermissionError", e.Message)); }
		catch (PlatformNotSupportedException e) { throw new HubException(Errors.Json("NotImplementedError", e.Message)); }
		catch (Exception e) when (e is InvalidOperationException or TimeoutException or System.ComponentModel.Win32Exception or IOException)
		{
			throw new HubException(Errors.Json("RuntimeError", e.Message));
		}
	}

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("set_instrument_network")]
	public void SetInstrumentNetwork(bool enabled, string? adapter, string? poolStart, string? poolEnd, int? leaseSeconds)
	{
		// a DHCP server is started from the computer it runs on, like the editor and the AI setup: not by whoever can reach the page over the network
		if (!IsLocalCaller()) throw new HubException(Errors.Json("PermissionError", "The instrument network is switched on and off on the server's own computer only"));
		try { instrumentNetwork.Configure(enabled, adapter, poolStart, poolEnd, leaseSeconds); }
		catch (Exception e) when (e is ArgumentException or InvalidOperationException) { throw Fail(e, "RuntimeError"); }
	}

	/// <summary>Allows a device (by its hardware address) and gives it a name and an address (the next free one when none is named).</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("allow_network_device")]
	public Dictionary<string, object?> AllowNetworkDevice(string mac, string name, string? ip)
	{
		try { var device = instrumentNetwork.Allow(mac, name, ip); return new() { ["mac"] = mac.ToLowerInvariant(), ["name"] = device.Name, ["ip"] = device.Ip }; }
		catch (Exception e) when (e is ArgumentException or InvalidOperationException) { throw Fail(e, "RuntimeError"); }
	}

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("ignore_network_device")]
	public void IgnoreNetworkDevice(string mac) => NetworkChange(() => instrumentNetwork.Ignore(mac));

	/// <summary>Lists an ignored device as new again.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("unignore_network_device")]
	public void UnignoreNetworkDevice(string mac) => NetworkChange(() => instrumentNetwork.Unignore(mac));

	[Authorize(Roles = Roles.Client)]
	[HubMethodName("forget_network_device")]
	public void ForgetNetworkDevice(string mac) => NetworkChange(() => instrumentNetwork.Forget(mac));

	private void NetworkChange(Action change)
	{
		try { change(); }
		catch (Exception e) when (e is ArgumentException or InvalidOperationException) { throw Fail(e, "RuntimeError"); }
	}

	/// <summary>The addresses that the DHCP server for instruments gives (value: the address, label: the name and the address), for options that are
	/// picked from them (<c>IpAddress</c>); empty while it is off.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("list_ip_addresses")]
	public List<Dictionary<string, string>> ListIpAddresses() =>
		!instrumentNetwork.Enabled ? []
		: instrumentNetwork.Describe()["devices"] is List<Dictionary<string, object?>> allowed
			? allowed.Select(d => new Dictionary<string, string> { ["value"] = (string)d["ip"]!, ["label"] = $"{d["name"]} ({d["ip"]})" }).ToList()
			: [];

	// --- AI access (MCP) -------------------------------------------------------------------------------------------------
	/// <summary>The base address under which the caller reached the server ("https://lab-pc:5095"), for the address that an AI client is given.</summary>
	private string BaseUrl() => Context.GetHttpContext() is { } http ? $"{http.Request.Scheme}://{http.Request.Host}" : "";

	private bool IsLocalCaller() => !(Context.GetHttpContext()?.Connection.RemoteIpAddress is { } ip && !System.Net.IPAddress.IsLoopback(ip));

	/// <summary>The state of AI access: the global mode, the tokens, the address, and whether this caller is on the server's own computer (then
	/// the server can set up an AI client there).</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("get_mcp")]
	public Dictionary<string, object?> GetMcp() => new()
	{
		["mode"] = mcpSettings.Mode,
		["modes"] = Mcp.McpSettings.Modes,
		// on the server's own computer the browser uses the local address, which means nothing on another computer
		["url"] = network.Active && IsLocalCaller() ? Network.NetworkNames.Url(network.Names[0], network.Port) : BaseUrl(),
		["local"] = IsLocalCaller(),
		["tokens"] = tokenStore.List().Where(t => t.Kind == "mcp").Select(t => new Dictionary<string, object?> { ["id"] = t.Id, ["label"] = t.Label, ["mode"] = t.Mode, ["created"] = t.Created.ToUnixTimeSeconds() }).ToList(),
	};

	/// <summary>Off, read-only or control for every AI client (a token may be more limited, never more permissive).</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("set_mcp_mode")]
	public void SetMcpMode(string mode)
	{
		try { mcpSettings.Set(mode); }
		catch (ArgumentException e) { throw new HubException(Errors.Json("ValueError", e.Message)); }
	}

	/// <summary>A token for an AI client; shown here once. mode: read_only or control.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("create_mcp_token")]
	public Dictionary<string, object?> CreateMcpToken(string label, string mode)
	{
		if (mode is not ("read_only" or "control")) throw new HubException(Errors.Json("ValueError", "The mode of a token must be read_only or control"));
		var (token, record) = tokenStore.Create("mcp", null, string.IsNullOrWhiteSpace(label) ? "AI client" : label.Trim(), mode);
		return new() { ["token"] = token, ["id"] = record.Id, ["label"] = record.Label, ["mode"] = mode, ["url"] = BaseUrl() };
	}

	/// <summary>Sets up an AI client on the server's own computer (client: claude-code or claude-desktop): makes a token and runs the installer of the
	/// laborchestra package there. Only for a caller on that computer. When AI access is off it is switched to <paramref name="mode"/>.</summary>
	[Authorize(Roles = Roles.Client)]
	[HubMethodName("install_mcp")]
	public async Task<Dictionary<string, object?>> InstallMcp(string client, string mode)
	{
		if (!IsLocalCaller()) throw new HubException(Errors.Json("PermissionError", "This sets up an AI client on the computer that the server runs on: open LabOrchestra there, or use the command for another computer"));
		if (client is not ("claude-code" or "claude-desktop")) throw new HubException(Errors.Json("ValueError", "client must be claude-code or claude-desktop"));
		if (mode is not ("read_only" or "control")) throw new HubException(Errors.Json("ValueError", "mode must be read_only or control"));
		var python = await environments.GetBridgePythonAsync(Context.ConnectionAborted);
		var name = client == "claude-code" ? "Claude Code on the server computer" : "Claude Desktop on the server computer";
		foreach (var old in tokenStore.List().Where(t => t.Kind == "mcp" && t.Label == name)) tokenStore.Revoke(old.Id); // installing again replaces the token
		var (token, _) = tokenStore.Create("mcp", null, name, mode);
		var url = BaseUrl().Replace("localhost", "127.0.0.1");
		var info = new System.Diagnostics.ProcessStartInfo(python) { RedirectStandardOutput = true, RedirectStandardError = true, UseShellExecute = false };
		foreach (var a in new[] { "-m", "laborchestra.cli", "mcp", "install", "--client", client, "--url", url, "--bridge", "python" }) info.ArgumentList.Add(a);
		info.Environment["LABORCHESTRA_MCP_TOKEN"] = token; // not on the command line, where other programs could read it
		using var process = System.Diagnostics.Process.Start(info)!;
		var output = process.StandardOutput.ReadToEndAsync();
		var errors = process.StandardError.ReadToEndAsync();
		await process.WaitForExitAsync(Context.ConnectionAborted);
		var text = ((await output).Trim() + "\n" + (await errors).Trim()).Trim();
		if (process.ExitCode != 0)
		{
			tokenStore.List().Where(t => t.Kind == "mcp" && t.Label == name).ToList().ForEach(t => tokenStore.Revoke(t.Id)); // nothing was set up: no token left over
			throw new HubException(Errors.Json("InstallError", text));
		}
		if (mcpSettings.Mode == "off") mcpSettings.Set(mode);
		return new() { ["output"] = text, ["mode"] = mcpSettings.Mode };
	}

	/// <summary>What happened to devices, oldest first: actions with their caller and status changes. Persistent, also outside recordings.</summary>
	[HubMethodName("get_events")]
	public List<Dictionary<string, object?>> GetEvents(string? device, string? kind, double since, double until, int limit) =>
		eventLog.Events(device, kind, since, until, Math.Clamp(limit, 1, 5000));

	/// <summary>The history of a numeric state field (one value per ten seconds is kept) as [time, value] pairs; <c>maxPoints</c> 0 returns every value.</summary>
	[HubMethodName("get_history")]
	public List<double[]> GetHistory(string device, string path, double since, double until, int maxPoints)
	{
		try { return eventLog.History(device, path, since, until, Math.Max(0, maxPoints)); } // 0: every value, up to a million
		catch (ArgumentException e) { throw Fail(e, "ValueError"); }
	}

	[HubMethodName("add_note")]
	public string AddNote(string text, string[]? refs)
	{
		try { return eventLog.AddNote(text, refs, Caller()); }
		catch (ArgumentException e) { throw new HubException(Errors.Json("ValueError", e.Message)); }
	}

	[HubMethodName("get_notes")]
	public List<Dictionary<string, object?>> GetNotes(string? reference, double since, int limit) => eventLog.Notes(reference, since, Math.Clamp(limit, 1, 1000));

	/// <summary>An error in a browser (React error boundary, window.onerror), so that it shows up in the server's log, where AI and people look.</summary>
	[HubMethodName("report_client_error")]
	public void ReportClientError(string message, string? stack, string? where)
	{
		var count = (int)(Context.Items["reported"] ?? 0) + 1; // a page stuck in a loop must not flood the log
		Context.Items["reported"] = count;
		if (count > 50) return;
		var client = Context.Items["client"] as string ?? "client";
		logs.Add("client", "ERROR", $"{client}:{(where ?? "page")[..Math.Min(40, (where ?? "page").Length)]}", message.Length > 2000 ? message[..2000] + "..." : message,
			stack is { Length: > 20000 } ? stack[..20000] : stack);
	}

	[HubMethodName("get_logs")]
	public List<Dictionary<string, object?>> GetLogs(string? source, string? level, long since, int limit) =>
		logs.Get(source, level, since, Math.Clamp(limit, 1, 2000));

	[HubMethodName("subscribe_logs")]
	public Task SubscribeLogs(string source) => Groups.AddToGroupAsync(Context.ConnectionId, "logs:" + source);

	[HubMethodName("unsubscribe_logs")]
	public Task UnsubscribeLogs(string source) => Groups.RemoveFromGroupAsync(Context.ConnectionId, "logs:" + source);

	[HubMethodName("action")]
	public Task<object?> Action(string device, string name, object?[] args) => invoker.ActionAsync(device, name, args, Caller(), Context.ConnectionAborted);

	/// <summary>An action of one channel of a device: <c>channel</c> is its index or its name (<see cref="ChannelAddress"/>); <c>args</c> without it.</summary>
	[HubMethodName("channel_action")]
	public Task<object?> ChannelAction(string device, object? channel, string name, object?[] args) => invoker.ActionAsync(device, name, args, Caller(), Context.ConnectionAborted, channel);
}
