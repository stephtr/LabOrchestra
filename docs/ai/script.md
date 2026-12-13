---
description: Control the lab from a Python script or notebook with the laborchestra package.
---
# Scripts and notebooks

`pip install laborchestra` (or without installing: `uv run --with laborchestra script.py`). If `connect()` warns that the package is older than the server, run the command it names. Then:

```python
import time
import laborchestra

lab = laborchestra.connect()                 # on the lab PC: finds the local server; elsewhere give url and token
lab.rf.set_frequency(1.5e6)                  # calls the action; returns when its effect is in the state
lab.stage.qwp.set_position(45.0)             # an action of a channel: on the channel, by its name (lab.stage[0] by index)
print(lab.pressure.state["channels"][1]["pressure"])
lab.stage.wait_for(lambda s: not s["channels"][0]["moving"], timeout=30)

with lab.recording("alignment", tags={"note": "after realignment"}):
    time.sleep(60)
```

Rules:

- **Channels and parts, three rules:** (1) a device has actions, channels and parts; a part (an oscilloscope's generator, a DAQ device's inputs) has actions and channels of its own; (2) every action belongs to one of them: the device, a part, or the channels of one of them (in the driver: an action whose first parameter is `channel`); (3) you call an action on what it belongs to: `lab.daq.close_all()`, `lab.osc.generator.state`, `lab.stage[0].set_position(45.0)`, `lab.daq.outputs[3].set_voltage(1.5)`. A device and a part work the same: `x[i]` or `x["name"]` is a channel (short for `x.channels[i]`), `for c in x.channels`, `len(x.channels)`, `x.state`, `x.wait_for(...)`. A channel has `.name`, `.label`, `.index`, `.state` and `.wait_for(...)`. **Two shortcuts:** a channel by its name, `lab.stage.qwp` (the name is made from the channel's label "QWP"; it is `state["channels"][i]["name"]`); and where there is only one channel it may be left out, `lab.rf.set_frequency(1e6)`, `lab.laser.aom.set_on(True)`, with exactly the required arguments (to pass an optional one, name the channel: `lab.rf[0].set_power(-10, 2.0)`). **The channel is never an argument:** `set_position(0, 45.0)` is refused. With several channels, leaving it out is an error that names them. On the wire (MCP, the event log) a part's action is `generator.set_frequency`.
- Calling a device blocks until the action is done; the state you read afterwards includes its effect. `lab.<device>.state` is cached and pushed, so reads are cheap.
- `lab.<device>.wait_ready()` and `.wait_for(lambda state: ..., timeout=...)` instead of polling in a loop.
- An error of the device arrives as a Python exception with the device's message, and it is the built-in exception of its type: `except ValueError:` catches a value the device refused, `except TimeoutError:` a timeout, `except InterruptedError:` a move that was stopped (it is also a `laborchestra.RemoteError` with `.type`, `.device`, `.action` and the device's `.traceback`). A device that is not ready raises `laborchestra.DeviceNotReady`. A call made while the server is away fails after 30 s with `laborchestra.ServerConnectionLost`.
- `lab.wait_for_run(run_id)` raises `laborchestra.RunFailed` when the run failed, crashed or was aborted (`.run` has the error); `check=False` returns the run instead.
- Use `lab.recording(name, tags)` as a context manager; it ends the recording it started, also on errors.
- **Bulk data** (an oscilloscope's spectrum, a camera's picture) is not in the state: the device's actions give the newest on request. An oscilloscope: `get_fft(channel, f_min, f_max)` returns the averaged spectrum as a numpy array of two rows, `frequencies, values = scope[0].get_fft(0, 0)` (float32; Hz, dBV rms: a sine of 1 V rms reads 0 dBV whatever the FFT settings; channels from 0; 0 for both limits: all of it). A camera: `cam.get_image(x, y, width, height)` (pixels of the frame, all 0: the whole frame) returns the raw values as a numpy array (uint16, shape height × width). Any array in an action's result arrives as a numpy array (numpy must be installed; without it the call raises an `ImportError` that says so). One call returns at most 16 MB: a larger part is refused with its size; ask for less (a narrower frequency range, a part of the frame). These are for a value now and then (alignment, checks), not for every sample or frame: for those, record and read the recording: `load_recording(path)`, `rec.channel(dev, n)` (an oscilloscope channel: 0 for the first, or its name, looked up in that recording's header), `rec.frames(dev)` (a camera's frames, shape frames × height × width), `rec.frame_times(dev)`.
- **Past values:** the server keeps a history of every numeric state field: `lab.get_history("gauge.chamber.pressure", since=time.time() - 3600)` gives `[unix time, value]` pairs; the address is written as in a script (device, fields, a channel by name or index). A quantity of several fields: `lab.get_history(lambda s: s.gauge.chamber.pressure / s.gauge.load_lock.pressure, since=...)`. A recording has the same: `rec.series("gauge.chamber.pressure")` or `rec.series(lambda s: ...)`, times in seconds from its start.
- For a measurement the person wants to start from the dashboard, write a **procedure** instead (`procedure` topic): it gets a form, progress, pause and a safe abort.
- A script moves real hardware. Use simulated devices or ask before running one.
- Types in the editor: `from typing import TYPE_CHECKING, cast`, `if TYPE_CHECKING: from laborchestra_lab import Lab`, then `lab = cast("Lab", laborchestra.connect())` (`AsyncLab` for `connect_async`). The module is `typings/laborchestra_lab.pyi` of the workspace, written by the server: a script outside the workspace needs that folder on the type checker's stub path.
- `async` version: `laborchestra.connect_async()`; the sync `lab` wraps it.
