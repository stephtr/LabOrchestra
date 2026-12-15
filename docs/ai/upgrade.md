---
description: Bring the lab's own code (scripts, notebooks, procedures, device files, widgets, C# plugins) up to date after a LabOrchestra update that changed names or behaviour; per version, what must change and what is recommended.
---
# Upgrade the lab's code after a LabOrchestra update

An update may rename things that the lab's own code uses. This guide lists, per release, what **must** change (old code fails, often with an error that names the new form) and what is **recommended** (old code works, the new form is better). Work through the sections from the version the lab ran before up to the one installed now.

Not part of this guide: `.laborchestra/improvements.md`, the list the server writes for device files that do not use something newer (skill `laborchestra-improve`). Do that afterwards.

## How to work

1. Find out which version the lab came from (the person knows, or the release before the installed one: the dashboard shows the installed version under Settings, About). Read every section from there on.
2. Search the workspace, and the lab's notebooks and analysis scripts if the person points you to them, for the old names. Each section gives search patterns (`rg` with the patterns as regular expressions). Do not rely on the search alone: a name built at runtime is not found.
3. Change one file at a time, only what this guide says. Keep option names, state keys and action names of the lab's own devices as they are unless a rule below forces a change: `devices.json`, views and other scripts depend on them.
4. Check each file: `laborchestra check <file>` (devices, services, procedures, widgets), restart the devices that use a changed device file (MCP `restart_device`, or Restart on the Devices page), then `get_problems` and `get_logs`. Run a changed script or procedure once if that is safe; ask first if it moves or switches hardware.
5. Report per file what you changed and what you left (and why), so the person can review it before committing.

Files that LabOrchestra writes itself (`devices.json`, `views/*.json`, `presets.json`, the generated `typings/` and `widgets/laborchestra-*.d.ts`, `.claude/skills/laborchestra*`) are converted or rewritten by the server: do not edit them for an upgrade.

## From 0.1.3 to 0.2.0

This release is the big one on purpose: we tried to put into it every breaking change we can foresee, so that the versions after it, for the foreseeable future, only add things. Tell the user so when the list below looks long.

### Nothing to do (converted by the server)

- `devices.json`: renamed drivers are read under their old names and saved with the new ones at the next save: `elliptec` → `thorlabs_elliptec`, `thorlabs_polarimeter` → `thorlabs_pax`, `smaract` → `smaract_mcs2`, `rs_sma100b` → `rohde_schwarz_sma100b`, `pfeiffer_pressure` → `pfeiffer_tpg`, `gentl` → `genicam_camera`; `"file": "shipped:x"` becomes `"driver": "x"`. Options of shipped drivers that are durations end in `_s` now (`poll_seconds` → `poll_s`, the EKSPLA's `timeout_ms` → `timeout_s`, the Koheras' `settle_timeout` → `settle_timeout_s`, `tick_seconds` → `tick_s`): renamed when read. The lab's **own** device files keep their option names; nothing renames those.
- Views: a widget of type `preset` is read as `procedure`.
- Recordings of the old format (`events.json`) are still read by `load_recording`; an old oscilloscope spectrum (`_F<n>.npy`) is converted to the new scale by `rec.saved_spectrum`.
- `devices.json` is read strictly now: comments, trailing commas and unknown keys are refused, with the line and the key. If the server says the file is not valid, fix that first (by hand; the server never overwrites a broken file). Comments belong in `description`.

### Must change: Python package and connections

- The protocol between the server and its clients changed (protocol 2). A `laborchestra` package older than the server is refused at connect with a message that says what to install: in every notebook environment, analysis environment and **remote worker** run `pip install -U "laborchestra==<server version>"` (devices and procedures that the server starts get the matching package by themselves).
- `laborchestra.ConnectionLost` (the lost link to the server) is `laborchestra.ServerConnectionLost`. `laborchestra.transport.ConnectionLost` (a lost instrument) is unchanged.

Search: `rg -n "ConnectionLost" --glob '*.py' --glob '*.ipynb'` (change only the import from `laborchestra`, not from `laborchestra.transport`).

### Must change: scripts, notebooks, procedures and services

**The channel is part of the address, not the first argument.** A call that passes the channel first is refused ("one argument too many").

```python
# before
lab.rf.set_frequency(0, 1.5e6)
lab.laser.set_power(1, 0.05)

# now: a device with one channel needs none; otherwise name the channel or take it from `channels`
lab.rf.set_frequency(1.5e6)
lab.laser.pump.set_power(0.05)           # by its name (made from its label: "Pump" -> pump)
lab.laser.channels[1].set_power(0.05)    # by its index in the state's channels
```

A channel's name is `lab.<device>.channels[i].name` (or `describe_device` over MCP). A profile mounted as a part has its own list: `lab.scope.generator[0].set_frequency(...)`, `lab.daq.inputs[3]`. A channel object has `.name`, `.label`, `.index`, `.state`, `.call`, `.wait_for`.

The same holds in devices and services that call other devices (`self.lab["turbo"].start(0)` becomes `self.lab["turbo"][0].start()`). A service made from the template **Slack pump control** before 0.2.0 has `self.lab[self.device].start(channel)` and `.stop(channel)`: they become `self.lab[self.device].channels[channel].start()` and `.stop()`, or its start and stop commands fail.

Search: calls whose first argument is a number literal or a loop variable over channels, in scripts, procedures, devices and services: `rg -n "lab(\.\w+|\[[^]]+\])\.\w+\((\d+|ch\w*|i|channel)\s*[,)]" --glob '*.py' --glob '*.ipynb'`. Check every action of a device with `channels`: an action has a channel when its first parameter in the driver is `channel` (`describe_device` says `of_channel`).

**Renamed methods of `lab` and of devices:**

| Before | Now |
|---|---|
| `lab.status(text)` (procedures) | `lab.set_status(text)` |
| `lab.device("x")` (procedures) | `lab.x` (or `lab["x"]` for an id in a variable) |
| `lab.logs(...)`, `lab.x.logs(...)` | `lab.get_logs(...)`, `lab.x.get_logs(...)` |
| `lab.events(...)` | `lab.get_events(...)` |
| `lab.notes(...)` | `lab.get_notes(...)` |
| `lab.history("x", "path", ...)` | `lab.get_history("x.path", ...)`: one address, the device first, a channel by name (`"pressure.chamber.pressure"`) or index (`"pressure.channels.1.pressure"`); or a function, `lambda s: s.pressure.chamber.pressure / s.pressure.load_lock.pressure` |
| `lab.snapshot(...)` | `lab.take_snapshot(...)` |
| `lab.run_preset(...)` | `lab.start_preset(...)` |
| `lab.abort_recording(discard=True)` | `lab.discard_recording()` |
| `lab.abort_recording()` | `lab.stop_recording()` |
| `lab.create_token(...)` | `lab.create_worker_token(...)` |
| `lab.get_device_config(id)` | `lab.get_device_entry(id)` |
| `lab.cleanup_environments()` | `lab.clean_up_environments()` |
| `lab.stream(...)` | gone: take data from the device's actions (`lab.scope.get_fft(...)`, `lab.camera.get_image(...)`) |
| `lab.add_device("x", "devices/x.py", {...})` | keywords only: `lab.add_device("x", file="devices/x.py", config={...})`; the same for `update_device` |

Search: `rg -n "lab\.(status|device|logs|events|notes|history|snapshot|run_preset|abort_recording|create_token|get_device_config|cleanup_environments|stream)\(|\.logs\(" --glob '*.py' --glob '*.ipynb'`.

**Behaviour that changed:**

- `lab.wait_for_run(id)` raises `RunFailed` unless the run finished; pass `check=False` to get the run back as before.
- Errors of devices are Python's own types now: a refusal is also a `ValueError`, a timeout a `TimeoutError` (`except ValueError` works). Code that compared `e.type == "ValueError"` still works; prefer `except`.
- `get_fft(channel, f_min, f_max)` of an oscilloscope returns a numpy array of two rows (frequencies, values); `f, v = scope.get_fft(...)` still unpacks. **The caller needs numpy:** a device, service or procedure that calls `get_fft` or `get_image` must list it in the header of its file (`# dependencies = ["numpy"]`); a file without a header runs in an environment without numpy, and every such call fails with `ImportError`. Search: `rg -l "\.(get_fft|get_image)\(" --glob '*.py'`, then check each file's header (`laborchestra check` warns).
- **The oscilloscope's spectrum is in dBV rms** (a sine of 1 V rms reads 0 dBV whatever the FFT length). Before it moved by 6 dB per doubling of the FFT length. Thresholds and plots that compare with spectra of before must change; `rec.saved_spectrum` converts old recordings.

### Must change: state fields and actions that were renamed

Scripts, procedures, widgets and `wait_for` conditions that read these fields or call these actions:

| Profile | Before | Now |
|---|---|---|
| oscilloscope, camera | `running`, `recording` | `is_running`, `is_recording` |
| oscilloscope channel | `channel_active`, `range_in_millivolts` | `is_active`, `range` (mV, ±) |
| oscilloscope | `set_channel_active(channel, active)` | `set_active(channel, is_active)` |
| oscilloscope | `set_range(channel, range_in_millivolts)` | `set_range(channel, range)` |
| oscilloscope | `fft_frequency`, `set_fft_frequency(f)` | `sample_rate`, `set_sample_rate(2 * f)` (the sample rate, twice the highest frequency) |
| oscilloscope | `set_fft_bin_count(n)` | `set_fft_length(n)` |
| oscilloscope | `fft_averaging_duration_ms`, `set_averaging_mode(...)` | `fft_averaging_duration` (ms); the averaging mode is gone |
| oscilloscope | window `"blackman-nuttall"` | `"blackman_nuttall"` |
| oscilloscope | the signal generator's `set_frequency`, `set_power`, `set_on` as actions of the oscilloscope (`lab.scope.set_frequency(0, f)`) | actions of the part `generator`: `lab.scope.generator.set_frequency(f)` (`generator[i]` where it has several outputs); on the wire `generator.set_frequency`. The state stays at `state["generator"]["channels"]` |
| camera | `processing.skipped` in percent | a fraction (0 to 1) |
| positioner (SmarAct) | `moving`, modes `closed-loop`, `scan`, `open-loop`, `move_steps(channel, steps)` | `is_moving`, modes `closed_loop`, `voltage`, `step`, `move_by(channel, distance)` (in step mode the distance is in steps) |
| positioner | type `slider` | `discrete` |

Search: `rg -n "\b(running|recording|channel_active|range_in_millivolts|fft_frequency|set_channel_active|set_fft_frequency|set_fft_bin_count|averaging_mode|fft_averaging_duration_ms|blackman-nuttall|moving|closed-loop|open-loop|move_steps)\b"` over the workspace and the analysis code. Check each hit: `running` of the lab's own device is not affected.

The saved settings of an oscilloscope from before (channels on, ranges, sample rate) are not read: set them once again after the update.

### Must change: analysing recordings

- **Data files count from 0:** a recording's channel files are `<device>_C0.npy`, `_C1.npy`, ... (before `_C1`, `_C2`). `rec.channel("scope", 0)` is the first input in old and new recordings alike; old code with `rec.channel("scope", 1)` for the first input must say `0`, or better the channel's name: `rec.channel("scope", "photodiode")` (looked up in that recording's header). Code that opens the `.npy` files by name must take the new names for new recordings.
- The events are `events.jsonl`, one line per changed field (`{"t", "kind", "device", "field", "value", "by"}`), no longer `events.json`. Use `load_recording(path)` and `rec.series(...)` / `rec.state_at(t)` instead of reading the file.
- `rec.series("device.path")` takes channel names (`"pressure.chamber.pressure"`) and functions (as `get_history` above); an index still works (`"pressure.channels.1.pressure"`).
- `rec.spectrum(..., fmin=, fmax=)` is `rec.spectrum(..., f_min=, f_max=)`.

Search: `rg -n "_C\d|events\.json\b|fmin=|fmax=|\.channel\(" --glob '*.py' --glob '*.ipynb'`.

### Must change: the lab's device and service files (Python)

`laborchestra check <file>` finds most of these; the device's log says the rest when it starts.

- **`async def` is refused** for `connect`, `run`, `close` and actions: make them plain `def` (`run` runs in its own thread; use `self.sleep(...)` or `time.sleep`).
- **State is checked where it is assigned:** keys are snake_case text (a key `"0"` or `"CH1"` is refused: use a list, or `ch_1`), values are None, bool, numbers, text, lists and dicts. A numpy value raises `TypeError`: assign `value.item()` or `array.tolist()`.
- **Names the framework owns are refused** for options and actions: the public members of `Device` and of the script objects (`state`, `channels`, `call`, `wait_for`, `restart`, `get_logs`, ...), `id`, `lock`, `log`, and the reserved `title`, `description`, `category`, `maker`, `version`, `stop_timeout_s`, `connect_timeout_s`, `update`; an option `kind` too. Rename the option or action, then the entries in `devices.json` (`config`) and the callers. The error names the clash.
- **`channel` must be the first parameter** of an action that has one (elsewhere it is refused). A first parameter called `ch`, `chan` or `channel_index` is an ordinary argument, not a channel: rename it `channel` if it is one.
- **One `Device` class per file.** Move a second class into a file of its own, shared code into a module whose name starts with `_` (`devices/_common.py`).
- **`close()` runs only after `run()` has ended:** `run()` gets 1.5 s after a stop (`while self.running:` with short waits); a `run()` that is still busy gets no `close()`.
- A device with the **Positioner** profile reports modes and kinds under the new names (table above).

Search: `rg -n "async def|channels=|\bdef \w+\(self, (ch|chan|channel_index)\b" devices services`.

### Must change: widgets (`widgets/*.tsx`)

- `useDevices()` returns the same `Device` shape as `useDevice` (`state`, `status`, `ready`, `units`, `actions`, `action(...)`), no longer the store's `DeviceInfo` (`schema`, `error`): use `useDevice(id)` for one device.
- A stream frame's `data` is a typed array of the frame's `dtype` (a camera image is a `Uint8Array`, the oscilloscope's display `Float32Array`); `meta.dtype` and `meta.shape` say which. The camera's image meta: `region` is `{x, y, width, height}` (was a list), `fps` is `frame_rate`, `running` is gone (the state has `is_running`). The oscilloscope's display meta: `x_min`/`x_max` what the data covers, `x_extent` the whole axis, `x_unit` and `unit`; `running` is gone.
- The renamed state fields above (`is_running`, `is_active`, `range`, ...).
- `testId` is no longer in the SDK's types (still accepted at runtime); remove it where the editor complains.

Search: `rg -n "useDevices|\.schema|frame\.data|meta\.(fps|region|running)|running|channel_active|range_in_millivolts" widgets`.

### Must change: C# plugins

The SDK is **0.2.0**. A plugin built against 0.1.x is **not loaded** (the Devices page says so): change the package reference to `LabOrchestra.Sdk` 0.2.0, fix what the compiler reports, rebuild.

- `State` and `Options` are `protected`: read the state from outside the device through an action; a part reads its device with `Device` and its own state with `Read(...)`.
- `IStreamSource.Render(StreamParameters parameters, long afterSequence)`: read parameters with `parameters.Number("x")`, `Integer`, `Text`, `Flag`, `Numbers` (a dictionary before; MessagePack sends a 0 as a byte).
- `[Profile(At = ...)]` and `[Action(Channels = ...)]` are gone: a profile of other channels is a part, `public sealed class Output : Part<MyDevice, OutputState>` with its own `[Profile]` and `[Action]`s, offered as a public property (the mount is its name in snake_case).
- An oscilloscope's signal generator is a part: a driver with one adds `public SignalGenerator Generator { get; }` and `Generator = new(this)` in its constructor, and still calls `EnableGenerator(...)` when it connects (the actions become `generator.set_frequency`, `generator.set_power`, `generator.set_on`).
- `CameraState.Running`/`Recording` are `IsRunning`/`IsRecording`, the oscilloscope's state `Running`/`Recording` likewise, a channel's `ChannelActive`/`RangeInMillivolts` are `IsActive`/`Range`; for fields of the driver's own derive from `CameraState` / `OscilloscopeState` and use `CameraBase<TOptions, TState>` / `OscilloscopeBase<TOptions, TState>`.
- `Attach`, `SetOptions`, `StateObject`, `OptionsObject`, the change events and the helpers (`FramePool`, `NpyFrameWriter`, `NpyFile`, `ImageRenderer`) are internal now; nothing in a driver should have called them.
- Dictionary keys in the state are no longer made snake_case (`"CH1"` stays `"CH1"`): name them as they should appear.

### Recommended (old code works)

Scripts and procedures:
- Address channels by **name** (`lab.laser.pump`) rather than index: a name follows the label when cables are swapped.
- `except ValueError` / `except TimeoutError` around device calls instead of catching `RemoteError` and reading its type.

Device files:
- **A lost instrument:** raise `ConnectionError`, `TimeoutError` or `OSError` (what `laborchestra.transport` and pyserial raise) from `connect`, `run` or an action; the device goes `offline` and reconnects by itself. Remove own retry loops and `except: pass` around the connection.
- **Durations** in options end in `_s` and are in seconds (`poll_s`, `timeout_s`). Renaming an option of the lab's own file means changing `devices.json` too: ask first.
- **`persist`** takes a field of every channel: `persist = ["channels.*.target_position"]`.
- **Parts** for a second kind of channel on one instrument (a laser's AOM, a DAQ's outputs): `class Outputs(Part)` with its own `profiles`, `state` and actions, assigned as `outputs = Outputs()`.
- New profiles: `Laser`, `AnalogInput`, `AnalogOutput`, `FunctionGenerator`, `PowerSupply`; the Positioner has optional `move_by`, `home`, `set_mode`, `set_velocity` and `jog(channel, speed)` (the stage control widget uses `jog`; see `laborchestra.jog.Jogs`). A device that fits one should declare it (skill `laborchestra-profiles`).
- `laborchestra.transport` reads serial line settings, binary blocks (`query_block`), and drops a reply that came after its timeout: drivers with hand-made serial code may use it (skill `laborchestra-device`).
- A vendor library that only wraps a C library: call it with `ctypes`; a wheel that is not on PyPI goes into the workspace's `vendor/` folder.
- `# maker:` next to `# title:` in a driver file: the dialog for adding a device shows and searches it.

Widgets:
- Use the SDK's controls (`Button`, `Segmented`, `Slider` with `values`, `NumberField` with `unit` and `offset`, `StatusDot`, `ErrorText`, `Flyout`/`useFlyout`) instead of copies of the dashboard's classes; plain `<input>`, `<select>` and checkboxes look like the dashboard's inside a widget.
- `useWidgetSetting(name, default)` for a value changed while working with the widget (saved in the view), never `localStorage`.
- **Say which devices a widget is for.** A widget written for one driver (it reads that driver's own state fields or calls its actions) names it: `meta.driver = 'thorlabs_elliptec'` (the name in devices.json or the class; a list for several); one that works with every device of a profile names that: `meta.profile = 'positioner'`. The picker then offers it in the group of those devices; without either it is listed under "For any device" and accepts devices it cannot show. Go through every widget of `widgets/`.
- The `info` prop and `callAction` are deprecated: `useDevice(id)` and its `action(...)` / `channelAction(...)`.
- A small widget's root is a `Tile` with no height, background or padding of its own.

C# plugins:
- `Maker` in `[Driver(...)]`, and `dtype`/`shape` in a stream frame's meta (numpy's dtype string, `<f4`, `|u1`, `<u2`).
- Return arrays from actions as `NdArray.Of(values, shape)`: a Python script gets a numpy array.
