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
lab.stage.qwp.set_position(45.0)             # an action of a channel: on the channel, by its name (lab.stage.channels[0] by index)
print(lab.pressure.state["channels"][1]["pressure"])
lab.stage.wait_for(lambda s: not s["channels"][0]["moving"], timeout=30)

with lab.recording("alignment", tags={"note": "after realignment"}):
    time.sleep(60)
```

Rules:

- **Channels:** an action whose first parameter is `channel` is called on the channel, without that parameter: `lab.stage.qwp.set_position(45.0)` (the channel's name, `state["channels"][i]["name"]`, made from its label "QWP"), or `lab.stage.channels[i]` by index (`for stage in lab.stage.channels:` goes through them; a mounted profile's list has its own name: `lab.osc.generator[0]`, `lab.daq.inputs[3]`). A device with one channel needs none (`lab.rf.set_frequency(1e6)`). Never pass the channel as the first argument: that is refused (one argument too many). `lab.stage.qwp.state` is that channel's state.
- Calling a device blocks until the action is done; the state you read afterwards includes its effect. `lab.<device>.state` is cached and pushed, so reads are cheap.
- `lab.<device>.wait_ready()` and `.wait_for(lambda state: ..., timeout=...)` instead of polling in a loop.
- An error of the device arrives as a Python exception with the device's message.
- Use `lab.recording(name, tags)` as a context manager; it ends the recording it started, also on errors.
- **Bulk data** (an oscilloscope's spectrum, a camera's picture) is not in the state: the device's actions give the newest on request. An oscilloscope: `get_fft(channel, f_min, f_max)` returns the averaged spectrum as a numpy array of two rows, `frequencies, values = scope.channel(0).get_fft(0, 0)` (float32; Hz, dB; channels from 0; 0 for both limits: all of it). A camera: `cam.get_image(x, y, width, height)` (pixels of the frame, all 0: the whole frame) returns the raw values as a numpy array (uint16, shape height × width). Any array in an action's result arrives as a numpy array (numpy must be installed; without it the call raises an `ImportError` that says so). One call returns at most 16 MB: a larger part is refused with its size; ask for less (a narrower frequency range, a part of the frame). These are for a value now and then (alignment, checks), not for every sample or frame: for those, record and read the recording: `load_recording(path)`, `rec.channel(dev, n)` (an oscilloscope channel: 1 for the first, or its name, looked up in that recording's header), `rec.frames(dev)` (a camera's frames, shape frames × height × width), `rec.frame_times(dev)`.
- For a measurement the person wants to start from the dashboard, write a **procedure** instead (`procedure` topic): it gets a form, progress, pause and a safe abort.
- A script moves real hardware. Use simulated devices or ask before running one.
- Types in the editor: `from typing import TYPE_CHECKING, cast`, `if TYPE_CHECKING: from laborchestra_lab import Lab`, then `lab = cast("Lab", laborchestra.connect())` (`AsyncLab` for `connect_async`). The module is `typings/laborchestra_lab.pyi` of the workspace, written by the server: a script outside the workspace needs that folder on the type checker's stub path.
- `async` version: `laborchestra.connect_async()`; the sync `lab` wraps it.
