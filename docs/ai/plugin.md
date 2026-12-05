---
description: Write a C# plugin: a driver that runs inside the server (for high data rates or vendor SDKs in .NET); build, hot reload, settings, units, profiles.
---
# Write a C# plugin

Write the device in **Python** (skill `laborchestra-device`) unless it needs a vendor SDK that is only available for .NET, or a data rate that cannot cross a process boundary (an oscilloscope, a camera). A C# device runs **inside the server** and looks like any other device: options, state, actions, logs, restarts with backoff.

## Create the project (needs the passphrase, not an MCP token)

Only a person who has the passphrase can scaffold; if you only have an MCP token, ask them to run, in the workspace folder, with the server running:

```sh
laborchestra new plugin CryoController      # --url http://127.0.0.1:5095 --token <passphrase> if it cannot find the server
```

It makes `plugin_src/CryoController/` (`CryoController.csproj`, `CryoControllerDevice.cs`, `README.md`) with a simulated starting point. Then, in that folder:

```sh
dotnet build          # needs the .NET SDK; the first build needs internet (the NuGet package LabOrchestra.Sdk)
```

The DLL lands in `<workspace>/plugins/`, which the server watches: the driver appears **without restarting the server**. Register a device in `devices.json` with `driver` (not `file`):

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

- **Names:** C# stays PascalCase; on the wire everything is `snake_case` (`TimeConstantS` becomes `time_constant_s`, `SetSetpoint` becomes `set_setpoint`). Keep the acronym rule: `Fft`, not `FFT`.
- **Actions** are public methods with `[Action]`; `Task` and `void` and returning a value work; parameters with defaults are optional. **They run in parallel** (a long move and a `stop` at the same time): guard the hardware with your own lock, and make a long action interruptible as above. A thrown exception reaches the caller with its message (`ArgumentOutOfRangeException` appears as `ValueError`, `InvalidOperationException` as itself); say what is wrong and what is allowed. When an action returns, its effects are in the state the caller sees (use `Update`).
- **Doc comments:** a `/// <summary>` on an action or on the class is shown as its description when the project writes the XML file (the scaffold's `.csproj` does: `GenerateDocumentationFile`).
- **State:** public properties. `double?` is fine and means "no reading" (`null`, never 0). Units come from `[Unit("K")]`. Do not write `Channels[i].Name`: the host names channels (`channel_names` in `devices.json`).
- **Errors:** an exception in `ConnectAsync` or `RunAsync` is logged with its traceback, shown as the device's error, and the device restarts with growing pauses (`get_problems`, `get_logs source=device:<id>`). A `HttpRequestException`/`IOException`-style loss of the instrument is a failure too; keep the loop simple and let it throw. Use `Log` (an `ILogger`) for messages.
- **Profiles:** `[Profile("frequency_generator", 1)]` on the class says that the state and actions follow that profile (names and shapes: skill `laborchestra-profiles`, which lists them in Python; the C# state must have the same field names in PascalCase). A mounted second profile: `[Profile("frequency_generator", 1, At = "generator")]`. A device that fits no profile (like the example) gets the generated card.
- **Settings:** `SaveSettings`/`LoadSettings` as above (JSON, snake_case); there is no `persist` list in C#.
- **Recording and streams** for oscilloscopes and cameras (`OnRecordingStartAsync`, `Streams`) are advanced: look at the Oscilloscope plugin of LabOrchestra, or ask the person.

## Check your work

`dotnet build` first (compile errors are yours to fix). Then: the server log says `Loaded the plugin <name>.dll: <driver>` (or `was replaced`), `describe_device` shows options, actions (with the descriptions from your doc comments) and units, `get_problems` and `get_logs` show failures. A plugin built against a SDK version the server cannot use is refused with the reason.

## Limits

- The server cannot compile source; only a built DLL counts. Native vendor libraries stay loaded until the server ends (restart it to replace such a plugin).
- A plugin that crashes the process (`Environment.FailFast`, a stack overflow, a native crash) stops the server: test with simulation first, hardware second.
- Switching to real hardware, and anything that moves things, is the person's decision.
