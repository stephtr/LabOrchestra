using System.Reflection;
using System.Runtime.ExceptionServices;
using System.Text.Json;
using LabOrchestra.Sdk;
using LabOrchestra.Server.Devices;
using LabOrchestra.Server.Logging;

namespace LabOrchestra.Server.Drivers;

/// <summary>An error of an action of an in-process device, with the type and traceback the caller should see.</summary>
public sealed class DeviceActionException(string type, string message, string? traceback) : Exception(message)
{
	public string Type { get; } = type;
	public string? Traceback { get; } = traceback;
}

/// <summary>Runs one C# device inside the server and makes it look like any other device: registers it with its schema, publishes its
/// state as patches (collected for 50 ms, with the caller of the action that caused them), answers actions, writes its log.</summary>
public sealed class InProcessDevice(string id, DeviceConfig config, Type driver, DeviceRegistry registry, LogStore logs, SettingsStore settings)
{
	public const string ConnectionPrefix = "local:";
	private static readonly AsyncLocal<string?> Caller = new();

	private readonly string _connection = $"{ConnectionPrefix}{id}:{Guid.NewGuid():N}";
	private readonly JsonSerializerOptions _json = Wire.NewJson();
	private readonly JsonSerializerOptions _outJson = Wire.NewSentJson(); // state and results: a float stays a float
	private readonly SemaphoreSlim _flushGate = new(1, 1);
	private readonly SemaphoreSlim _dirty = new(0);
	private readonly HashSet<string> _callers = new();
	private IReadOnlyDictionary<string, ActionInfo> _actions = new Dictionary<string, ActionInfo>();
	private List<(string Mount, Part Part)> _parts = [];
	private Device _device = null!;
	private Dictionary<string, object?> _sent = new();
	private int _dirtyFlag;
	private string? _savedSettings;
	private HashSet<string> _profileProblems = [];
	private readonly HashSet<string> _nameProblems = []; // what is wrong with the option channel_names (logged once each)
	private HashSet<string> _sizeProblems = [];

	public Device Device => _device;

	/// <summary>Starts the device and keeps it running until <paramref name="stop"/>; throws if it cannot start or fails.</summary>
	public async Task RunAsync(CancellationToken stop)
	{
		_device = (Device)Activator.CreateInstance(driver)!;
		_device.Attach(id, new DeviceLogger(id, logs));
		_device.SetOptions(ParseOptions());
		_actions = DriverSchema.Actions(driver);
		_parts = [.. DriverSchema.Parts(driver).Select(p => (p.Mount, p.Property.GetValue(_device) as Part)).Where(p => p.Item2 is not null).Select(p => (p.Mount, p.Item2!))];
		var schema = DriverSchema.Build(id, driver);
		((List<object?>)schema["streams"]!).AddRange(_device.Streams.Names());

		await _device.ConnectAsync(stop);
		schema["streams"] = _device.Streams.Names().Cast<object?>().ToList();
		RestoreSettings();
		_sent = Snapshot();
		CheckProfiles(_sent);
		CheckSize(_sent);
		registry.Registered(id, _connection, schema, _sent, (Invoke, _device.Streams, _device, FlushAsync));
		_device.StateChanged += OnChanged;
		_device.ConnectionChanged += OnConnectionChanged;
		using var publishing = CancellationTokenSource.CreateLinkedTokenSource(stop);
		var publisher = Task.Run(() => PublishLoopAsync(publishing.Token), CancellationToken.None);
		try
		{
			var run = _device.RunAsync(stop);
			var stopped = Task.Delay(Timeout.Infinite, stop);
			await Task.WhenAny(run, stopped);
			if (run.IsFaulted) ExceptionDispatchInfo.Capture(run.Exception!.InnerException!).Throw();
			if (!run.IsCompleted) await run.ConfigureAwait(false);
			else await stopped.ConfigureAwait(false); // RunAsync had nothing to do: the device stays until it is stopped
		}
		catch (OperationCanceledException) when (stop.IsCancellationRequested) { }
		finally
		{
			_device.StateChanged -= OnChanged;
			_device.ConnectionChanged -= OnConnectionChanged;
			publishing.Cancel();
			try { await publisher; } catch (OperationCanceledException) { }
			try { await _device.CloseAsync(); }
			catch (Exception e) { logs.Add($"device:{id}", "ERROR", "supervisor", $"CloseAsync failed: {e.Message}", e.ToString()); }
		}
	}

	private object ParseOptions()
	{
		var (optionsType, _) = DriverSchema.TypesOf(driver);
		try
		{
			// channel_names is the host's (it names the channels in the state for every device), not an option of the driver
			var json = config.Config is null ? "{}" : JsonSerializer.Serialize(config.Config.Where(kv => kv.Key != ChannelNames.Option).ToDictionary(kv => kv.Key, kv => kv.Value));
			return JsonSerializer.Deserialize(json, optionsType, _json)!;
		}
		catch (JsonException e)
		{
			throw new InvalidOperationException($"The options of '{id}' are not valid: {e.Message}");
		}
	}

	private void OnConnectionChanged(string? offlineReason)
	{
		if (offlineReason is not null) { registry.SetOffline(id, _connection, offlineReason); logs.Add($"device:{id}", "WARNING", "supervisor", $"Offline: {offlineReason}"); }
		else { registry.SetOnline(id, _connection); logs.Add($"device:{id}", "INFO", "supervisor", "Online again"); }
	}

	private Dictionary<string, object?> Snapshot()
	{
		JsonElement element;
		var parts = new List<(string Mount, JsonElement State)>();
		lock (_device.StateLock)
		{
			element = JsonSerializer.SerializeToElement(_device.StateObject, _outJson);
			foreach (var (mount, part) in _parts) parts.Add((mount, JsonSerializer.SerializeToElement(part.StateObject, part.StateObject.GetType(), _outJson)));
		}
		var state = (Dictionary<string, object?>)Plain.FromJson(element)!;
		foreach (var (mount, partState) in parts) state[mount] = Plain.FromJson(partState); // the part's own state, at its mount
		var problems = ChannelNames.Apply(state, config.Config is not null && config.Config.TryGetValue(ChannelNames.Option, out var names) ? names : null, _actions.Keys);
		lock (_nameProblems)
		{
			foreach (var problem in problems.Where(p => !_nameProblems.Contains(p))) logs.Add($"device:{id}", "ERROR", "supervisor", $"Option channel_names: {problem}");
			_nameProblems.Clear();
			_nameProblems.UnionWith(problems);
		}
		return state;
	}

	/// <summary>Reports (as an error, once per problem, until it is gone) that the state or the actions do not fit a profile the driver claims.
	/// The update is still sent: a device that is a little wrong must stay visible, and the log says what to fix. As the Python worker does.</summary>
	private void CheckProfiles(Dictionary<string, object?> state)
	{
		var claimed = DriverSchema.Profiles(driver).Select(p => (p.Profile.Name, p.At)).ToList();
		if (claimed.Count == 0) return;
		var current = ProfileCheck.Check(claimed, state, _actions.Keys, name => _actions[name].Parameters.Select(p => Wire.Name(p.Name!)).ToList()).ToHashSet();
		if (_profileProblems.Count > 0 && current.Count == 0) logs.Add($"device:{id}", "INFO", "supervisor", "The state fits the profile again"); // ends the errors above for get_problems
		foreach (var problem in current.Except(_profileProblems).Order())
			logs.Add($"device:{id}", "ERROR", "supervisor", $"The state does not fit the profile ({problem})");
		_profileProblems = current;
	}

	/// <summary>Reports (as an error, once per problem, until it is gone) a state that is too large to follow. The update is still sent;
	/// the fix is the driver's. As the Python worker does.</summary>
	private void CheckSize(Dictionary<string, object?> state)
	{
		var current = StateSize.Problems(state).ToHashSet();
		if (_sizeProblems.Count > 0 && current.Count == 0) logs.Add($"device:{id}", "INFO", "supervisor", "The state is small enough again"); // ends the errors above for get_problems
		foreach (var problem in current.Except(_sizeProblems).Order())
			logs.Add($"device:{id}", "ERROR", "supervisor", $"The state is too large ({problem}): keep only current values in it, and give a history, a spectrum or a list of points out through an action");
		_sizeProblems = current;
	}

	/// <summary>The settings as JSON, or null if the device keeps none (or cannot say).</summary>
	private string? CurrentSettings()
	{
		try
		{
			lock (_device.StateLock)
			{
				// the device's settings, and each part's under its mount
				var own = _device.SaveSettings() is { } values ? JsonSerializer.SerializeToNode(values, values.GetType(), _json) : null;
				var all = own as System.Text.Json.Nodes.JsonObject;
				if (own is not null && all is null) return own.ToJsonString(); // not an object: the parts' settings have no place beside it
				foreach (var (mount, part) in _parts)
					if (part.SaveSettings() is { } partValues)
						(all ??= [])[mount] = JsonSerializer.SerializeToNode(partValues, partValues.GetType(), _json);
				return all?.ToJsonString();
			}
		}
		catch (Exception e)
		{
			logs.Add($"device:{id}", "ERROR", "supervisor", $"The settings could not be read for saving: {e.Message}", e.ToString());
			return null;
		}
	}

	private void RestoreSettings()
	{
		try
		{
			if (settings.Load(id) is { } text)
			{
				using var document = JsonDocument.Parse(text);
				_device.LoadSettings(document.RootElement);
				foreach (var (mount, part) in _parts)
				{
					if (document.RootElement.ValueKind != JsonValueKind.Object || !document.RootElement.TryGetProperty(mount, out var saved) || saved.ValueKind != JsonValueKind.Object) continue;
					try { part.LoadSettings(saved); }
					catch (Exception e) { logs.Add($"device:{id}", "WARNING", "supervisor", $"Not all saved settings of {mount} could be restored: {e.Message}", e.ToString()); }
				}
			}
		}
		catch (Exception e) { logs.Add($"device:{id}", "WARNING", "supervisor", $"Not all saved settings could be restored: {e.Message}", e.ToString()); }
		_savedSettings = CurrentSettings(); // written again only after a change
	}

	private void KeepSettings()
	{
		if (CurrentSettings() is not { } now || now == _savedSettings) return;
		try
		{
			settings.Save(id, (Dictionary<string, object?>)Plain.FromJson(JsonSerializer.Deserialize<JsonElement>(now))!);
			_savedSettings = now;
		}
		catch (Exception e) when (e is IOException or UnauthorizedAccessException) { logs.Add($"device:{id}", "ERROR", "supervisor", $"The settings could not be saved: {e.Message}", null); }
	}

	private void OnChanged()
	{
		if (Caller.Value is { } caller) lock (_callers) _callers.Add(caller);
		if (Interlocked.Exchange(ref _dirtyFlag, 1) == 0) _dirty.Release();
	}

	private async Task PublishLoopAsync(CancellationToken cancel)
	{
		while (true)
		{
			await _dirty.WaitAsync(cancel);
			await Task.Delay(50, cancel); // collect further changes
			await FlushAsync();
		}
	}

	private async Task FlushAsync()
	{
		await _flushGate.WaitAsync();
		try
		{
			Interlocked.Exchange(ref _dirtyFlag, 0);
			var now = Snapshot();
			CheckProfiles(now);
			CheckSize(now);
			var patch = StateDiff.Diff(_sent, now);
			string by;
			lock (_callers) { by = _callers.Count == 0 ? "device" : string.Join(',', _callers.Order()); _callers.Clear(); }
			if (patch is null) return;
			registry.StatePatched(id, _connection, patch, by);
			_sent = now;
			KeepSettings();
		}
		finally { _flushGate.Release(); }
	}

	/// <summary>An action called by someone. When it returns, its effects are already in the state the caller sees.</summary>
	private async Task<object?> Invoke(string name, object?[] args, string caller, CancellationToken cancel)
	{
		if (!_actions.TryGetValue(name, out var action))
			throw new DeviceActionException("LookupError", $"Device '{id}' has no action '{name}' (actions: {string.Join(", ", _actions.Keys)})", null);
		Caller.Value = caller;
		try
		{
			var arguments = Arguments(action, args, cancel);
			// an action of a part runs on the part the device holds (generator.set_on: the device's Generator)
			var target = action.Part is null ? _device : action.Part.GetValue(_device)
				?? throw new InvalidOperationException($"The part {action.Part.Name} of '{id}' is not there (its property is null)");
			var result = action.Method.Invoke(target, arguments);
			if (result is Task task)
			{
				await task;
				result = task.GetType().IsGenericType ? task.GetType().GetProperty("Result")!.GetValue(task) : null;
			}
			await FlushAsync();
			return Result(result);
		}
		catch (Exception e)
		{
			var cause = e is TargetInvocationException { InnerException: { } inner } ? inner : e;
			if (cause is DeviceActionException) throw cause;
			var refused = cause is ArgumentException or FormatException or JsonException; // wrong arguments: the caller's mistake, not a failure of the device
			if (refused) _device.Log.LogInformation("Action {Action} refused: {Message}", name, cause.Message);
			else _device.Log.LogWarning(cause, "Action {Action} failed: {Type}: {Message}", name, cause.GetType().Name, cause.Message);
			await FlushAsync(); // what the action changed before it failed
			throw new DeviceActionException(refused ? "ValueError" : cause.GetType().Name, cause.Message, Tracebacks.Tidy(cause.ToString()));
		}
		finally { Caller.Value = null; }
	}

	/// <summary>An action's result as plain values: objects through JSON (snake_case names), but bytes stay bytes, also as a value of a dictionary
	/// (a camera's image), so that they reach the caller as binary data and not as base64 text.</summary>
	private object? Result(object? value) => value switch
	{
		null => null,
		byte[] bytes => bytes,
		NdArray array => new Dictionary<string, object?> // a numpy array for Python (laborchestra/_arrays.py)
		{
			["ndarray"] = new Dictionary<string, object?> { ["dtype"] = array.Dtype, ["shape"] = array.Shape.Select(n => (object?)n).ToList(), ["data"] = array.Data },
		},
		IDictionary<string, object?> map => map.ToDictionary(kv => kv.Key, kv => Result(kv.Value)),
		_ => Plain.FromJson(JsonSerializer.SerializeToElement(value, value.GetType(), _outJson)),
	};

	private object?[] Arguments(ActionInfo action, object?[] given, CancellationToken cancel)
	{
		if (given.Length > action.Parameters.Length)
			throw new ArgumentException($"{action.Name}() takes {action.Parameters.Length} argument(s), got {given.Length}");
		var all = action.Method.GetParameters();
		var result = new object?[all.Length];
		var next = 0;
		for (var i = 0; i < all.Length; i++)
		{
			var parameter = all[i];
			if (parameter.ParameterType == typeof(CancellationToken)) { result[i] = cancel; continue; }
			if (next < given.Length)
			{
				try
				{
					var json = JsonSerializer.SerializeToElement(Plain.From(given[next]));
					result[i] = JsonSerializer.Deserialize(json, parameter.ParameterType, _json);
				}
				catch (JsonException)
				{
					throw new ArgumentException($"Parameter '{Wire.Name(parameter.Name!)}' must be {DriverSchema.TypeName(parameter.ParameterType)}");
				}
				next++;
			}
			else if (parameter.HasDefaultValue) result[i] = parameter.DefaultValue;
			else throw new ArgumentException($"{action.Name}() is missing the argument '{Wire.Name(parameter.Name!)}'");
		}
		return result;
	}
}
