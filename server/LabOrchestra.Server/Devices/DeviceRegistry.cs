using LabOrchestra.Server.Events;
using LabOrchestra.Server.Hubs;
using Microsoft.AspNetCore.SignalR;

namespace LabOrchestra.Server.Devices;

public sealed class DeviceEntry
{
	public required string Id { get; init; }
	public string Status { get; set; } = "starting";
	public string? Error { get; set; }
	/// <summary>The latest error or offline reason, kept while the device starts again (its status is "starting" then, without an error), so that it can still be
	/// read and copied; gone when the device has been ready for <see cref="DeviceRegistry.KeepLastError"/> (a device that fails soon after it is ready, in its
	/// acquisition for example, keeps it) or is stopped.</summary>
	public string? LastError { get; set; }
	public DateTimeOffset? LastErrorAt { get; set; }
	public object? Schema { get; set; }
	public Dictionary<string, object?>? State { get; set; }
	/// <summary>Counts every change of the state, so that clients notice a patch they missed.</summary>
	public long Revision { get; set; }
	public string? ConnectionId { get; set; }
	/// <summary>For devices that run inside the server: how to call their actions (no hub in between).</summary>
	public Func<string, object?[], string, CancellationToken, Task<object?>>? LocalCall { get; set; }
	/// <summary>The streams of a device that runs inside the server.</summary>
	public LabOrchestra.Sdk.StreamRegistry? Streams { get; set; }
	/// <summary>The device itself, if it runs inside the server (recordings ask it for its own data).</summary>
	public LabOrchestra.Sdk.Device? LocalDevice { get; set; }
	/// <summary>Publishes what the device inside the server changed at once, instead of after its usual 50 ms (a recording's end state needs it).</summary>
	public Func<Task>? LocalFlush { get; set; }
	/// <summary>How often a worker registered; lets the supervisor tell whether a process ever came up.</summary>
	public int Registrations { get; set; }
	/// <summary>Actions in a row that failed for a reason on the device's side (not a wrong argument).</summary>
	public int ActionFailures { get; set; }
	/// <summary>Why the status is "degraded": "actions" or "state"; null otherwise.</summary>
	public string? DegradedBy { get; set; }
	/// <summary>The device's source file changed after the worker started: what runs is not what is on disk.</summary>
	public bool Changed { get; set; }
	/// <summary>The device's file is gone (removed or renamed) while the device is known: it runs on what it loaded, and starts no more.</summary>
	public bool FileMissing { get; set; }
	/// <summary>Dependencies the device's environment could not get (not on PyPI, not in vendor/); null once it was built.</summary>
	public IReadOnlyList<string>? MissingPackages { get; set; }
	/// <summary>Set while the worker uses much memory or keeps a core busy (see WorkerResources): memory_mb, cpu_cores, cpu_share, high_memory, high_cpu.</summary>
	public IReadOnlyDictionary<string, object?>? Resources { get; set; }
	/// <summary>The device runs in somebody's editor (a debugger), not in a worker of the server: see EditorSessions.</summary>
	public bool Held { get; set; }
	/// <summary>"service" when the device is configured from the services folder: known before the worker has registered a schema, so a service that fails to start is still listed as one.</summary>
	public string? KindHint { get; set; }
	/// <summary>Counts every change of anything about the device (status, state, patches). A client that holds a snapshot and gets an
	/// older one later, because the answer to its request overtook by an event, keeps the newer.</summary>
	public long Version { get; set; }
}

/// <summary>All configured devices with their status, schema and last reported state. Changes go to the clients as
/// "device" (everything about one device) or "device_patch" (only what changed in the state, with the new revision).</summary>
public sealed class DeviceRegistry(IHubContext<ControlHub> control, EventBus bus, ILogger<DeviceRegistry> log)
{
	private readonly object _lock = new();
	private readonly Dictionary<string, DeviceEntry> _devices = new();

	/// <summary>Where the versions of this server run start: the clock, 100 per millisecond. A client that stays connected across a restart (the page is open while
	/// the server restarts) ignores snapshots and updates with a version lower than the one it has, so a new run must count above everything an earlier one reached
	/// (a counter from 0 made every device look old until the page was reloaded). A device changes far less often than 100 times per millisecond.</summary>
	private static readonly long VersionBase = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() * 100;

	public void Declare(string id, string? kindHint = null) => Mutate(id, true, e => { e.KindHint = kindHint ?? e.KindHint; e.Status = "starting"; e.Error = null; e.ConnectionId = null; e.Changed = false; e.FileMissing = false; return true; });

	public void SetHeld(string id, bool held) => Mutate(id, false, e => { if (e.Held == held) return false; e.Held = held; return true; });

	public void SetFileMissing(string id, bool missing) => Mutate(id, false, e => { if (e.FileMissing == missing) return false; e.FileMissing = missing; return true; });
	public void SetMissingPackages(string id, IReadOnlyList<string>? packages) =>
		Mutate(id, false, e => { if ((e.MissingPackages ?? []).SequenceEqual(packages ?? [])) return false; e.MissingPackages = packages is { Count: > 0 } ? packages : null; return true; });
	public void SetResources(string id, IReadOnlyDictionary<string, object?>? resources) =>
		Mutate(id, false, e => { if (e.Resources is null && resources is null) return false; e.Resources = resources; return true; });
	public void SetChanged(string id, bool changed) => Mutate(id, false, e => { if (e.Changed == changed) return false; e.Changed = changed; return true; });

	/// <summary>A device that can be used: connected, and either fine ("ready") or working with problems ("degraded").</summary>
	public static bool IsUp(string status) => status is "ready" or "degraded";

	private const int DegradedAfter = 3;

	/// <summary>Told when a device goes into the status "error" (not when it stays there): the server's event "device.error".</summary>
	public Action<string, string?>? OnError { get; set; }

	public void SetStatus(string id, string status, string? error = null)
	{
		var before = Get(id)?.Status;
		SetStatusCore(id, status, error);
		if (status == "error" && before != "error") OnError?.Invoke(id, error);
	}

	private void SetStatusCore(string id, string status, string? error) =>
		Mutate(id, false, e =>
		{
			e.Status = status; e.Error = error; e.ActionFailures = 0; e.DegradedBy = null;
			if (status is "error" or "offline" && error is not null) (e.LastError, e.LastErrorAt) = (error, DateTimeOffset.UtcNow);
			else if (status == "stopped") (e.LastError, e.LastErrorAt) = (null, null);
			if (!IsUp(status)) (e.ConnectionId, e.LocalCall, e.Streams, e.LocalDevice, e.LocalFlush) = (null, null, null, null, null); // a device of a plugin must not be kept in memory by this
			return true;
		});

	/// <summary>An action ended. Several failures in a row that are not the caller's mistakes make the device "degraded"; a success ends it.</summary>
	public void ActionFinished(string id, string? errorType, string? message)
	{
		Mutate(id, false, e =>
		{
			if (!IsUp(e.Status)) return false;
			if (errorType is null)
			{
				e.ActionFailures = 0;
				if (e.DegradedBy != "actions") return false;
				(e.Status, e.Error, e.DegradedBy) = ("ready", null, null);
				return true;
			}
			if (CallerMistakes.Contains(errorType)) return false;
			e.ActionFailures++;
			if (e.ActionFailures < DegradedAfter || e.Status == "degraded" && e.DegradedBy != "actions") return false;
			(e.Status, e.DegradedBy, e.Error) = ("degraded", "actions", $"{e.ActionFailures} actions in a row failed, the last with {errorType}: {message}");
			return true;
		});
	}

	/// <summary>The driver says that its instrument cannot be reached (a lost connection, a powered-off instrument). Unlike "error" the process lives and
	/// keeps its connection, and the driver tries again by itself; actions are refused with the reason, and clients show no values.</summary>
	public void SetOffline(string id, string connectionId, string reason) =>
		Mutate(id, false, e =>
		{
			if (e.ConnectionId != connectionId || !(IsUp(e.Status) || e.Status == "offline")) return false;
			e.Status = "offline"; e.Error = reason; e.DegradedBy = null; e.ActionFailures = 0;
			(e.LastError, e.LastErrorAt) = (reason, DateTimeOffset.UtcNow);
			return true;
		});

	/// <summary>The instrument can be reached again.</summary>
	public void SetOnline(string id, string connectionId) =>
		Mutate(id, false, e =>
		{
			if (e.ConnectionId != connectionId || e.Status != "offline") return false;
			(e.Status, e.Error, e.LastError, e.LastErrorAt) = ("ready", null, null, null);
			return true;
		});

	/// <summary>The device sent a state update that could not be applied (the device resends its whole state; accepting that ends this).</summary>
	public void StateRejected(string id, string connectionId, string reason) =>
		Mutate(id, false, e =>
		{
			if (e.ConnectionId != connectionId || e.Status != "ready") return false;
			(e.Status, e.DegradedBy, e.Error) = ("degraded", "state", $"A state update was rejected: {reason}");
			return true;
		});

	/// <summary>Errors that say the call was wrong or was stopped on purpose, not that the device has a problem.</summary>
	private static readonly HashSet<string> CallerMistakes =
	[
		"ValueError", "TypeError", "KeyError", "LookupError", "IndexError", "SchemaError", "InterruptedError", "DeviceNotReady", "NotImplementedError",
	];

	/// <summary>A device is ready. A device that runs inside the server hands over how to call it and its streams <b>in the same step</b>: clients react to the
	/// status at once, and one that subscribed to a stream or called an action between "ready" and a second call was refused ("offers no streams").</summary>
	public void Registered(string id, string connectionId, object schema, Dictionary<string, object?> state,
		(Func<string, object?[], string, CancellationToken, Task<object?>> Call, LabOrchestra.Sdk.StreamRegistry Streams, LabOrchestra.Sdk.Device Device, Func<Task> Flush)? local = null) =>
		Mutate(id, false, e =>
		{
			e.Status = "ready"; e.Error = null; e.DegradedBy = null; e.ActionFailures = 0; e.ConnectionId = connectionId; e.Schema = schema; e.State = state;
			if (local is { } l) (e.LocalCall, e.Streams, e.LocalDevice, e.LocalFlush) = (l.Call, l.Streams, l.Device, l.Flush);
			e.Revision++; e.Registrations++;
			if (e.LastError is not null) ForgetLastErrorLater(id, e.Registrations);
			return true;
		}, replaced: true);

	/// <summary>How long a device must stay ready before its last error is forgotten.</summary>
	public static readonly TimeSpan KeepLastError = TimeSpan.FromSeconds(30);

	private void ForgetLastErrorLater(string id, int registration) =>
		_ = Task.Delay(KeepLastError).ContinueWith(_ => Mutate(id, false, e =>
		{
			if (e.Registrations != registration || !IsUp(e.Status) || e.LastError is null) return false; // started again or failed meanwhile: keep it
			(e.LastError, e.LastErrorAt) = (null, null);
			return true;
		}), TaskScheduler.Default);

	/// <summary>The device sends its whole state (it does so when a patch was rejected).</summary>
	public bool StateReplaced(string id, string connectionId, Dictionary<string, object?> state) =>
		Mutate(id, false, e =>
		{
			if (e.ConnectionId != connectionId) return false;
			e.State = state; e.Revision++;
			if (e.DegradedBy == "state") (e.Status, e.Error, e.DegradedBy) = ("ready", null, null);
			return true;
		}, replaced: true);

	public void StatePatched(string id, string connectionId, Dictionary<string, object?> patch, string by)
	{
		lock (_lock)
		{
			if (!_devices.TryGetValue(id, out var e) || e.ConnectionId != connectionId || e.State is null)
				throw new InvalidOperationException("The device is not registered on this connection");
			StatePatch.Apply(e.State, patch);
			e.Revision++;
			e.Version++;
			Send("device_patch", id, e.Revision, patch, e.Version); // inside the lock: updates reach the clients in order
			bus.Publish(id, "patch", by, patch);
		}
	}

	public void Disconnected(string id, string connectionId) =>
		Mutate(id, false, e =>
		{
			if (e.ConnectionId != connectionId) return false; // a newer connection already took over
			e.Status = "reconnecting"; e.ConnectionId = null; // the process lives and connects again by itself; if it ended, the supervisor says so
			return true;
		});

	public void SetLocalCall(string id, string connectionId, Func<string, object?[], string, CancellationToken, Task<object?>> call, LabOrchestra.Sdk.StreamRegistry streams, LabOrchestra.Sdk.Device device, Func<Task> flush)
	{
		lock (_lock)
			if (_devices.TryGetValue(id, out var e) && e.ConnectionId == connectionId) (e.LocalCall, e.Streams, e.LocalDevice, e.LocalFlush) = (call, streams, device, flush);
	}

	/// <summary>The devices that run inside the server and are ready.</summary>
	/// <summary>The device of this server with that id while it is up, or null.</summary>
	public LabOrchestra.Sdk.Device? LocalDevice(string id)
	{
		lock (_lock) return _devices.TryGetValue(id, out var e) && e.LocalDevice is not null && IsUp(e.Status) ? e.LocalDevice : null;
	}

	public List<(string Id, LabOrchestra.Sdk.Device Device, Func<Task> Flush)> LocalDevices()
	{
		lock (_lock) return _devices.Values.Where(e => e is { LocalDevice: not null } && IsUp(e.Status)).Select(e => (e.Id, e.LocalDevice!, e.LocalFlush ?? (() => Task.CompletedTask))).ToList();
	}

	public void Remove(string id)
	{
		lock (_lock)
			if (_devices.Remove(id)) Send("device_removed", id);
	}

	public DeviceEntry? Get(string id)
	{
		lock (_lock) return _devices.TryGetValue(id, out var e) ? e : null;
	}

	/// <summary>Reads from a device's entry while nothing changes it (its state is patched under the same lock); default when there is none.</summary>
	public T? Read<T>(string id, Func<DeviceEntry, T> read)
	{
		lock (_lock) return _devices.TryGetValue(id, out var e) ? read(e) : default;
	}

	public Dictionary<string, object?>? Snapshot(string id)
	{
		lock (_lock) return _devices.TryGetValue(id, out var e) ? Snapshot(e) : null;
	}

	public Dictionary<string, Dictionary<string, object?>> All()
	{
		lock (_lock) return _devices.ToDictionary(kv => kv.Key, kv => Snapshot(kv.Value));
	}

	/// <summary>Runs a change; if it changed something, tells the clients and publishes events (status, and the whole state when it was replaced).</summary>
	private bool Mutate(string id, bool create, Func<DeviceEntry, bool> change, bool replaced = false)
	{
		lock (_lock)
		{
			if (!_devices.TryGetValue(id, out var entry))
			{
				if (!create) return false;
				_devices[id] = entry = new DeviceEntry { Id = id, Version = VersionBase };
			}
			var (status, error) = (entry.Status, entry.Error);
			if (!change(entry)) return false;
			entry.Version++;
			Send("device", id, Snapshot(entry));
			if (entry.Status != status || entry.Error != error)
				bus.Publish(id, "status", "supervisor", new() { ["status"] = entry.Status, ["error"] = entry.Error });
			if (replaced && entry.State is not null)
				bus.Publish(id, "replace", "device", new() { ["state"] = Plain.Clone(entry.State) });
			return true;
		}
	}

	/// <summary>Takes the current states and starts listening for events in one step, so that nothing is lost or counted twice.</summary>
	public Dictionary<string, Dictionary<string, object?>> SnapshotAndSubscribe(Action<DeviceEvent> listener)
	{
		lock (_lock)
		{
			var all = _devices.ToDictionary(kv => kv.Key, kv => (Dictionary<string, object?>)Plain.Clone(Snapshot(kv.Value))!);
			bus.Published += listener;
			return all;
		}
	}

	public void Unsubscribe(Action<DeviceEvent> listener) => bus.Published -= listener;

	private void Send(string method, params object?[] args) =>
		control.Clients.All.SendCoreAsync(method, args).ContinueWith(
			t => log.LogWarning(t.Exception, "Could not notify the clients ({Method})", method), TaskContinuationOptions.OnlyOnFaulted);

	private static Dictionary<string, object?> Snapshot(DeviceEntry e) => new()
	{
		["status"] = e.Status,
		["error"] = e.Error,
		["last_error"] = e.LastError,
		["last_error_at"] = e.LastErrorAt?.ToString("o"),
		["schema"] = e.Schema,
		["state"] = e.State,
		["revision"] = e.Revision,
		["changed"] = e.Changed,
		["file_missing"] = e.FileMissing,
		["missing_packages"] = e.MissingPackages,
		["resources"] = e.Resources,
		["in_editor"] = e.Held,
		["kind"] = (e.Schema as Dictionary<string, object?>)?.GetValueOrDefault("kind") as string ?? e.KindHint,
		["version"] = e.Version,
	};
}
