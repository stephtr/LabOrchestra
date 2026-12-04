---
description: Write a background service: a Python task that runs all the time (uploader, notifier, bot).
---
# Write a service

A service is a device without an instrument: same class, same lifecycle, logs and restarts, but `Service` instead of `Device`, in `services/<id>.py`. It stays off the dashboards, has its own section on the Devices page, and **restarts by itself when its file changes**.

```python
from laborchestra import Service


class PressureWatch(Service):
    """Logs a warning when the chamber pressure is above a limit."""

    limit: float = 1e-5
    state = {"status": "starting", "warnings": 0}

    def run(self):
        while self.running:
            pressure = self.lab["pressure"].state["channels"][1]["pressure"]
            if pressure is not None and pressure > self.limit:
                self.state["warnings"] += 1
                self.log.warning("pressure %.2g mbar is above %.2g", pressure, self.limit)
            self.state["status"] = "ok"
            self.sleep(10)
```

Rules:

- All rules of a device apply (`device` topic). Read other devices through `self.lab[...]`; act through their actions.
- `state` is a class attribute with every key you will set (as in the example). `self.lab["x"].state` is the state of another device; while that device is not ready its values may be missing or `None`: check before using them.
- Keep the decision in a plain method that gets its inputs as arguments (`def is_stuck(self, history, temperature, setpoint, now)`), so that it can be tested without waiting: call it on a fake object in a small script.
- A service that is not set up says so in its state (`status: "not configured: set the url"`) instead of failing or doing nothing silently.
- **Secrets** (tokens, API keys) are options that hold a secret reference: `{"secret": "slack_token"}` in `devices.json`. Never write the value into a file.
- Registering (the folder `services/` and `devices.json` may not exist yet: create them; the server notices a hand edit within seconds and starts the service by itself): `"pressure_watch": {"file": "services/pressure_watch.py", "config": {"limit": 1e-5}}`.
- Templates to start from: the dashboard's Devices page, **New service…** (uploader, Slack notifier, Slack pump control, background task).
- A service never switches hardware on by itself unless the person asked for exactly that.
