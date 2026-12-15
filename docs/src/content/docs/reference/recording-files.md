---
title: Recording files
description: The files of a recording, read with or without LabOrchestra.
sidebar:
  order: 6
sources:
  - server/LabOrchestra.Server/Recording/RecordingService.cs
  - server/LabOrchestra.Server/Recording/EventLines.cs
  - python/src/laborchestra/recording.py
---

A recording is open formats only: a YAML header, a JSON Lines file of everything that changed, and NumPy files of the data. `laborchestra.load_recording` reads them for you (see [Recording](/docs/getting-started/recording/)), but any YAML, JSON and NumPy reader can, too. This page describes **format 2**; `load_recording` also reads format 1 (an `events.json` array, written before).

```text
42 alignment.yaml           the header
42 alignment/
    events.jsonl            every change of every device, one line per field
    acq_C0.npy, acq_C1.npy  data of the devices that stream (oscilloscope channels, camera frames)
```

A snapshot is only a header (`kind: snapshot`), with the state of every device at that moment.

## The header

| Field | What it is |
|---|---|
| `format` | `2`. A reader should refuse a format it does not know. |
| `kind` | `recording` or `snapshot` |
| `id` | a unique id of the recording |
| `name` | the name, as the files are called |
| `start_time`, `end_time` | UTC, ISO 8601 (`"2026-12-13T19:22:11.963Z"`); a snapshot has `time` |
| `duration_s` | seconds from the start to the end, on the same clock as the events' `t` |
| `started_by` | who started it: `ui`, `script`, `run:<id>`, `mcp:<name>`, ... |
| `tags` | the tags, numbers as numbers; `tag_units` has the unit of a tag typed with one (`expected_peak: kHz`) |
| `software` | `server`: the LabOrchestra version that wrote it |
| `run` | the procedure that made it: name, parameters, preset, source hash, device configurations |
| `devices` | per device: `class`, `laborchestra_version`, `status` and the whole `state` at the start |
| `final_state` | per device: `status` and `state` at the end |
| `events` | `file` (the events file) and `count` (its lines) |
| `interrupted`, `end_reason` | set when the recording did not end normally (the server stopped, the run that started it ended) |

Text that a YAML reader could take for something else (`"on"`, `"0123"`, a date) is quoted, so it stays text in every reader.

## events.jsonl

One JSON object per line, in the order of time. Every line has:

| Key | What it is |
|---|---|
| `t` | seconds since the start (a monotonic clock, so it never jumps when the computer's clock is set) |
| `kind` | `value`, `removed`, `action` or `status` |
| `device` | the device's id |
| `by` | who caused it: `start` (the lines at `t` = 0, see below), `device` (the device by itself), `ui`, `script`, `device:<id>` (another device), `run:<id>`, `mcp:<name>`, `supervisor`; two callers within 50 ms are both named, separated by a comma |

The kinds:

- **`value`**: a field of the state got a new value. `field` is its full path, dots between the levels: `channels.1.pressure` is `state["channels"][1]["pressure"]`. `value` is a number, text, `true`/`false`, `null`, a list of plain values or an empty `{}` or `[]`. A list of plain values (`ranges: [20, 50, 100]`) is always written whole, also when one element changed, so a field has one name. A new object or list of objects is written empty first, then its fields; an index one past the end of a list adds an element. Only fields that changed are written: when a device starts again, the fields that differ from before, not its whole state.
- **`removed`**: the field `field` is gone (list elements are removed from the end).
- **`action`**: an action was called: `action` and `args`. Its effects follow as `value` lines.
- **`status`**: the device's status changed: `status` (`starting`, `ready`, `offline`, `error`, ...) and `error`.

```json
{"t":0.0287,"kind":"action","device":"stage","action":"set_position","args":[0,42.5],"by":"script"}
{"t":0.0356,"kind":"value","device":"stage","field":"channels.0.target_position","value":42.5,"by":"script"}
{"t":1.2001,"kind":"value","device":"gauge","field":"channels.1.pressure","value":3.2e-07,"by":"device"}
{"t":5.4102,"kind":"status","device":"gauge","status":"offline","error":"no reply","by":"supervisor"}
```

**The file starts with the state of every device**: at `t` = 0, a `status` line and a `value` line per field, with `by` `start`. So the file is complete by itself; the header has the same state in a form that is easier to read.

A value that changes all the time (a floating-point number, or a list of them) is written at most once per [`recording_float_interval_s`](/docs/reference/server-settings/) per field: a change at once if the field was not written in that time, else the latest value when the interval is over, and always before any other change of the same device, so that a position is in the file before the move ends. Floats always have a decimal point or an exponent (`20.0`); a reading that is not a number (NaN, infinity) is `null`. The file is UTF-8, and text is written as it is (`µm`). A crash can leave the last line incomplete: skip a line that is not valid JSON.

### With pandas

```python
import pandas as pd

events = pd.read_json("42 alignment/events.jsonl", lines=True)
values = events[events.kind == "value"]
pressure = values[values.field == "channels.1.pressure"]            # one field over time: t, value
table = values[values.device == "gauge"].pivot_table(index="t", columns="field", values="value", aggfunc="last").ffill()
```

The table starts at `t` = 0 with every field, since the file begins with the state at the start.

## Data files

`.npy` files (NumPy's format), written while the recording runs:

- an oscilloscope: `<device>_C<n>.npy` per channel that was on (samples, float32 volts; `n` is the channel's index, from 0, as in `channels` of the state; recordings of format 1 counted from 1), plus the spectra it showed at the end, `<device>_f.npy` (frequencies) and `<device>_F<n>.npy` (dBV rms: a sine of 1 V rms is 0 dBV; format 1 stored 10 log10(fft_length × the power spectral density), which `saved_spectrum` converts). The sample rate is the device's `sample_rate` in the header. A channel with a `unit` in its state (an oscilloscope of values measured on a camera's frames, such as the particle tracker: `px`, `counts`) has its samples in that unit, its spectrum in dB of it, and a `NaN` sample for every frame that did not reach the measurement, so that each sample stays at its time (one sample per frame, the sample rate is the camera's frame rate).
- a camera: `<device>.npy`, shape frames × height × width; frame *n* is at *n* / rate (`frame_rate_target`, or the `recording_frame_rate` of the final state for a free-running camera). A camera that times its frames with its own clock also writes `<device>_t.npy`.

A device whose data is left out of recordings (`record_data: false` in its state) writes no data files. After a crash the server repairs the length in a `.npy` file's header from the file size, so a recording is readable up to the last complete sample.
