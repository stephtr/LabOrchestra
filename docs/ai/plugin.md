---
description: Write a C# plugin: a driver that runs inside the server (for high data rates or vendor SDKs in .NET); build, hot reload, settings, units, profiles.
---
# Write a C# plugin

Write the device in **Python** (skill `laborchestra-device`) unless it needs a vendor SDK that is only available for .NET, or a data rate that cannot cross a process boundary (an oscilloscope, a camera). A C# device runs **inside the server** and looks like any other device: options, state, actions, logs, restarts with backoff.

## Create the project (needs the passphrase, not an MCP token)

On the server's computer, run it yourself in the workspace folder, with the server running: it finds the server and its passphrase. From another computer it needs `--url` and `--token <passphrase>`; an MCP token is refused (403), so if that is all you have, ask the person to run:

```sh
laborchestra new plugin CryoController      # --url http://127.0.0.1:5095 --token <passphrase> if it cannot find the server
```

It makes `plugin_src/CryoController/` (`CryoController.csproj`, `CryoControllerDevice.cs`, `README.md`) with a simulated starting point. Then, in that folder:

```sh
dotnet build          # needs the .NET SDK; the first build needs internet (the NuGet package LabOrchestra.Sdk)
```

The DLL lands in `<workspace>/plugins/`, which the server watches: the driver appears **without restarting the server**. Register a device in `devices.json` with `driver` (not `file`; create the file if the workspace has none, it is read within seconds):

```json
{"devices": {"cryo": {"driver": "simulated_cryo_controller", "config": {"time_constant_s": 2}}}}
```

With `"plugin_reload": true` in the server's `config.json` (the person sets it; it is in the app's settings folder, see the server settings of the documentation) a rebuilt plugin **replaces** the old one while the server runs: its devices stop, the new code loads, they start again (5 to 10 s). Without it, restart the server. A running recording holds a replacement back.

## The device

```csharp
using System.Text.Json;
using LabOrchestra.Sdk;

namespace CryoControllerPlugin;

public sealed class Options                                   // devices.json "config" and the form; names are snake_case on the wire
{
	/// <summary>Time constant of the simulated relaxation, seconds.</summary>
	public double TimeConstantS { get; set; } = 5;              // has a default: optional. `required` makes it required.
}

public sealed class Channel
{
	[Unit("K")] public double? Temperature { get; set; }        // null = no valid reading (never 0)
	[Unit("K")] public double Setpoint { get; set; } = 300;
	public bool HeaterOn { get; set; }
}

public sealed class State                                     // everything public here is shown live and recorded on change
{
	public bool Simulated { get; set; } = true;
	public List<Channel> Channels { get; set; } = new() { new(), new() };   // a list of objects is `channels`, names are added by the host
	public bool RampActive { get; set; }
}

[Driver("simulated_cryo_controller", Description = "Two-channel temperature controller")]
public sealed class SimulatedCryoController : Device<Options, State>
{
	readonly object _rampLock = new();
	CancellationTokenSource? _ramp;

	public override Task ConnectAsync(CancellationToken cancel)   // open the hardware; an exception is the device's error and it is tried again
		=> Task.CompletedTask;

	/// <summary>Sets the target temperature of a channel in kelvin (2 to 320).</summary>   // this text is the action's description
	[Action]                                                       // SetSetpoint becomes set_setpoint
	public void SetSetpoint(int channel, double kelvin)
	{
		if (channel is < 0 or > 1) throw new ArgumentOutOfRangeException(nameof(channel), $"channel must be 0 or 1, got {channel}");
		if (kelvin is < 2 or > 320) throw new ArgumentOutOfRangeException(nameof(kelvin), $"{kelvin} K is outside the allowed range of 2 K to 320 K");
		Update(s => s.Channels[channel].Setpoint = kelvin);       // changes the state under the lock and publishes it
	}

	/// <summary>Moves the setpoint at a rate; returns when done. StopRamp interrupts it.</summary>
	[Action]
	public async Task Ramp(int channel, double target, double rateKPerMin)   // a Task action is fine; actions run in parallel
	{
		var cts = new CancellationTokenSource();
		lock (_rampLock) { _ramp?.Cancel(); _ramp = cts; }
		Update(s => s.RampActive = true);
		try
		{
			while (State.Channels[channel].Setpoint != target)
			{
				await Task.Delay(100, cts.Token);
				var next = Math.Clamp(target, State.Channels[channel].Setpoint - rateKPerMin / 600, State.Channels[channel].Setpoint + rateKPerMin / 600);
				Update(s => s.Channels[channel].Setpoint = next);
			}
		}
		catch (OperationCanceledException) when (cts.IsCancellationRequested)
		{
			throw new InvalidOperationException($"ramp of channel {channel} was stopped before it reached {target} K");   // the caller gets this
		}
		finally { lock (_rampLock) { if (_ramp == cts) _ramp = null; } Update(s => s.RampActive = false); }
	}

	/// <summary>Stops a running ramp; the setpoint stays where it is.</summary>
	[Action]
	public void StopRamp() { lock (_rampLock) { _ramp?.Cancel(); } }

	public override async Task RunAsync(CancellationToken cancel)   // the loop: read the instrument, put results into the state
	{
		try
		{
			while (true)
			{
				await Task.Delay(100, cancel);
				Update(s => { foreach (var c in s.Channels) c.Temperature = c.Setpoint; });   // simulated: reaches the setpoint at once
			}
		}
		catch (OperationCanceledException) { }                      // cancel = the device is asked to stop: end quietly
	}

	// what must survive a restart of the device, the server or the computer; never an output that is switched on
	public override object? SaveSettings() => new { setpoints = State.Channels.Select(c => c.Setpoint).ToArray() };

	public override void LoadSettings(JsonElement saved)           // after ConnectAsync, before RunAsync; check it like any input
	{
		if (!saved.TryGetProperty("setpoints", out var list) || list.ValueKind != JsonValueKind.Array) return;
		var i = 0;
		foreach (var v in list.EnumerateArray())
			if (i < State.Channels.Count && v.TryGetDouble(out var k) && k is >= 2 and <= 320) { var j = i++; Update(s => s.Channels[j].Setpoint = k); } else i++;
	}

	public override Task CloseAsync() => Task.CompletedTask;       // release the hardware after RunAsync ended
}
```

## What the framework does for you

- **Names:** C# stays PascalCase; on the wire everything is `snake_case` (`TimeConstantS` becomes `time_constant_s`, `SetSetpoint` becomes `set_setpoint`). Keep the acronym rule: `Fft`, not `FFT`. The keys of a dictionary are data and stay as they are (`"CH1"` stays `"CH1"`).
- **Actions** are public methods with `[Action]`; `Task` and `void` and returning a value work; parameters with defaults are optional. **They run in parallel** (a long move and a `stop` at the same time): guard the hardware with your own lock, and make a long action interruptible as above. A thrown exception reaches the caller with its message under its Python name, so that a script's `except` works the same for C# and Python devices: `ArgumentException` (and subclasses) and `FormatException` are `ValueError`, `TimeoutException` `TimeoutError`, `IOException` `OSError`, `SocketException` and `ConnectionLostException` `ConnectionError`, `OperationCanceledException` `InterruptedError` (a stopped move), `KeyNotFoundException` `KeyError`, `NotSupportedException` `NotImplementedError`, anything else `RuntimeError` (with its .NET name in the message). An `ArgumentException` thrown by the action's own code is a refusal (INFO, no traceback); thrown deeper down (a bug, a library) it is logged as a warning with a traceback like other failures (tracebacks show file name and line only). Wrong arguments (count, type) are a `TypeError` before the action runs. A `TimeoutException`, `IOException` or `ConnectionLostException` from an action of a device without its own `RunAsync` makes the device offline and the server connects it again (one with `RunAsync` finds out there). Say what is wrong and what is allowed. When an action returns, its effects are in the state the caller sees (use `Update`).
- **Doc comments:** a `/// <summary>` on an action or on the class is shown as its description when the project writes the XML file (the scaffold's `.csproj` does: `GenerateDocumentationFile`).
- **State:** public properties, for current values only (the driver changes it with `Update(s => ...)` and reads it with `Read(s => ...)`, both under the lock; `State` and `Options` are for the driver only, `protected`): settings and readings, a few dozen numbers. Every change goes to every open dashboard, into recordings and the event log. A waveform, an image or a spectrum that comes again and again is never state: it is a **stream** (below). `double?` is fine and means "no reading" (`null`, never 0). Units come from `[Unit("K")]`. Do not write a name or label into a channel: the host adds both (`label` from `channel_names` in `devices.json`, `name` made from it). An action whose first parameter is `channel` addresses the `channels` list of its owner: the device's top-level `channels`, or for an action of a part (below) the part's `<mount>.channels`.
- **Numbers in messages** use the machine's culture (`$"{x:F2}"` prints `20,00` on a German computer): write `x.ToString("F2", CultureInfo.InvariantCulture)` (`using System.Globalization;`) for what a caller or a log reader should see the same everywhere.
- **Errors:** an exception in `ConnectAsync` or `RunAsync` is logged with its traceback, shown as the device's error, and the device restarts with growing pauses (`get_problems`, `get_logs source=device:<id>`). A lost link (`IOException`, `TimeoutException`, `SocketException`, `HttpRequestException`, `ConnectionLostException`) makes it `offline` instead (see below); let it throw. Use `Log` (an `ILogger`) for messages.
- **Profiles:** `[Profile("positioner", 1)]` on the class says that the state and the actions follow that profile (skill `laborchestra-profiles` lists each profile's fields and actions; it is written for Python, the same names apply). The server checks it, as it does for Python devices: a state that does not fit is logged as an **error** (`The state does not fit the profile (positioner: channels[0].unit is missing)`, visible in `get_problems` and `get_logs`), the device keeps running. Types: `float` is `double` (or `double?` where the profile allows `None`), `int` is `int`, `str` and `Literal[...]` are `string` (one of the listed values), a list of objects is `List<YourClass>`, `bool` is `bool`; property names are the field names in PascalCase (`ActualPosition`). Every field of the profile must be there; extra fields and actions are fine; an optional action (like `stop`) may be left out, but if you have it, its parameters must be called as in the profile. **Units are fixed by the profile**, you convert: a linear stage reports `unit = "um"` and micrometres even if the instrument speaks millimetres; a rotation stage degrees. Rules that need code (a `unit` that must fit the stage's `type`) are not checked in C#, the Python check knows them. The host fills in `Name` of each channel; do not set it.

```csharp
using LabOrchestra.Sdk;

namespace StagePlugin;

public sealed class Options { }
public sealed class Axis                                    // one entry of `channels` of the Positioner profile
{
	public string Type { get; set; } = "linear";              // rotation, linear, discrete (slider, turret) or unknown
	public string Unit { get; set; } = "um";                  // for a linear stage: um (convert from millimetres yourself)
	public double? TargetPosition { get; set; }
	public double? ActualPosition { get; set; }               // null while unknown, with a Status that says why
	public string Status { get; set; } = "ok";                // "ok", or why the position is not known
}
public sealed class State { public List<Axis> Channels { get; set; } = new() { new(), new() }; }

[Driver("simulated_stage")]
[Profile("positioner", 1)]
public sealed class SimulatedStage : Device<Options, State>
{
	/// <summary>Moves a channel to a position in micrometres and returns when it is there.</summary>
	[Action]
	public void SetPosition(int channel, double position) => Update(s => s.Channels[channel].TargetPosition = position);

	/// <summary>Stops a move (optional in the profile; the parameter must be called channel).</summary>
	[Action]
	public void Stop(int? channel = null) { }                 // an optional parameter is `int? x = null`
}
```

- **A lost instrument is offline, not an error.** Throw `ConnectionLostException` (from `LabOrchestra.Sdk`), `TimeoutException`, `IOException`, `SocketException` or `HttpRequestException` from `ConnectAsync` or `RunAsync` when the link is gone (from an action it only reaches the caller: call `Offline(reason)` there if the link is gone) (also when the instrument is off at start): the status is `offline` with the reason (`list_devices`, `get_state` has `device_status`), the last values stay, actions are refused with "Device 'x' is offline: <reason>…", and the server calls `CloseAsync` and `ConnectAsync` again with growing pauses (0.25 s up to 30 s) and then `RunAsync`. It is logged as a warning, not an error. Anything else you throw (a wrong reply, a bug) is an `error` of the driver. `Offline("reason")` and `Online()` do the same without leaving `RunAsync` (the device keeps running, you call `Online()` when the instrument answers). Profile fields stay non-null: do not invent `null` for a lost link. A reconnect runs `ConnectAsync` again, with a **new instance** of your class (fields and `State` start from their defaults, unlike `Offline()`/`Online()`), so **never switch an output on in `ConnectAsync`**; read what the instrument has, switch an output **off** if the person asked for safety, and report what is there.
- **Help text of an option:** the `<summary>` XML comment on the option's property (the template writes the documentation file) is shown under the field in the device dialog; one short line, written for the person filling in the form.
- **Options picked from a list:** an attribute on the option's property in the options class. `[SerialPort]` offers the serial ports of the computer, `[IpAddress]` the instruments that LabOrchestra's DHCP server gives an address to (any address can be typed too), `[DeviceRef(Profiles.Camera)]` the ids of the lab's devices with that profile (`Profiles` has a constant per profile of LabOrchestra; a profile of your own is its name as a string, `[DeviceRef("my_profile")]`; `[DeviceRef]` alone: any device). For the connected units put `[Choices(nameof(MyDriver.FindUnits))]` on the property and write `public static IEnumerable<Choice> FindUnits()` on the driver class (value and label of each unit; throw an exception whose message says what to install when the vendor library is missing). The dialog for adding the device then shows a drop-down with a Refresh button; an empty choice means the option's default (the first unit). The list is asked for while the device is not running, so units that a running device has open are not in it. A list that depends on another option (the cameras of the chosen producer) names it: `[Choices(nameof(MyDriver.FindDevices), DependsOn = [nameof(Producer)])]` on the property, with `public static IEnumerable<Choice> FindDevices(IReadOnlyDictionary<string, string> options)` (the options typed so far, by snake_case name); the dialog looks again when that option changes. When the list is empty, or with "Other (type it)…", the value can be typed. The older `[OptionChoices(option, method)]` on the driver class still works but is obsolete.
- **Settings:** `SaveSettings`/`LoadSettings` as above (JSON, snake_case); there is no `persist` list in C#. `LoadSettings` runs **after** `ConnectAsync` and before `RunAsync`: if the instrument must get the saved values, send them to it there (the state read in `ConnectAsync` shows the old ones until you do). A simulated instrument must be a `static` object (or live outside the device class) if it is to keep its values across a restart of the device, as a real instrument does.
- **An oscilloscope or a camera:** derive from `OscilloscopeBase<TOptions>` (`LabOrchestra.Sdk.Oscilloscopes`) or `CameraBase<TOptions>` (`LabOrchestra.Sdk.Imaging`) instead of `Device`: they bring the FFT, the display and image streams, recording, processing and all the controls, and a driver only opens the hardware and delivers samples (`AcquireAsync(AcquisitionSink sink, ...)`: `sink.Begin(1 / sampleRate)`, then `sink.Write(channel, samples)`) or frames (`AcquireAsync(FrameSink sink, ...)`: `sink.Rent()`, fill, `sink.Publish(frame)`). The FFT is the server's pffft (nothing to ship). A state of your own with more fields: derive it from `OscilloscopeState` / `CameraState` and the driver from `OscilloscopeBase<TOptions, TState>` / `CameraBase<TOptions, TState>`. Both have the switch `record_data` (action `set_record_data`) that leaves the device's data out of recordings; a driver that writes its own files in `OnRecordingStartAsync` should offer the same.

A generator (`FrequencyGenerator`, one output) needs the same shape: `Channels` with `Frequency` (Hz), `Power` (dBm), `IsOn`, and actions `SetFrequency(int channel, double frequency)`, `SetPower(int channel, double power)`, `SetOn(int channel, bool isOn)`. `Name` may be left out (the host adds it), `[Unit("Hz")]` is optional for the check but gives the dashboard its units.

```csharp
using LabOrchestra.Sdk;

namespace GeneratorPlugin;

public sealed class Options { public double PollS { get; set; } = 1; }
public sealed class Output { [Unit("Hz")] public double Frequency { get; set; } [Unit("dBm")] public double Power { get; set; } public bool IsOn { get; set; } }
public sealed class State { public List<Output> Channels { get; set; } = new() { new() }; }

[Driver("simulated_generator")]
[Profile("frequency_generator", 1)]
public sealed class SimulatedGenerator : Device<Options, State>
{
	[Action] public void SetFrequency(int channel, double frequency) => Update(s => s.Channels[channel].Frequency = frequency);
	[Action] public void SetPower(int channel, double power) => Update(s => s.Channels[channel].Power = power);
	[Action] public void SetOn(int channel, bool isOn) => Update(s => s.Channels[channel].IsOn = isOn);
}
```

- **Parts.** A class may say several `[Profile]`s when their channels, if they have any, are the same channels (each channel fits both profiles). A profile of other channels (a DAQ's outputs next to its inputs, an oscilloscope's signal generator next to its inputs) goes into a **part**, and the device class keeps its main profile: a nested class derived from `Part<TDevice, TState>` with its own `[Profile]`, `[Action]` methods and state, offered as a public read-only property of the device. The property's name in snake_case is the **mount**: the part's state appears there in the device's state (its units get the prefix; the device's own state must not have a property of that name), its settings are saved under it (`SaveSettings`/`LoadSettings` on the part, as on a device), and its actions are called `<mount>.<action>` on the wire (`outputs.set_voltage`, in scripts `lab.daq.outputs[0].set_voltage(1.5)`). The part changes its state with `Update(...)` and reads it with `Read(...)`; the device does the same through the property (`Outputs.Update(...)`); both take the device's lock. Inside the part, `Device` is the device (`Device.Log`, the hardware). An oscilloscope gets its generator from the SDK: `public SignalGenerator Generator { get; }`, `Generator = new(this)` in the constructor, and `EnableGenerator(...)` when it connects.

```csharp
using LabOrchestra.Sdk;

namespace DaqPlugin;

public sealed class Options { }
public sealed class Input { [Unit("V")] public double? Voltage { get; set; } public string Status { get; set; } = "ok"; }
public sealed class Output { [Unit("V")] public double TargetVoltage { get; set; } }
public sealed class OutputState { public List<Output> Channels { get; set; } = new() { new(), new() }; }
public sealed class State { public List<Input> Channels { get; set; } = new() { new(), new(), new(), new() }; }   // the inputs: the device's own profile

[Driver("simulated_daq")]
[Profile("analog_input", 1)]
public sealed class SimulatedDaq : Device<Options, State>
{
	/// <summary>The voltage outputs (mounted at outputs).</summary>
	public AnalogOutputs Outputs { get; }

	public SimulatedDaq() => Outputs = new(this);

	[Profile("analog_output", 1)]
	public sealed class AnalogOutputs(SimulatedDaq device) : Part<SimulatedDaq, OutputState>(device)   // its state appears at "outputs"
	{
		/// <summary>Sets an output in volts (outputs.set_voltage; the channel counts in outputs.channels).</summary>
		[Action]
		public void SetVoltage(int channel, double voltage) => Update(s => s.Channels[channel].TargetVoltage = voltage);
	}
}
```

## Streams: data that comes fast or in bulk

Spectra, traces, images or anything else that arrives many times a second goes through a **stream**, never through the state. The server asks your device for a frame **per client, when that client can take one**, so a slow browser or script gets fewer frames of the same freshness instead of a growing queue; nothing is sent while nobody watches. Register an `IStreamSource` under a snake_case name in `ConnectAsync` (`Streams.Register("spectrum", source)`): `LatestSequence` is the number of the newest frame (cheap, it is read often), `Render(parameters, afterSequence)` returns a `StreamFrame(sequence, meta, data)` or `null` when there is nothing newer than `afterSequence`. `Render` runs on the server's threads at the same time as `RunAsync`: replace the newest data as a whole (a new array) instead of changing it in place. `parameters` are what the client asked for (a range, a size): render only that, so that a browser never gets more than it shows. Read them with `parameters.Number("x_min", 0)`, `.Integer(...)`, `.Text(...)`, `.Flag(...)`, `.Numbers(...)`: a number may arrive as any integer or floating-point type (0 comes as a byte), so never cast `parameters.Values[...]`. Say in the meta what the data is, as an array in an action's result does: `dtype` (numpy's element type: `"<f4"` float32, `"|u1"` bytes, `"<u2"` unsigned 16 bit; little endian) and `shape` (the length of each axis, the last one fastest; a list of ints); a frame without them counts as float32 in one row. A widget's `useStream(...).data` is a typed array of that `dtype` (a `Float32Array` for `<f4`). Names in the meta are snake_case like everything on the wire (the server logs a name that is not, once). A stream is not recorded: to keep every frame, write files in `OnRecordingStartAsync(session)` (`session.CreateFile("<device>_spectra.npy")` with `NpyWriter<float>`, closed in `OnRecordingStopAsync`; offer `record_data` as the oscilloscope does) and ask the person whether that is wanted.

```csharp
using LabOrchestra.Sdk;

namespace SpectrometerPlugin;

public sealed class Options { public int Points { get; set; } = 2048; }
public sealed class State { public double IntegrationMs { get; set; } = 10; }

[Driver("simulated_spectrometer")]
public sealed class Spectrometer : Device<Options, State>
{
	private float[] _latest = [];   // the newest spectrum, replaced as a whole
	private long _sequence;

	private sealed class Source(Spectrometer owner) : IStreamSource
	{
		public long LatestSequence => Interlocked.Read(ref owner._sequence);

		public StreamFrame? Render(StreamParameters parameters, long afterSequence)
		{
			var sequence = LatestSequence;
			if (sequence <= afterSequence) return null;                    // nothing newer for this client
			var spectrum = Volatile.Read(ref owner._latest);
			var step = (int)Math.Max(1, parameters.Integer("step", 1));    // what this client asked for: every step-th point
			var shown = spectrum.Where((_, i) => i % step == 0).ToArray();
			var data = new byte[shown.Length * sizeof(float)];
			Buffer.BlockCopy(shown, 0, data, 0, data.Length);             // float32 (little endian): a Float32Array in a widget
			return new StreamFrame(sequence, new() { ["dtype"] = "<f4", ["shape"] = new List<object?> { shown.Length } }, data);
		}
	}

	public override Task ConnectAsync(CancellationToken cancel)
	{
		Streams.Register("spectrum", new Source(this));
		return Task.CompletedTask;
	}

	public override async Task RunAsync(CancellationToken cancel)
	{
		try
		{
			while (!cancel.IsCancellationRequested)
			{
				await Task.Delay(TimeSpan.FromMilliseconds(Read(s => s.IntegrationMs)), cancel);
				var spectrum = new float[Options.Points];
				for (var i = 0; i < spectrum.Length; i++) spectrum[i] = Random.Shared.NextSingle();
				Volatile.Write(ref _latest, spectrum);
				Interlocked.Increment(ref _sequence);                      // the state is not touched: the data is the stream
			}
		}
		catch (OperationCanceledException) { }
	}

	/// <summary>The newest spectrum (for scripts: they ask for data, widgets watch the stream).</summary>
	[Action]
	public NdArray GetSpectrum() => NdArray.Of<float>(Volatile.Read(ref _latest));

	/// <summary>Sets the integration time in milliseconds.</summary>
	[Action]
	public void SetIntegration(double ms) => Update(s => s.IntegrationMs = ms);
}
```

A widget reads it with `const frame = useStream(device, 'spectrum', {})` (`frame?.data` is a `Float32Array`). Scripts do not subscribe to streams: give them an action that returns the newest data (`get_spectrum()` above; the oscilloscope's `get_fft`, the camera's `get_image`). Return arrays of numbers as `NdArray` (`NdArray.Of<float>(values)`, `NdArray.Of<ushort>(pixels, height, width)` for a shape; also as a value of a returned `Dictionary<string, object?>`): the bytes go as they are, and a Python script gets a numpy array of that shape. An array holds at most `NdArray.MaxBytes` (16 MB; a message carries 16 MiB): refuse a larger part with an `ArgumentException` that gives its size and says what to ask for instead. A `double[]` or a list is sent number by number.

## Analyses on a camera's frames

A device that works on every frame of a camera (a tracker, a contrast, a count) is a **C# device of its own** that links to the camera, not a camera driver and not a Python device (frames do not cross a process boundary). `LinkCamera(Options.Camera)` (the option with `[DeviceRef(Profiles.Camera)]`, the camera's device id; only cameras of the same server) gives a `CameraLink`: `IsRunning`, `StartAsync(cancel)` (starts the camera if it is stopped and returns when its frames arrive; waits up to 30 s for the camera device), `WaitStoppedAsync(cancel)` (returns when the camera was stopped, after your analyses have finished its frames; not for a restart with a new region or rate), and `Attach(format => new MyAnalysis(format))`, which returns an `Attachment` (dispose it to detach; everything attached ends when your device stops).

- **The factory is called for every run of the camera** (at its first frame, and again after a new region or frame rate) with a `FrameFormat(Width, Height, BitDepth, FrameRate, Region)`: `FrameRate` is the rate **set**, null when the camera runs freely (then there is no time base but the frames' `Timestamp`). The instance gets `Analyse(Frame frame)` for every frame (valid during the call only: copy what you keep; `frame.Sequence` has a gap for frames it did not get, `frame.Timestamp` is in seconds, the camera's own clock when `frame.CameraTime`), then `Complete()` after the last frame of the run, then `Dispose()` if it is `IDisposable`. `attachment.Renew()` makes a new instance between two frames.
- **Everything of an instance runs on one thread of its own**, never two calls at once: the factory, `Analyse`, `Render`, `Overlay`, `Complete`, `Dispose`. No locks needed inside it; share results with your device through fields it reads (`Interlocked`, `Volatile`) or `Update(...)`. **An exception there fails your device** (logged, restarted with backoff, as an exception in `RunAsync`); the camera goes on.
- **A slow analysis skips frames, the camera never waits:** each attachment has a queue of half the camera's buffer that drops the oldest frame when full. `attachment.Skipped`, `Backlog` (0 to 1) and `FrameRate` (measured over its frames) say how it keeps up; the camera's `pipeline` state lists it as a stage under its name.
- **The rate check:** when the frame rate measured over two seconds (by the camera's clock when it has one) differs from the rate set by more than 1 %, `attachment.RateProblem` says so and your device's log gets one warning: times computed as n / rate would be wrong. Use `frame.Timestamp` when that matters.
- **A stop waits for you** (2 s at most, the rest is skipped with a warning): the frames queued, then a last `Render`/`Overlay`, then `Complete()`, then `WaitStoppedAsync` returns. So a result handed over in `Complete` is there when your device sees the stop.
- **A view:** implement `IFrameView` (`View => new ViewInfo(title, unit, Symmetric)`, `bool Render(Span<float> into)`: the picture of the frame analysed last, `Width x Height` real values row by row, false while there is none). The camera lists it in its state `views` (name = your device id) and the image stream shows it with `view: "<your device id>"`, mapped to grey like the camera's own views (automatic levels, symmetric around zero with `Symmetric: true`; `depth: 16` gives the floats as `<f4`). `Render` is called only while a client watches, at most at its rate.
- **An overlay:** implement `IFrameOverlay` (`OverlayTitle`, `IReadOnlyList<Shape> Overlay()`: `Shape.Line`, `Ellipse`, `Rectangle`, `Crosshair`, `Text`, in pixels of the frame, `with { Tone = Tone.Warn }` for a colour (`Accent`, `Good`, `Warn`, `Bad`)). The camera lists it in `overlays`; a client asks for it with the image stream's `overlays: ["<your device id>"]` and gets the shapes in the meta, with the `sequence` of the frame they belong to.

```csharp
using LabOrchestra.Sdk;
using LabOrchestra.Sdk.Imaging;

namespace SpotTrackerPlugin;

public sealed class Options
{
	/// <summary>The camera whose frames are analysed.</summary>
	[DeviceRef(Profiles.Camera)] public string Camera { get; set; } = "";
}

public sealed class State
{
	public double X { get; set; }
	public double Y { get; set; }
	public long Skipped { get; set; }
	public string? RateProblem { get; set; }
}

[Driver("spot_tracker")]
public sealed class SpotTracker : Device<Options, State>
{
	private (double X, double Y) _spot;   // written by the analysis thread, read by RunAsync

	public override async Task RunAsync(CancellationToken cancel)
	{
		using var attachment = LinkCamera(Options.Camera).Attach(format => new Tracker(this));
		while (!cancel.IsCancellationRequested)
		{
			await Task.Delay(200, cancel);
			var spot = _spot;
			Update(s => (s.X, s.Y, s.Skipped, s.RateProblem) = (spot.X, spot.Y, attachment.Skipped, attachment.RateProblem));
		}
	}

	/// <summary>The centre of mass of the pixels above half the brightest, drawn as a cross.</summary>
	private sealed class Tracker(SpotTracker device) : IFrameOverlay
	{
		private double _x, _y;

		public string OverlayTitle => "Spot";

		public void Analyse(Frame frame)
		{
			var pixels = frame.Pixels;
			var top = 0;
			foreach (var p in pixels) if (p > top) top = p;
			double sum = 0, sx = 0, sy = 0;
			for (var i = 0; i < pixels.Length; i++)
				if (pixels[i] > top / 2) { sum += pixels[i]; sx += pixels[i] * (i % frame.Width); sy += pixels[i] * (i / frame.Width); }
			if (sum > 0) (_x, _y) = (sx / sum, sy / sum);
			device._spot = (_x, _y);
		}

		public IReadOnlyList<Shape> Overlay() => [Shape.Crosshair(_x + 0.5, _y + 0.5, 24)];
	}
}
```

The server's `demo_difference_view` (a view) and `demo_spot_marker` (an overlay) are complete examples.

### A value per frame as an oscilloscope: `CameraScopeBase`

When the analysis gives **one number per frame per channel** (a position, a brightness) and the lab wants its spectrum and its recording at the camera's rate, derive from `CameraScopeBase<TOptions>` (options derived from `CameraScopeOptions`, which has `Camera`, `MaxLost` and `ChannelNames`) instead of linking by hand. It is an oscilloscope (the built-in oscilloscope widget, spectra, recordings of the raw channels) whose sample rate is the camera's frame rate. You say three things:

- `ChannelUnits`: one unit per channel (`px`, `counts`, `1` for a plain number); their number is the number of channels. Give the channels their labels in the options' constructor (`ChannelNames = ["x", "y"]`).
- `Scale(channel, format)` (optional): the middle of the channel's axis and how far it reaches, in its unit, for frames of that format (a position: the middle of the region and half its size). Asked again for a new region or bit depth.
- `CreateSignal(format)`: an `IFrameSignal` whose `Measure(Frame frame, Span<float> values)` writes one value per channel for the frame; leave `NaN` where there is none (nothing found). It runs on the analysis thread, like `Analyse`. Give it an `OverlayTitle` and `Overlay()` to draw over the camera's picture.

What comes with it: **Start** starts the camera if it is stopped, **Stop** leaves it running, the camera stopping stops the scope. Missing frames (lost by the camera, or skipped because `Measure` was slower than the camera) are `NaN` samples, so every sample stays at its time; the spectrum and the trace hold the last value. It stops by itself, saying why in the state's `stop_reason` (shown by the widget) and a warning, when more than `MaxLost` of the frames within a second are missing, when it falls behind, when the frames do not come at the rate set, or when the rate changes during a recording. The camera needs a known rate: a fixed one, or the rate a free-running camera reports; otherwise Start is refused with the reason. `set_sample_rate` is refused (set the rate on the camera). Coupling means nothing here (always DC). Spectra start at 2048 points. While the device connects, `CreateSignal` and `Measure` run once on a blank 64 x 64 frame (its values are thrown away, an exception there only logged at DEBUG), so libraries load and code compiles before the camera's first frame: `Measure` must cope with a frame without a particle.

```csharp
using LabOrchestra.Sdk;
using LabOrchestra.Sdk.Imaging;

namespace BrightnessPlugin;

public sealed class BrightnessOptions : CameraScopeOptions
{
	public BrightnessOptions() => ChannelNames = ["mean"];
}

/// <summary>The mean brightness of every frame, as an oscilloscope.</summary>
[Driver("frame_brightness", Title = "Frame brightness", Category = "imaging")]
public sealed class FrameBrightness : CameraScopeBase<BrightnessOptions>
{
	protected override IReadOnlyList<string> ChannelUnits { get; } = ["counts"];

	protected override (double Offset, double Range) Scale(int channel, FrameFormat format)
	{
		var full = Math.Pow(2, format.BitDepth);
		return (full / 2, full / 2);
	}

	protected override IFrameSignal CreateSignal(FrameFormat format) => new Mean();

	private sealed class Mean : IFrameSignal
	{
		public void Measure(Frame frame, Span<float> values)
		{
			long sum = 0;
			foreach (var p in frame.Pixels) sum += p;
			values[0] = (float)sum / frame.Pixels.Length;
		}
	}
}
```

`particle_tracker` (plugin Tracking) is a complete example: a blob finder, actions that change its limits while it runs, an overlay.

## Libraries from NuGet

`dotnet add package <name>` in the project. The template sets `<EnableDynamicLoading>true</EnableDynamicLoading>`, so the build copies the package next to the plugin (native libraries under `runtimes/<platform>/native/`, found by the server through the plugin's `.deps.json`); a project without it builds and then fails at run time (`DllNotFoundException`, or a `TypeInitializationException` of the library). A package with native code needs its runtime package for the platform of the server (OpenCvSharp: `OpenCvSharp4.runtime.win`, `OpenCvSharp4.runtime.osx.arm64`, `OpenCvSharp4.official.runtime.linux-x64`). Native libraries stay loaded until the server ends.

## Check your work

`dotnet build` first (compile errors are yours to fix). Then: the server log says `Loaded the plugin <name>.dll: <driver>` (or `was replaced`), `describe_device` shows options, actions (with the descriptions from your doc comments) and units, `get_problems` and `get_logs` show failures. A plugin built against a SDK version the server cannot use is refused with the reason.

## Limits

- The server cannot compile source; only a built DLL counts. Native vendor libraries stay loaded until the server ends (restart it to replace such a plugin).
- A plugin that crashes the process (`Environment.FailFast`, a stack overflow, a native crash) stops the server: test with simulation first, hardware second.
- Switching to real hardware, and anything that moves things, is the person's decision.
