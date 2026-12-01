# laborchestra

The Python package of [LabOrchestra](https://laborchestra.com): one control layer for the instruments of an experiment, with a shared dashboard in the browser **and** Python access.

> **Pre-release.** LabOrchestra is under heavy development and is being rewritten. Expect breaking changes, and do not rely on this for anything that matters yet. Documentation is still to come.

This package is three things in one:

- **For people who write devices:** `Device` and `@action` describe an instrument in plain Python. LabOrchestra runs it in its own process and shows it in the dashboard.
- **For scripts and notebooks:** `laborchestra.connect()` talks to a running LabOrchestra server.
- **For the machine that runs a device:** `python -m laborchestra.worker` is what the server starts for each Python device (also on another computer).

It needs a **LabOrchestra server** to talk to (the server, the dashboard and the desktop app are separate: see [laborchestra.com](https://laborchestra.com)).

## Install

```sh
pip install --pre laborchestra      # while only pre-releases exist
```

Python 3.11 or newer. The only dependencies are `websockets` and `msgpack`.

## A device

```python
import random
from laborchestra import Device, action


class Gauge(Device):
    simulate = True  # an option: it can be set per device in the dashboard

    state = {"pressure": 0.0}  # everything in here is shown live and recorded

    @action
    def set_pressure(self, value: float):
        """Callable from the dashboard, scripts and other devices."""
        self.state["pressure"] = value

    def run(self):
        while self.running:
            self.state["pressure"] += random.gauss(0, 1e-9)
            self.sleep(1.0)
```

## A script

```python
import laborchestra

with laborchestra.connect("http://127.0.0.1:5095", "<passphrase or token>") as lab:
    lab.gauge.set_pressure(2e-6)     # returns when the device has done it
    print(lab.gauge.state)

    with lab.recording("run_1", tags={"sample": "A"}):
        ...                          # everything that changes is recorded
```

## Command line

```sh
laborchestra --version
laborchestra trust --url https://lab-pc:5443 --fingerprint AB:CD:…   # trust a lab computer's certificate
laborchestra mcp install --url https://lab-pc:5443 --token …         # connect an AI client over MCP
```

## License

Apache License 2.0 (see `LICENSE`). The LabOrchestra server and dashboard are licensed separately.
