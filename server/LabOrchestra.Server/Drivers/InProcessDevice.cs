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

	/// <summary>Called when the device has connected and is ready (the supervisor says "Online again" after a lost instrument).</summary>
	public Action? Connected { get; init; }

	/// <summary>Starts the device and keeps it running until <paramref name="stop"/>; throws if it cannot start or fails.</summary>
	public async Task RunAsync(CancellationToken stop)
	{
		_device = (Device)Activator.CreateInstance(driver)!;
		_device.Attach(id, new DeviceLogger(id, logs));
		_device.FindDevice = registry.LocalDevice; // camera links (LinkCamera) find their camera
		_device.Faulted += e => _failed.TrySetException(e);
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
		Connected?.Invoke();
		_device.StateChanged += OnChanged;
		_device.ConnectionChanged += OnConnectionChanged;
		using var publishing = CancellationTokenSource.CreateLinkedTokenSource(stop);
		var publisher = Task.Run(() => PublishLoopAsync(publishing.Token), CancellationToken.None);
		try
		{
			using var running = CancellationTokenSource.CreateLinkedTokenSource(stop);
			var run = _device.RunAsync(running.Token);
			var stopped = Task.Delay(Timeout.Infinite, stop);
			var failed = _failed.Task; // an analysis it attached to a camera failed: as if RunAsync had thrown
			await Task.WhenAny(run, stopped, failed);
			if (run.IsFaulted) ExceptionDispatchInfo.Capture(run.Exception!.InnerException!).Throw();
			if (!run.IsCompleted)
			{
				await Task.WhenAny(run, failed);
				if (failed.IsFaulted)
				{
					running.Cancel();
					try { await run.WaitAsync(TimeSpan.FromSeconds(5)); } catch { } // its own end is not the error
					ExceptionDispatchInfo.Capture(failed.Exception!.InnerException!).Throw();
				}
				await run.ConfigureAwait(false);
			}
			else await (await Task.WhenAny(stopped, _lost.Task, failed)).ConfigureAwait(false); // RunAsync had nothing to do: the device stays until it is stopped, an action finds the instrument gone, or an analysis fails
		}
		catch (OperationCanceledException) when (stop.IsCancellationRequested) { }
		finally
		{
			_device.StateChanged -= OnChanged;
			_device.ConnectionChanged -= OnConnectionChanged;
			publishing.Cancel();
			try { await publisher; } catch (OperationCanceledException) { }
			_device.EndLinks(); // analyses attached to cameras end before the device closes
			try { await _device.CloseAsync(); }
			catch (Exception e) { logs.Add($"device:{id}", "ERROR", "supervisor", $"CloseAsync failed: {e.Message}", e.ToString()); }
		}
	}

	/// <summary>The labels the driver gives its channels when devices.json names none: the property ChannelNames of its options (the default of the
	/// option channel_names, which the host takes out of what the driver is given).</summary>
	private JsonElement? DriverLabels()
	{
		if (_device.OptionsObject.GetType().GetProperty("ChannelNames") is not { } property) return null;
		return property.GetValue(_device.OptionsObject) is { } labels ? JsonSerializer.SerializeToElement(labels, property.PropertyType) : null;
	}

	private object ParseOptions()
	{
		var (optionsType, _) = DriverSchema.TypesOf(driver);
		try
		{
			// channel_names and inverted_channels are the host's (it puts them into the state for every device), not options of the driver
			var json = config.Config is null ? "{}" : JsonSerializer.Serialize(config.Config.Where(kv => kv.Key != ChannelNames.Option && kv.Key != ChannelNames.InvertedOption).ToDictionary(kv => kv.Key, kv => kv.Value));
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
		var problems = ChannelNames.Apply(state, config.Config is not null && config.Config.TryGetValue(ChannelNames.Option, out var names) ? names : DriverLabels(), _actions.Keys);
		ChannelNames.MarkInverted(state, config.Config is not null && config.Config.TryGetValue(ChannelNames.InvertedOption, out var inverted) ? inverted : null);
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
			if (settings.LoadElement(id) is { } root) // NaN and infinities as "NaN", "Infinity" (a Python device's file may have them as bare words)
			{
				_device.LoadSettings(root);
				foreach (var (mount, part) in _parts)
				{
					if (root.ValueKind != JsonValueKind.Object || !root.TryGetProperty(mount, out var saved) || saved.ValueKind != JsonValueKind.Object) continue;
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
			if (cause is ArgumentMismatch) // the arguments do not fit the action (count, type): the caller's mistake, nothing ran
			{
				_device.Log.LogInformation("Action {Action} refused: {Message}", name, cause.Message);
				throw new DeviceActionException("TypeError", cause.Message, null);
			}
			if (cause is OperationCanceledException) // stopped (a move interrupted by stop, as Python's InterruptedError), or the caller went away
				_device.Log.LogInformation(cancel.IsCancellationRequested ? "Action {Action} was cancelled, its caller went away: {Message}" : "Action {Action} was stopped: {Message}", name, cause.Message);
			else if (ErrorTypes.IsConnectionLoss(cause)) // the instrument is away: offline (the reconnect's log says so), no traceback
			{
				_device.Log.LogInformation("Action {Action} failed, the instrument cannot be reached: {Message}", name, cause.Message);
				LostInAction(cause);
			}
			else if (cause is ArgumentException or FormatException && ThrownBy(cause, action.Method)) // refused on purpose by the action's own code
				_device.Log.LogInformation("Action {Action} refused: {Message}", name, cause.Message);
			else _device.Log.LogWarning(cause, "Action {Action} failed: {Type}: {Message}", name, cause.GetType().Name, cause.Message);
			await FlushAsync(); // what the action changed before it failed
			throw new DeviceActionException(ErrorTypes.Of(cause), ErrorTypes.Message(cause), Tracebacks.Tidy(cause.ToString()));
		}
		finally { Caller.Value = null; }
	}

	/// <summary>Whether an exception was thrown by the action's own code (not by a library it called, nor by a bug deeper down): only then is an
	/// ArgumentException a refusal that needs no traceback, as a ValueError raised in a Python action's own frame. An async action's code runs in a
	/// state machine nested in the type that declares it, named after the method.</summary>
	private static bool ThrownBy(Exception e, MethodInfo method)
	{
		var site = e.TargetSite;
		if (site is null) return false;
		if (site == method) return true;
		var machine = site.DeclaringType;
		return machine?.DeclaringType == method.DeclaringType && machine?.Name.StartsWith($"<{method.Name}>", StringComparison.Ordinal) == true;
	}

	/// <summary>The arguments do not fit the action: a TypeError for the caller, as in Python.</summary>
	private sealed class ArgumentMismatch(string message) : Exception(message);

	private readonly TaskCompletionSource _lost = new(TaskCreationOptions.RunContinuationsAsynchronously);
	private readonly TaskCompletionSource _failed = new(TaskCreationOptions.RunContinuationsAsynchronously);

	/// <summary>An action found the instrument gone. A device with its own RunAsync finds out there too; one without ends here, so that the
	/// supervisor shows it offline and connects it again (the Python worker does the same, <c>_lost_in_action</c>).</summary>
	private void LostInAction(Exception cause)
	{
		if (driver.GetMethod(nameof(Device.RunAsync), [typeof(CancellationToken)])?.DeclaringType != typeof(Device)) return;
		_lost.TrySetException(cause);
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
			throw new ArgumentMismatch($"{action.Name}() takes {action.Parameters.Length} argument(s), got {given.Length}");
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
					throw new ArgumentMismatch($"Parameter '{Wire.Name(parameter.Name!)}' must be {DriverSchema.TypeName(parameter.ParameterType)}");
				}
				next++;
			}
			else if (parameter.HasDefaultValue) result[i] = parameter.DefaultValue;
			else throw new ArgumentMismatch($"{action.Name}() is missing the argument '{Wire.Name(parameter.Name!)}'");
		}
		return result;
	}
}
