using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Logging.Abstractions;

namespace LabOrchestra.Sdk;

/// <summary>Marks a device class as a driver that can be named in devices.json: <c>{"driver": "name"}</c>.</summary>
[AttributeUsage(AttributeTargets.Class, Inherited = false)]
public sealed class DriverAttribute(string name) : Attribute
{
	public string Name { get; } = name;
	public string? Description { get; init; }
	/// <summary>The name a person looks for in the "Add device" list ("PicoScope 5000a series"); without one, the driver name is shown.</summary>
	public string? Title { get; init; }
	/// <summary>Who makes the instrument ("Pico Technology"); the "Add device" list shows it in bold and searches it. Leave it out for a driver of any make.</summary>
	public string? Maker { get; init; }
	/// <summary>What kind of instrument it is, as a short word ("oscilloscope", "motion", "vacuum", "source", "optics", "imaging", "environment", "electrical", "power", "io"): the "Add device" list is grouped by it. Another word gets a group of its own.</summary>
	public string? Category { get; init; }
	/// <summary>The built-in widget of the client that shows this device (e.g. "oscilloscope"); without one, the generated card is used.</summary>
	public string? Widget { get; init; }
}

/// <summary>Says that a driver, or a <see cref="Part"/> of it, fits a profile (see the Python package, laborchestra.profiles: the profiles
/// are written once, in Python; the schema of the device names them and the server checks the device against them). A class may say several
/// profiles when their channels, if they have any, are the same channels; a profile of other channels (an oscilloscope's generator) is a
/// part.</summary>
[AttributeUsage(AttributeTargets.Class, AllowMultiple = true, Inherited = true)]
public sealed class ProfileAttribute(string name, int version = 1) : Attribute
{
	public string Name { get; } = name;
	public int Version { get; } = version;
}

/// <summary>One entry of a list the user picks from when setting up a device: the <see cref="Value"/> goes into the option, the <see cref="Label"/> is shown.</summary>
public sealed record Choice(string Value, string Label);

/// <summary>Says on an option (a property of the options class) that it is picked from a list, not typed: the dialog for adding a device offers
/// a drop-down with a refresh button. <paramref name="source"/> is a list LabOrchestra makes (<c>"serial_ports"</c>, <c>"ip_addresses"</c>, <c>"devices"</c>,
/// <c>"devices:&lt;profile&gt;"</c>; <see cref="SerialPortAttribute"/>, <see cref="IpAddressAttribute"/> and <see cref="DeviceRefAttribute"/> are the ready-made forms), or the name
/// of a public static method of the driver class that returns <c>IEnumerable&lt;Choice&gt;</c>, such as the units that are connected:
/// <c>[Choices(nameof(MyDriver.FindUnits))]</c>. The method is looked up on the driver that uses the options, so drivers that share an options
/// class each bring their own. It is called when the dialog asks (the device need not run); throwing an exception shows its message.</summary>
[AttributeUsage(AttributeTargets.Property)]
public class ChoicesAttribute(string source) : Attribute
{
	public string Source { get; } = source;
	/// <summary>Options the list depends on (as C#: <c>nameof(Options.Producer)</c>), e.g. the cameras of the chosen producer. The method then takes
	/// <c>IReadOnlyDictionary&lt;string, string&gt;</c>: the options as typed so far, by their snake_case names (an option not typed is missing), and the
	/// dialog looks again when one of them changes.</summary>
	public string[] DependsOn { get; init; } = [];
}

/// <summary>An option holding a serial port (<c>COM3</c>, <c>/dev/ttyUSB0</c>): the dialog offers the serial ports of the server's computer.</summary>
[AttributeUsage(AttributeTargets.Property)]
public sealed class SerialPortAttribute() : ChoicesAttribute("serial_ports");

/// <summary>An option holding the network address of an instrument (<c>192.168.50.20</c>): the dialog offers the instruments that LabOrchestra's DHCP
/// server for instruments gives an address to, by their names, and the address can be typed as well. The driver gets the text as typed.</summary>
[AttributeUsage(AttributeTargets.Property)]
public sealed class IpAddressAttribute() : ChoicesAttribute("ip_addresses");

/// <summary>An option holding the id of another device of this server: the dialog offers the devices with <paramref name="profile"/>
/// (<c>[DeviceRef(Profiles.Camera)]</c>, or a profile of the lab's own by its name), or every device without one.</summary>
[AttributeUsage(AttributeTargets.Property)]
public sealed class DeviceRefAttribute(string? profile = null) : ChoicesAttribute(profile is null ? "devices" : "devices:" + profile)
{
	public string? Profile { get; } = profile;
}

/// <summary>The older form of <see cref="ChoicesAttribute"/>, on the driver class: <paramref name="method"/> is a public static method of the
/// driver class that returns <c>IEnumerable&lt;Choice&gt;</c>. Still read; put <c>[Choices(nameof(Driver.Method))]</c> on the option instead.</summary>
[Obsolete("Put [Choices(nameof(MyDriver.FindUnits))] on the option's property instead (SerialPort and DeviceRef for the lists LabOrchestra makes)")]
[AttributeUsage(AttributeTargets.Class, AllowMultiple = true, Inherited = false)]
public sealed class OptionChoicesAttribute(string option, string method) : Attribute
{
	/// <summary>The option (a property of the options class, as in C#: <c>nameof(Options.Serial)</c>).</summary>
	public string Option { get; } = option;
	public string Method { get; } = method;
	/// <summary>Options the list depends on (as C#: <c>nameof(Options.Producer)</c>), e.g. the cameras of the chosen producer. The method then takes
	/// <c>IReadOnlyDictionary&lt;string, string&gt;</c>: the options as typed so far, by their snake_case names (an option not typed is missing), and the
	/// dialog looks again when one of them changes.</summary>
	public string[] DependsOn { get; init; } = [];
}

/// <summary>The unit of a numeric state property, fixed by the profile (the driver converts): "Hz", "mV", "mbar".</summary>
[AttributeUsage(AttributeTargets.Property)]
public sealed class UnitAttribute(string symbol) : Attribute
{
	public string Symbol { get; } = symbol;
}

/// <summary>Makes a public method callable from the dashboard, scripts and other devices (as snake_case: SetFftLength -> set_fft_length).
/// An action whose first parameter is <c>channel</c> addresses one entry of the <c>channels</c> list of its owner: the device's top-level
/// <c>channels</c>, or for an action of a <see cref="Part"/> the <c>channels</c> under the part's mount.</summary>
[AttributeUsage(AttributeTargets.Method)]
public sealed class ActionAttribute : Attribute { }

/// <summary>
/// A further profile of a device, in a class of its own. A device keeps its main profile on its own class (<c>[Profile]</c>); each further
/// profile goes into a part: a class derived from <see cref="Part{TDevice, TState}"/> with its own <c>[Profile]</c>, <c>[Action]</c> methods
/// and state, offered by the device as a public read-only property. The property's name in snake_case is the <b>mount</b>: the part's state
/// appears at the mount in the device's state (an oscilloscope's <c>Generator</c> part has its state at <c>generator</c>, its channels at
/// <c>generator.channels</c>), its units are written with that prefix, its settings are saved under the mount, and its actions are called
/// <c>mount.action</c> (<c>generator.set_frequency</c>); an action of the part that takes a <c>channel</c> addresses <c>mount.channels</c>.
/// </summary>
public abstract class Part
{
	private protected Part() { } // derive from Part<TDevice, TState>

	/// <summary>The part's state (the server reads it under the device's <see cref="Device.StateLock"/>).</summary>
	internal abstract object StateObject { get; }

	/// <summary>As <see cref="Device.SaveSettings"/>, for the part: saved under its mount, null for none.</summary>
	public virtual object? SaveSettings() => null;

	/// <summary>As <see cref="Device.LoadSettings"/>, for the part: what <see cref="SaveSettings"/> returned earlier (called after the device's).</summary>
	public virtual void LoadSettings(System.Text.Json.JsonElement saved) { }
}

/// <summary>A part of a device of type <typeparamref name="TDevice"/> with its own state <typeparamref name="TState"/> (see <see cref="Part"/>).
/// Write it as a nested class of the device: then it may use the device's protected members (<c>Device.Log</c>, the hardware), and the device
/// changes the part's state with <c>Generator.Update(...)</c> as its own with <c>Update(...)</c>. Both lock the same <see cref="Device.StateLock"/>.</summary>
/// <example><code>
/// public sealed class Outputs { public List&lt;Output&gt; Channels { get; set; } = []; }
///
/// [Driver("my_scope"), Profile("oscilloscope", 1)]
/// public sealed class MyScope : Device&lt;Options, ScopeState&gt;
/// {
///     public SignalGenerator Generator { get; }                    // mounted at "generator"
///     public MyScope() => Generator = new(this);
///
///     [Profile("frequency_generator", 1)]
///     public sealed class SignalGenerator(MyScope device) : Part&lt;MyScope, Outputs&gt;(device)
///     {
///         [Action]                                                 // generator.set_frequency, channel of generator.channels
///         public void SetFrequency(int channel, double frequency) =&gt; Update(s =&gt; s.Channels[channel].Frequency = frequency);
///     }
/// }
/// </code></example>
public abstract class Part<TDevice, TState>(TDevice device) : Part where TDevice : Device where TState : class, new()
{
	/// <summary>The device this part belongs to.</summary>
	protected TDevice Device { get; } = device;

	/// <summary>The part's state; change it with <see cref="Update"/> (also from the device: <c>Generator.Update(s => ...)</c>), read it with
	/// <see cref="Read"/>, both under the device's lock.</summary>
	protected TState State { get; } = new();

	internal sealed override object StateObject => State;

	/// <summary>Change the part's state (under the device's lock) and publish the change.</summary>
	public void Update(Action<TState> change)
	{
		lock (Device.StateLock) change(State);
		Device.RaiseChanged();
	}

	public T Read<T>(Func<TState, T> read)
	{
		lock (Device.StateLock) return read(State);
	}
}

/// <summary>
/// A device that runs inside the server (for speed: an oscilloscope cannot afford a process boundary). It behaves like every other
/// device: options from devices.json, a state that is published when it changes, actions, logs, restart when it fails.
/// </summary>
public abstract class Device
{
	private protected Device() { } // derive from Device<TOptions, TState>

	/// <summary>The id of the device in devices.json (set by the server).</summary>
	public string Id { get; private set; } = "";
	public ILogger Log { get; private set; } = NullLogger.Instance;
	/// <summary>Held while the state is read or changed; use <see cref="Device{TOptions,TState}.Update"/>.</summary>
	public object StateLock { get; } = new();

	internal abstract object OptionsObject { get; }
	internal abstract object StateObject { get; }
	internal abstract void SetOptions(object options);

	/// <summary>Raised when the state changed; the server collects and publishes it.</summary>
	internal event Action? StateChanged;

	/// <summary>Raised by <see cref="Offline"/> (the reason) and <see cref="Online"/> (null).</summary>
	internal event Action<string?>? ConnectionChanged;

	/// <summary>Says that the instrument cannot be reached (cable, power, network) while the device itself keeps running: it is shown as offline with
	/// the reason, its last values stay, and actions are refused with the reason. Call <see cref="Online"/> when the instrument answers again.
	/// Throwing a <see cref="ConnectionLostException"/>, a <see cref="TimeoutException"/>, an <see cref="System.IO.IOException"/> or a
	/// <see cref="System.Net.Sockets.SocketException"/> from <see cref="ConnectAsync"/> or <see cref="RunAsync"/> does the same and the server then calls
	/// <see cref="CloseAsync"/> and <see cref="ConnectAsync"/> again with increasing pauses; use these for a lost link.</summary>
	protected void Offline(string reason)
	{
		var text = string.IsNullOrEmpty(reason) ? "offline" : reason;
		if (_offlineReason == text) return; // said before: no new report
		_offlineReason = text;
		ConnectionChanged?.Invoke(text);
	}

	private volatile string? _offlineReason;

	/// <summary>The instrument answers again (after <see cref="Offline"/>).</summary>
	protected void Online()
	{
		if (_offlineReason is null) return;
		_offlineReason = null;
		ConnectionChanged?.Invoke(null);
	}

	/// <summary>Streams of this device (frames for displays); see <see cref="IStreamSource"/>.</summary>
	public StreamRegistry Streams { get; } = new();

	/// <summary>Used by the server before the device is started.</summary>
	internal void Attach(string id, ILogger log)
	{
		Id = id;
		Log = log;
	}

	/// <summary>Open hardware. Throw to say why the device cannot start.</summary>
	public virtual Task ConnectAsync(CancellationToken cancel) => Task.CompletedTask;

	/// <summary>The long-running loop; returns when cancelled. An exception means the device failed and is restarted.</summary>
	public virtual Task RunAsync(CancellationToken cancel) => Task.CompletedTask;

	/// <summary>The settings made while the device runs that should survive a restart (of the device, the server or the computer), as an object
	/// that serializes to a JSON object (snake_case), or null for none. Asked after state changes; saved by the server when the result differs.
	/// Leave out what must not come back by itself, such as an output that is switched on.</summary>
	public virtual object? SaveSettings() => null;

	/// <summary>Applies what <see cref="SaveSettings"/> returned earlier, after <see cref="ConnectAsync"/> and before <see cref="RunAsync"/>.
	/// The values come from a file: check them like any input. A failure is logged and the device goes on.</summary>
	public virtual void LoadSettings(System.Text.Json.JsonElement saved) { }

	/// <summary>Release hardware after RunAsync ended.</summary>
	public virtual Task CloseAsync() => Task.CompletedTask;

	/// <summary>Called when a recording starts / stops (see <see cref="IRecordingSession"/>): write the data of the device that belongs in it.</summary>
	public virtual Task OnRecordingStartAsync(IRecordingSession session) => Task.CompletedTask;
	public virtual Task OnRecordingStopAsync(IRecordingSession session) => Task.CompletedTask;

	protected void NotifyChanged() => StateChanged?.Invoke();

	internal void RaiseChanged() => NotifyChanged();

	/// <summary>Finds another device of this server by its id (set by the server; null for one that is not up).</summary>
	internal Func<string, Device?>? FindDevice { get; set; }

	/// <summary>Raised when something the device started outside <see cref="RunAsync"/> failed (an analysis attached to a camera): the server fails the
	/// device as if <see cref="RunAsync"/> had thrown.</summary>
	internal event Action<Exception>? Faulted;

	internal void Fail(Exception e) => Faulted?.Invoke(e);

	private readonly List<Imaging.CameraLink> _links = [];

	/// <summary>A link to a camera of this server, by its device id (usually an option with <c>[DeviceRef(Profiles.Camera)]</c>): start it, wait for it
	/// to stop, and attach analyses to its frames (<see cref="Imaging.CameraLink.Attach"/>). Everything attached through it ends when this device stops.</summary>
	protected Imaging.CameraLink LinkCamera(string deviceId)
	{
		var link = new Imaging.CameraLink(this, deviceId);
		lock (_links) _links.Add(link);
		return link;
	}

	/// <summary>The device stops: every attachment of its camera links ends (called by the server before <see cref="CloseAsync"/>).</summary>
	internal void EndLinks()
	{
		List<Imaging.CameraLink> links;
		lock (_links) { links = [.. _links]; _links.Clear(); }
		foreach (var link in links) link.End();
	}
}

/// <summary>The instrument cannot be reached. Throw it from <see cref="Device.ConnectAsync"/>, <see cref="Device.RunAsync"/> or an action when the
/// link is gone: the device is then offline (not in error) and the server reconnects it by itself.</summary>
public sealed class ConnectionLostException(string message, Exception? inner = null) : Exception(message, inner);

/// <summary>Options are the public properties of <typeparamref name="TOptions"/> (a <c>required</c> property is a required option),
/// the state is the public properties of <typeparamref name="TState"/>. Names are snake_case on the wire.</summary>
public abstract class Device<TOptions, TState> : Device where TOptions : class, new() where TState : class, new()
{
	/// <summary>The options from devices.json, set before <see cref="Device.ConnectAsync"/>.</summary>
	protected TOptions Options { get; private set; } = new();
	/// <summary>The state; change it with <see cref="Update"/>, read it with <see cref="Read"/> (both under the lock), so that every change is
	/// published and nothing is read half-changed.</summary>
	protected TState State { get; } = new();

	internal override object OptionsObject => Options;
	internal override object StateObject => State;
	internal override void SetOptions(object options) => Options = (TOptions)options;

	/// <summary>Change the state (under the lock) and publish the change.</summary>
	protected void Update(Action<TState> change)
	{
		lock (StateLock) change(State);
		NotifyChanged();
	}

	protected T Read<T>(Func<TState, T> read)
	{
		lock (StateLock) return read(State);
	}
}
