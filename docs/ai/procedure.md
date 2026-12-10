---
description: Write a measurement procedure: an async Python function with a generated form, progress, pause and safe abort.
---
# Write a procedure

A procedure is an `async` function in `procedures/<name>.py`. LabOrchestra makes a form from its parameters, runs it in its own process, and shows progress; the person can pause or abort it.

```python
from laborchestra import procedure


@procedure(devices=["rf"])
async def detuning_scan(lab, offsets_khz: list[float], duration_s: float = 60):
    """Records at several detunings from the current frequency.

    Args:
        offsets_khz: the detunings, in kHz
        duration_s: how long each recording lasts, in seconds
    """
    base = lab.rf.state["channels"][0]["frequency"]
    try:
        for i, offset in enumerate(lab.progress(offsets_khz)):
            await lab.rf.set_frequency(0, base + offset * 1e3)
            async with lab.recording(f"scan {i:03d}", tags={"offset_khz": offset}):
                await lab.sleep(duration_s)
    finally:
        await lab.rf.set_frequency(0, base)      # abort runs this too
```

Start from a template: `laborchestra new procedure <name>` (blank), `--template parameter_scan --device rf --action set_frequency` (steps one number parameter of an action over a list of values, a recording per step, the value before is restored at the end), `--template analysis` (runs after every recording and reads it). The person has the same as "New procedure…" on the Procedures page.

Rules:

- **First parameter: `lab`.** `lab.<device>` calls actions (awaited; each waits until done) and reads `.state`. Also `lab.progress(items)`, `lab.sleep(s)` (never `asyncio.sleep` or `time.sleep`: pause must stop the clock), `lab.status(text)`, `lab.recording(name, tags)` (an `async with` block), `lab.checkpoint()`.
- **Other parameters make the form:** `bool`, `int`, `float`, `str`, `list[...]`, JSON. A default makes it optional. The `Args:` docstring section gives the hints. The first docstring paragraph is the description.
- **`devices=[...]` must list every device used.** Calling another one is refused. Listed devices are reserved against other procedures; people and scripts can still use them.
- **Waiting for a device:** `await lab.cryostat.wait_for(lambda s: abs(s["temperature"] - 20) < 2, timeout=120)` (and `.wait_ready()`) work in a procedure, and a pause stops their clock; a loop with `await lab.sleep(1)` does too. `lab.status(text)` shows the text next to the progress; the log keeps a line only when the text changes.
- **Restore what you changed in `finally`.** Abort cancels at the next `await` and runs `finally`. After 30 s the process is killed; a recording left open is stopped by the server.
- **A procedure whose goal is to leave a device in a new state** must restore only when it did not get there: keep a flag (`done = False`, set it `True` after the last step) and restore in `finally` only `if not done`. Otherwise a successful run undoes its own work.
- **Return value** is shown as the result. **Errors** end the run as `failed` with the traceback; do not swallow them.
- Not available yet: non-`async` procedures, procedures starting procedures, queues, schedules.
- **Triggers:** `@procedure(on="recording.finished")` (also `recording.discarded`, `snapshot.saved`, `device.error`) starts it after the event; a parameter `event: dict | None = None` receives `name`, `path`, `header`, `tags`, `time`. Declare no devices for an analysis. Never start a recording from a procedure triggered by a recording.
- **Presets** (saved parameters) live in `presets.json`; the person makes them in the run dialog.

A new run starts as `preparing` (its Python environment is built the first time, which can take a minute or more: `wait_for_run` with `timeout_s` of 100 or more).

Try it: save the file, then `list_procedures` (it shows load errors), `run_procedure`, `wait_for_run`, `get_run`, `get_logs source=run:<id>`. Use simulated devices first and short durations. Starting a procedure moves hardware: only do it when the person asked.
