# LabOrchestra

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/laborchestra-logo-dark.svg">
  <img alt="LabOrchestra" src="docs/assets/laborchestra-logo-light.svg" width="400">
</picture>

> **Orchestrate your lab – without the tangle.**
> *One control layer for your instruments: a shared dashboard in the browser **and** Python scripting access.*

**[Website](https://laborchestra.com)** · **[Documentation](https://laborchestra.com/docs)** · **[Download](https://github.com/stephtr/LabOrchestra/releases)**

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/src/assets/screenshots/dashboard-dark.webp">
  <img alt="The LabOrchestra dashboard in a browser, here with simulated instruments" src="docs/src/assets/screenshots/dashboard-light.webp">
</picture>

> **Status: pre-release.** LabOrchestra runs the lab it was developed in, but it is young: expect rough edges, and breaking changes until 1.0. The first stable release is planned for December 2026. The oscilloscope acquires **continuously** (a stream with live FFT); triggered acquisition is planned.
>
> New here? [Install it](https://laborchestra.com/docs/getting-started/install/), then follow [the first device](https://laborchestra.com/docs/getting-started/first-device/). The documentation's source is in [`docs/`](docs/); how to build the project is in [DEVELOPMENT.md](DEVELOPMENT.md).

---

## Why LabOrchestra?

Scientific experiments juggle many devices, each with its own program, API and quirks. Usually you must choose: the vendor's software gives you a **live view**, or **Python scripts** give you control while you are blind to what the rest of the experiment does. LabOrchestra is a single orchestration layer that gives you both at once:

* **One server** hosts all devices, whether written in Python or C#.
* **One dashboard** in the browser, on the lab PC or from other computers, with layouts you arrange by drag and drop.
* **One API** for scripts, notebooks, procedures and AI assistants: whatever you can click, you can call.
* **Recordings with metadata**: every state change is stored with its time and who caused it.

## What is in it

| Area | Highlights |
| --- | --- |
| **Devices** | Python devices run as separate worker processes, each with its own environment (managed with `uv`), supervised and restarted on failure; a lost instrument makes a device *offline* and it reconnects by itself. C# devices run inside the server for high data rates. Add, stop, restart and remove them at runtime; configuration lives in `devices.json`. Devices follow **profiles** (pressure sensor, positioner, laser, frequency and function generator, power supply, oscilloscope, camera, ...), so widgets, scripts and AI tools work with every make. |
| **Device packages and plugins** | Python drivers are plain files or packages with entry points (PyPI). C# drivers are plugins built against `LabOrchestra.Sdk`, loadable and replaceable while the server runs. |
| **Dashboard** | Web client with split panes, movable gutters, areas of compact widgets and several views. Widgets for the standard device kinds (oscilloscope with live FFT, camera with processed views, pressure, positioners and a stage control for keyboard and gamepad, lasers, RF generators, pumps, traces, recording) and your own widgets written in React (`.tsx` in the workspace, compiled by the server). |
| **Instruments** | More than 30 drivers come with it, for oscilloscopes, cameras, positioners, lasers, signal generators, power supplies, vacuum gauges and pumps, and DAQs: see [which instruments work out of the box](https://laborchestra.com/docs/guides/supported-instruments/). Every Python driver can simulate its instrument. Yours is not there? A driver is a Python file; an exchange for drivers is planned. |
| **Oscilloscope pipeline** | Raw data stays inside the server (ring buffers, FFT, disk); the browser gets decimated frames, with backpressure per client. Simulated and PicoScope drivers are included. |
| **Recordings** | Open formats, readable without LabOrchestra: a YAML header with the state of every device at start and end, every change as one line of JSON (with its time and who made it), streamed data (oscilloscope channels, camera frames) as NumPy `.npy` files. Tags with units from the record bar; `laborchestra.load_recording` reads them back. |
| **Procedures** | Python functions with typed parameters, run in their own process with pause and abort, presets, and event triggers (for example after a recording finished). |
| **Python access** | The `laborchestra` package: write devices (`Device`, `@action`), control the lab from scripts (`laborchestra.connect`; a channel by its name, `lab.laser.pump.set_power(0.05)`), load recordings, check files without hardware (`laborchestra check`). |
| **AI access** | An MCP endpoint (off by default, read-only or control mode, revocable tokens) lets Claude read state, call actions and start procedures. Guides for coding agents are written into the workspace, so Claude Code can write drivers, widgets and procedures, see the errors of the running server, and bring older files up to date after an update. |
| **Desktop app** | The tray app "LabOrchestra Server" supervises the server, handles first-run setup, network access with a certificate for other computers, and signed updates with rollback. |

## Install

Download the package for your system from the [releases page](https://github.com/stephtr/LabOrchestra/releases): an installer for Windows (x64), a disk image for macOS (Apple silicon), an archive for Linux (x64). They are self-contained: no .NET, Node or `uv` needs to be installed. The [installation guide](https://laborchestra.com/docs/getting-started/install/) has the steps for each system.

Scripts, notebooks and remote workers use the Python package from PyPI, in the version of the server (the installed server brings its own copy for its devices and procedures):

```bash
pip install "laborchestra==0.2.0"
```

The C# plugin SDK is `LabOrchestra.Sdk` on NuGet (0.2.0; plugins built for 0.1 need a rebuild).

## Build from source

You need the .NET SDK (see `global.json`), Node with pnpm, and Python 3.11 or newer. The full, current instructions (build, run, tests, packaging, releasing) are in **[DEVELOPMENT.md](DEVELOPMENT.md)**.

## A device in Python

Ordinary Python is enough:

```python
from laborchestra import Device, action


class Blinky(Device):
    """A virtual LED."""

    period_s = 0.5  # an option (has a default); shown in the device dialog

    state = {"is_on": False}  # everything in here is shown live and recorded when it changes

    @action
    def set_on(self, is_on: bool) -> None:
        self.state["is_on"] = is_on

    def run(self):
        while self.running:
            self.state["is_on"] = not self.state["is_on"]
            self.sleep(self.period_s)
```

Changes to `state` are published to the dashboard and to every script automatically. Actions, profiles, simulation, errors and the other rules are described in the [device contract](https://laborchestra.com/docs/concepts/device-contract/).

A script controls the same device:

```python
import laborchestra

lab = laborchestra.connect()   # on the lab PC it finds the server by itself
lab.blinky.set_on(True)        # returns when the device is done
print(lab.blinky.state["is_on"])
```

From another computer, give the address and the passphrase: `laborchestra.connect("https://lab-pc:5443", "passphrase")`, after trusting its certificate once with `laborchestra trust` (see [Network access](https://laborchestra.com/docs/guides/network-access/)). More in [Scripts and notebooks](https://laborchestra.com/docs/getting-started/scripts/).

## Repository layout

| Folder | Content |
| --- | --- |
| `server/` | C# server, `LabOrchestra.Sdk`, built-in plugins (simulated oscilloscope and camera, PicoScope, GenTL cameras, demo devices) |
| `client/` | Dashboard (Vite, React, Tailwind) and the widget SDK |
| `python/` | The `laborchestra` package: device SDK, worker, scripts, CLI, MCP bridge, tests |
| `drivers/` | First-party Python drivers (`thorlabs_elliptec`, `smaract_mcs2`, `pfeiffer_tpg`, ...: maker and product line), used in place by a device as `"driver": "<name>"` |
| `desktop/` | Tray app and updater |
| `packaging/` | Release packages, Windows installer, signing tool, tests |
| `templates/` | Templates for new devices, services, procedures, widgets and C# plugins, and the demo setup |
| `docs/` | User documentation (Astro Starlight), generated reference, and the guides for AI assistants (`docs/ai/`) |
| `workspace/` | The development workspace: an example setup with simulated devices, views, procedures and widgets |
| `native/` | Build of the `pffft` library used for the FFT |

## Roadmap

Next: the first stable release in December 2026 (signed and notarized installers, checks in more browsers). Later: triggered oscilloscope acquisition, an exchange for device drivers, an AI-assisted lab notebook. The detailed list of open work is under "To do" in [CLAUDE.md](CLAUDE.md).

## Feedback and contributing

Something broke, is unclear, or is missing? [Open an issue](https://github.com/stephtr/LabOrchestra/issues/new), or use the [form on laborchestra.com](https://laborchestra.com/#contact) if you have no GitHub account. The dashboard's Settings page (tab About) and every documentation page have the same links.

Contributions are welcome. Because things move fast, please get in touch first, ideally by opening an issue, before working on a larger feature.

1. Fork and clone the repository.
2. Make your change, with tests (see DEVELOPMENT.md).
3. Open a pull request.

### Code of Conduct

We follow the [Contributor Covenant](https://contributor-covenant.org/version/2.1). Be excellent to each other.

---

## License

Server, client and desktop apps are **GPL-3.0** ([LICENSE](LICENSE)). The SDKs (Python `laborchestra`, C# `LabOrchestra.Sdk`) and the templates are **Apache-2.0**, and drivers, plugins and widgets built on them may use any license (plugin exception). Details, including the third-party parts: [LICENSING.md](LICENSING.md). The name and logo are covered by [TRADEMARK.md](TRADEMARK.md). Vendor SDKs (for example PicoSDK) are not shipped; you install them yourself.

© 2025–2026 LabOrchestra Developers.
