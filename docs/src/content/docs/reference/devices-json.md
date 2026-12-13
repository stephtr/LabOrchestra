---
title: devices.json
description: The list of devices in the workspace.
sidebar:
  order: 4
sources:
  - server/LabOrchestra.Server/Workspace.cs
  - server/LabOrchestra.Server/Devices/
---

`devices.json` in the workspace lists every device and background service. The Devices page writes it for you (**New Python driver…**, **Add device…**, **Change…**, **Remove…**), but it is plain JSON that you can also edit by hand or take from git. The server watches it: devices you add start, devices you remove stop, devices whose entry changed restart.

**A file that cannot be read is never written over.** While the server runs, the devices that run keep running and the problem is in the log; at a start, the server starts without devices, and the Devices page and the header say what is wrong. **Add device…** and the other changes are refused until the file is fixed by hand. The file is read strictly:

- plain JSON: no comments (a `description` is the place for a remark) and no comma after the last item;
- only the keys listed on this page, written exactly so (`config`, not `Config` or `confg`): another key is an error that names it and the keys allowed;
- `version` is the format of the file, `1`. A file without it is version 1. A file of a newer version (written by a newer LabOrchestra) is refused with the advice to update, so that an older server never rewrites what it does not understand.

```json title="devices.json"
{
	"version": 1,
	"devices": {
		"vacuum_gauge": {
			"file": "devices/vacuum_gauge.py",
			"description": "Pfeiffer TPG 362 on the chamber",
			"config": { "port": "COM3", "simulate": false, "channel_names": ["Fore vacuum", "Chamber"] }
		},
		"acq": { "driver": "picoscope", "config": { "auto_start": true } },
		"waveplates": { "driver": "thorlabs_elliptec", "config": { "port": "COM4" } },
		"stage": { "package": "laborchestra-elliptec==1.2", "entry": "elliptec", "config": { "port": "COM5" } },
		"remote_gauge": { "remote": true }
	}
}
```

The key of each entry is the device's **id**: `snake_case`, a valid Python name. Scripts use it (`lab.vacuum_gauge`), and recordings and the event history are kept by it, so change it only when you mean it.

## What runs the device

Exactly one of these:

| Field | The device is |
| --- | --- |
| `file` | a Python file of the lab, relative to the workspace (`devices/vacuum_gauge.py`). If the file is removed or renamed, the Devices page says **file missing** and the device keeps running on what it had loaded. A file with a header of dependencies (PEP 723, `# /// script`) gets an environment with them. |
| `package` | a device of a Python package: a requirement (`laborchestra-elliptec==1.2`), a wheel, a folder (installed editable) or a git address. `entry` names the device when the package offers several (entry point group `laborchestra.devices`). |
| `driver` | a driver that comes with LabOrchestra or a plugin: a C# driver (`simulated_oscilloscope`, `picoscope`, or one from a plugin in `plugins/`) or a Python driver that ships with LabOrchestra (`thorlabs_elliptec`; used where it is and updated with LabOrchestra; **Change…** on the Devices page, then **Make my own copy to change it…**, replaces it by a file in `devices/`). A file written as `"file": "shipped:<name>"` (before 2026-12-13) still works and is written as `driver` at the next save. Drivers that were renamed keep working under their old names, and so do options that were renamed (`poll_seconds` is now `poll_s`). |
| `remote` | `true`: a Python device that runs on another computer and connects to the server with a token (Settings, tab **Access**, **Remote workers**). Its options are given to the worker (`--config`), not here. |

## Other fields

The keys of an entry are, in the order the server writes them: `file`/`driver`/`package`/`remote`, `entry`, `python`, `description`, `auto_restart`, `config`.

| Field | Meaning |
| --- | --- |
| `config` | The options of the device: the class attributes of a Python device, the options class of a C# driver. Checked against their types when the device starts. |
| `description` | A line about the device, for people and for AI assistants. JSON has no comments: this is the place for one. |
| `python` | The Python for this device: a version (`"3.12"`; `3.12` without quotes is read too) or the path of an interpreter, for example a 32-bit one for a 32-bit vendor DLL. |
| `auto_restart` | `true`: restart the device by itself when its file changes. Off for devices (a restart may touch hardware), on for services. Never while a recording is going on. |

## Options every device has

| Option | Meaning |
| --- | --- |
| `channel_names` | The labels of the channels, in their order: `["Fore vacuum", "Chamber"]`. The dashboard shows them; scripts use the name made from each (`fore_vacuum`, `chamber`: `lab.gauge.chamber.set_pressure(...)`), made again whenever the label changes. Names must differ within the device and may not be one of its actions, a name scripts use for the device itself (`state`, `channels`, `call`, `wait_for`, `restart`, ...) or the name of one of its parts (`generator`); a label that breaks this is not used (the log says why) and the channel keeps its default. Offered for every device whose state has `channels`; set in the device dialog (one field per channel). Without labels, a channel is `channel_0` "Channel 0", ... For a device with several channel lists, an object from the path of a list to its labels: `{"channels": [...], "generator.channels": [...]}`. |
| `simulate` | Every driver that comes with LabOrchestra has it: run without the instrument, on simulated values, clearly marked as simulated. |

## Secrets

Passwords and API keys never go into `devices.json`, which you may want to keep in git. Store them under **Settings**, tab **Python** (**Secrets**) or with `lab.set_secret("slack", "xoxb-...")`, and refer to them by name:

```json
"config": { "token": { "secret": "slack" } }
```

Only an object with the one key `secret` is a reference to a secret; any other object is an option value as written. References work for every kind of device, Python and C#.

The device gets the value; it never appears in the workspace, the logs or the state.
