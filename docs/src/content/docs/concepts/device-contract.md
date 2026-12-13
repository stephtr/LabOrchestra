---
title: Device contract
description: What a Python device can rely on, and what LabOrchestra relies on in return.
sources:
  - python/src/laborchestra/device.py
  - python/src/laborchestra/worker.py
  - python/src/laborchestra/profiles/
---


This is version 1 of the contract: what a Python device can rely on, and what LabOrchestra relies on in return. The drivers that come with LabOrchestra (Elliptec, Thorlabs polarimeter, Pfeiffer gauge controllers and turbo pumps, SmarAct, Rohde & Schwarz SMA100B, the SCPI RF generator) follow it. Within version 1, things are only added; removing or changing something needs version 2.

## A device is a class
```python
from laborchestra import Device, action

class Generator(Device):
    address: str = ""          # option, optional (has a default)
    port: str                  # option, required (annotated, no default)
    simulate = False           # option; every driver should have one (laborchestra check notes a missing one)
    state = {"channels": [], "power_limit": 10.0}  # published on every change (also nested); keys are snake_case
    persist = ["power_limit", "channels.*.target_position"]  # saved and restored before connect(): state keys, or a field of every element of a list

    def connect(self): ...     # open hardware; raise to say why it cannot start (ConnectionError/TimeoutError/OSError: offline, retried)
    def run(self): ...         # optional loop: `while self.running:` / `self.sleep(s)`; plain def (async def is refused)
    def close(self): ...       # release hardware
    @action
    def set_power(self, channel: int, power: float): ...
```

## Rules
- **Names are snake_case** (state keys, options, actions); device IDs are valid Python identifiers. Verbs first (`set_`, `start_`, `stop_`),
  booleans `is_`/`has_`, units in the docstring, not in names.
- **Only methods marked `@action` are callable.** Their type hints become the schema; arguments are checked against it.
- **Actions run in parallel threads**, so that a `stop` can reach a device during a long move. Hardware access that must not overlap uses
  `with self.lock:` (an `RLock`). Keep the lock only for the access itself, never for the whole wait.
- **State holds what a person or a script wants to see or follow:** readings, setpoints, on/off, a `status`, `simulated`. Not the driver's own bookkeeping (process ids, the time of the last poll, loop counters, raw protocol bytes) and no secrets: everything in the state is sent to every dashboard, recorded and stored in the history. Fields with a unit are offered first when someone adds a value, number or trace widget.
- **State is for current values, not for series.** All of it goes to every dashboard, recordings and the event log at every change. Keep it to a few dozen numbers; a history, a spectrum or a list of more than about 16 points is returned by an action instead (an array of numbers may be a numpy array, C# `NdArray`; a script receives a numpy array). Data that comes fast or in bulk (a trace, a spectrum or an image many times a second) is offered as a **stream** (C# devices: `Streams.Register`), which the server hands to each client when it can take a frame. A list of more than 500 elements, or more than 20,000 values in all, is logged as an error once (the update is still sent). The server's history store records numeric fields only, skips list elements from index 16 on and keeps at most 500 fields per device.
- **When an action returns, its effects are in the state the caller sees.** The worker sends pending changes before the result, also when
  the action fails. A caller of a blocking action (a move) gets the answer when the stage has arrived.
- **Statuses:** `starting` and `preparing` (its environment is being built), `waiting` (for `laborchestra dev` or a remote worker), `ready`, `degraded` (three failed actions in a row, not counting wrong arguments (`ValueError`, `TypeError`, `LookupError`, ...) or `InterruptedError`; a success ends it; also a state update that was rejected), `offline` (the instrument cannot be reached: the worker lives, the last values stay, actions are refused with the reason, and it reconnects by itself), `reconnecting`, `error`, `stopped`. Raise `InterruptedError` for a move that was stopped on purpose.
- **Errors reach the caller** as an error with type, message and traceback; nothing is swallowed. Background errors are logged once (not at
  every poll) and shown in the state (`status`).
- **Stopping:** `self.running` turns false and `self.sleep` returns at once; `run()` has 1.5 s to end, then `close()` is called, only once `run()` has ended (a `run()` that is still busy gets no `close()`, a warning says so, and the process ends, which releases its ports). 3 s after the stop the process ends in any case. Hooks and actions are plain `def`, each in its own thread; `async def` is refused (not part of v1).
- **Errors reach callers under Python's names, whatever the device's language:** a C# `ArgumentException` is a `ValueError`, a `TimeoutException` a `TimeoutError`, and so on; a script catches them with the built-in exceptions (`except ValueError:`).
- **A lost instrument makes the device `offline`**, not every value invalid: raise `ConnectionError`/`TimeoutError`/`OSError` in `connect()`, `run()` or an action, or call `self.offline(reason)` / `self.online()` (in C#: throw `ConnectionLostException`, `TimeoutException`, `IOException`, `SocketException` or `HttpRequestException` from `ConnectAsync`, `RunAsync` or an action, or call `Offline(reason)` / `Online()`); profile fields stay non-null. A per-channel `status` is for failures of one channel.
- **Invalid readings are `None` plus a status**, never 0 (`status`: `ok`, `error`, ...).
- **Simulation is an option** (`simulate`), never a silent fallback: the state says `simulated: True`; a missing port or address without
  `simulate` is an error that says what to set.
- **Hardware limits belong in the driver and are written down** in its docstring (polling rates, retries, timeouts).
- **Stopping:** `self.running` turns False and `self.sleep()` returns early; blocking reads use short timeouts so that stopping stays responsive.
- **Other devices:** `self.lab["pressure"].state` (cached, pushed), `self.lab.elliptec.set_position(...)` (blocks until done),
  `wait_ready()`, `wait_for(lambda state: ...)`.
- A single file with a PEP 723 header (`# /// script`) is a complete device; its dependencies get their own environment.

## Profiles (additive to version 1)
A profile is the common shape of devices of a kind, written once as a Python class (`laborchestra.profiles`): annotations are typed state
fields, `Annotated[float | None, Unit("mbar")]` fixes the unit (drivers convert; the wire and the recordings have it), public methods are the
actions (`@optional` marks a capability a driver may leave out; `optional_fields` lists state fields it may leave out, such as a camera's `can_run_free`: if the driver has one, it must fit). Booleans are `is_`/`has_`/`can_` (`is_running`, `is_active`). A driver says `profiles = [PressureSensor]`; it may add fields and actions. **Several profiles.** A device may follow several profiles at once (`profiles = [A, B]`) when their channels, if they have any, are the same channels: each channel fits both profiles. A profile of other channels (an oscilloscope's inputs and its signal generator's output) is a **part** (the device keeps its main profile): a class of its own with its own `profiles`, state and actions, assigned to the device under a name (Python: `class Generator(Part)` and `generator = Generator()`; C#: a property of a `Part<TDevice, TState>` type). Everything of the part is under that name: its state at `generator` (`generator.channels[0].frequency`), its actions as `generator.set_frequency`, its units with the prefix (`generator.channels.*.frequency`). Nothing can clash: two parts may both have `channels` and `set_on`. The schema lists the part's profile as `{name, version, at}`, and widgets read a profile's state and call its actions at its part.

- Shipped: `PressureSensor`, `Polarimeter`, `Positioner` (rotation deg, linear um, discrete positions (slider, turret, filter wheel) slot, with `unit` in each channel; a stage that can be driven in several ways has per-channel `modes`: closed loop, voltage, step), `FrequencyGenerator` (an RF source: frequency, power in dBm), `FunctionGenerator` (waveform, frequency, amplitude in Vpp into the load set, offset, optional phase, duty cycle and load), `PowerSupply` (set voltage, current limit, measured voltage and current, output, optional constant voltage/current mode, over-voltage limit and trip), `Laser` (per line: emission, power in W or %, optional readings; optional parts that are there completely or not at all: `pulses` (repetition rate, mode, divider, bursts: a burst of 1 is a single pulse) and `tuning` (target and actual wavelength, range)), `AnalogInput` and `AnalogOutput` (volts per channel; a DAQ device mounts them as `inputs` and `outputs`), `TurboPump` (per channel: running, standby, speed, current, power, voltage, hours, the controller's error code; `start`, `stop`, `set_speed`, optional `set_standby`), `Oscilloscope` and `Camera` (implemented by C# drivers). See [Profiles](/docs/reference/profiles/).
- The JSON for UIs, MCP and docs is derived from the class (`describe(profile)`), never written by hand; the schema of a device lists its
  `profiles` and the `units` of its fields (`channels.*.pressure`: `mbar`), and the generated card shows them.
  Every channel of a profile has a `label` (what the lab calls it: "Chamber", "QWP", "RF out") and a `name` (how scripts reach it: `chamber`, `qwp`, `rf_out`). The host puts both into each channel of the state that leaves the device (Python and C# alike): the label from the device's option `channel_names` (offered automatically for devices with channels), the name made from the label (lowercase words joined by `_`, accents and subscripts folded: "N₂ line" becomes `n2_line`), else `channel_<index>` "Channel <index>" (`<mount>_<index>` in a mounted list: `generator_0`). **The name is made from the label every time and never kept apart from it:** a label says what is connected, so when cables are swapped and the labels follow, scripts follow the signal; a script that uses a name that is gone fails and names the channels there are, instead of reading another signal. Names differ within a device (across all its channel lists) and are none of its actions or of `state`, `status`, `call`, `channel`, `wait_for`, ...: such a label is not used (an error in the device's log says why) and the channel keeps its defaults. A driver does not name its channels and a name it sets is overwritten. It is state, so everyone sees it: widgets show the label, recordings keep both in their header (so `rec.channel("scope", "photodiode")` finds the input that was the photodiode in that recording).
- **The channel is part of the address of a call, not an argument.** An action whose first parameter is `channel` is an action of a channel (the schema says so: `of_channel: true`, and every consumer reads that flag; `channel` anywhere but first is an error, in Python and C#; so is an action called like a member of what a script calls it on, which would hide it: `restart` or `status` on a device, `call` on a part, `name` or `index` on a channel): the driver declares `set_power(self, channel, power)`, and callers name the channel apart: `lab.laser.pump.set_power(0.05)` (by name), `lab.laser[0]` (by index, short for `lab.laser.channels[0]`), MCP `call_action` with `channel`, a widget's `channelAction(channel, name, ...args)`. The host puts the channel's index in front before the driver is called. A device or part with exactly one channel needs none (`lab.rf.set_frequency(1e9)`), and such a call takes exactly the required arguments: an optional one needs the channel named (`lab.rf[0].set_power(-10, 2.0)`). So a call that passes the channel first always has an argument too many and is refused, whatever the action's optional parameters (decided by the number of arguments, never by their values); on a device with several channels, leaving the channel out is an error that names them. The channel counts in the list of the action's owner: a part's actions address the part's `channels` (`generator.channels`), the device's own its top-level `channels`. In a script a device and a part work the same (`x[i]`, `x["name"]`, `x.channels`, `x.<channel name>`, `x.state`, `x.wait_for`), and an index counts in the list it is asked of: `lab.osc[0]` is the oscilloscope's first input, `lab.osc.generator[0]` its generator's output, `lab.daq.inputs[3]` and `lab.daq.outputs[3]` two different channels of a DAQ device; `lab.osc.channels["photodiode"]` is the same as `lab.osc.photodiode`, and `lab.osc.generator.set_frequency(1e6)` needs no channel while the part has one. A part's name is a member of the device, so no channel may be called like that, nor like an action of the device or of a part (`lab.laser.aom.set_on` is the action, never a channel), nor like a member of a device in a script (`state`, `channels`, `wait_for`, ...): such a label is not used, and the channel keeps its default name. An action whose `channel` has a default (the Elliptec's `stop(channel=None)`: every stage) gets that default when none is named.
- A driver whose actions do not fit its profile is refused at start with what is wrong. State that does not fit is logged once per problem
  as an error (so `get_problems` shows it; extra fields are fine, only missing or wrongly typed ones count). The update is still sent, so that a slightly wrong device stays visible.
- Conformance: `check_driver(profile, DriverClass)` (actions) and `check_state(profile, state)`; the tests run both on every driver of
  `drivers/` and on the running simulated devices.
- New profiles are plain classes with a `name` and a `version`; changes to a published profile need a new version.
- **What a profile does not cover needs no new profile.** A driver adds its own state fields and actions next to the profile's, and a widget
  of the workspace (or of its package) shows them; the profile's widgets keep working, since extra fields are ignored. Example: a camera's
  gain. A GenICam camera has it already as the feature `Gain` (pin it in the camera widget); a driver of its own may add `gain` to its state,
  an action `set_gain`, and a small widget beside the camera widget. A field joins a profile only when several drivers have it and a shared
  widget or a script needs it, and then as an optional field or action (an addition, so version 1 stays).

C# drivers (which cannot subclass a Python class) name the profile with `[Profile("oscilloscope", 1)]` and the units with `[Unit("Hz")]` on state properties; the profile `Oscilloscope` is the definition they are checked against (`check_schema`). Not yet: `requires_confirmation`, per-field recording rates.
