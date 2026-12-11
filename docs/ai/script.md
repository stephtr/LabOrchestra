---
description: Control the lab from a Python script or notebook with the laborchestra package.
---
# Scripts and notebooks

`pip install laborchestra` (or without installing: `uv run --with laborchestra script.py`). If `connect()` warns that the package is older than the server, run the command it names. Then:

```python
import time
import laborchestra

lab = laborchestra.connect()                 # on the lab PC: finds the local server; elsewhere give url and token
lab.rf.set_frequency(0, 1.5e6)               # calls the action; returns when its effect is in the state
print(lab.pressure.state["channels"][1]["pressure"])
lab.stage.wait_for(lambda s: not s["channels"][0]["moving"], timeout=30)

with lab.recording("alignment", tags={"note": "after realignment"}):
    time.sleep(60)
```

Rules:

- Calling a device blocks until the action is done; the state you read afterwards includes its effect. `lab.<device>.state` is cached and pushed, so reads are cheap.
- `lab.<device>.wait_ready()` and `.wait_for(lambda state: ..., timeout=...)` instead of polling in a loop.
- An error of the device arrives as a Python exception with the device's message.
- Use `lab.recording(name, tags)` as a context manager; it ends the recording it started, also on errors.
- For a measurement the person wants to start from the dashboard, write a **procedure** instead (`procedure` topic): it gets a form, progress, pause and a safe abort.
- A script moves real hardware. Use simulated devices or ask before running one.
- Types in the editor: `from typing import TYPE_CHECKING, cast`, `if TYPE_CHECKING: from laborchestra_lab import Lab`, then `lab = cast("Lab", laborchestra.connect())` (`AsyncLab` for `connect_async`). The module is `typings/laborchestra_lab.pyi` of the workspace, written by the server: a script outside the workspace needs that folder on the type checker's stub path.
- `async` version: `laborchestra.connect_async()`; the sync `lab` wraps it.
