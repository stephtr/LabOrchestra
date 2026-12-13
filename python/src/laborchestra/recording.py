"""Read recordings and snapshots written by the server.

    rec = laborchestra.load_recording("D:/data/scan 1")
    rec.tags, rec.tag_units, rec.duration
    t, p = rec.series("pressure.chamber.pressure")   # every value the field had, with its time (a channel by name or index)
    rec.state_at(12.5)["pressure"]                       # the state of every device at t = 12.5 s
    rec.channel("het", "photodiode")                     # data stream (numpy memory map), by the channel's name

Needs ``pip install laborchestra[analysis]`` (pyyaml, numpy). Recordings that a crash left open are read up to the
last complete event.

The files are open formats that need no LabOrchestra (see "Recording files" in the reference): the header is YAML,
``events.jsonl`` has one JSON line per changed field (``{"t", "kind", "device", "field", "value", "by"}``), and data
streams are ``.npy``. Format 1 (``events.json``, a JSON array of patches) is read too.
"""

from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from ._patch import apply_patch

FORMAT = 2  # the newest format this package reads


def _yaml_load(text: str) -> dict:
    try:
        import yaml
    except ImportError as e:
        raise ImportError("Reading recordings needs pyyaml: pip install laborchestra[analysis]") from e
    return yaml.safe_load(text)


_SI_PREFIXES = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3, "c": 1e-2, "k": 1e3, "M": 1e6, "G": 1e9, "T": 1e12}


def _as_time(value: Any) -> datetime | None:
    """Times are UTC datetimes (YAML turns ISO timestamps into datetimes by itself)."""
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if isinstance(value, datetime) and value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value


def _read_events(base: Path) -> list[dict]:
    lines = base / "events.jsonl"
    if lines.exists():
        text = lines.read_text(encoding="utf-8")
        # the writer died: everything after the last newline is incomplete
        return [json.loads(line) for line in text[: text.rfind("\n") + 1].splitlines() if line]
    array = base / "events.json"  # format 1
    if not array.exists():
        return []
    text = array.read_text(encoding="utf-8")
    if not text.rstrip().endswith("]"):
        text = text[: text.rfind("\n") + 1] + "]"
    return json.loads(text)


def _set(state: Any, path: list[str], value: Any) -> None:
    """Sets a field of format 2; its parent exists (a new object or list is written empty before its fields)."""
    for part in path[:-1]:
        state = state[int(part)] if isinstance(state, list) else state.setdefault(part, {})
    key = path[-1]
    if isinstance(state, list):
        index = int(key)
        state.extend([None] * (index + 1 - len(state)))
        state[index] = value
    else:
        state[key] = value


def _remove(state: Any, path: list[str]) -> None:
    parent = _get(state, path[:-1])
    try:
        if isinstance(parent, list):
            del parent[int(path[-1])]
        elif isinstance(parent, dict):
            parent.pop(path[-1], None)
    except (IndexError, ValueError):
        pass


def _get(state: Any, path: list[str]) -> Any:
    for part in path:
        try:
            state = state[int(part)] if isinstance(state, list) else state[part]
        except (KeyError, IndexError, ValueError, TypeError):
            return None
    return state


class Recording:
    def __init__(self, base: Path, header: dict, events: list[dict]):
        self.base = base  # folder with events and streams (without the extension)
        self.header = header
        self.events = events
        self.name: str = header.get("name", base.name)
        self.kind: str = header.get("kind", "recording")
        self.tags: dict = header.get("tags") or {}
        # a tag typed with a unit ("833 kHz") is the number in tags (833) and its unit here ("kHz"), as typed
        self.tag_units: dict[str, str] = header.get("tag_units") or {}
        self.start_time: datetime | None = _as_time(header.get("start_time") or header.get("time"))
        self.end_time: datetime | None = _as_time(header.get("end_time"))
        self.interrupted: bool = bool(header.get("interrupted", False))
        self.duration: float | None = header.get("duration_s") or (events[-1]["t"] if events else None)

    @property
    def devices(self) -> list[str]:
        """The devices whose state the recording has."""
        return list(self.header.get("devices", {}))

    def _initial(self) -> dict[str, dict]:
        return {d: copy.deepcopy(info.get("state") or {}) for d, info in self.header.get("devices", {}).items()}

    @staticmethod
    def _apply(states: dict[str, dict], event: dict) -> None:
        device = event["device"]
        kind = event.get("kind")
        if kind == "value":
            _set(states.setdefault(device, {}), event["field"].split("."), copy.deepcopy(event["value"]))
        elif kind == "removed":
            _remove(states.get(device), event["field"].split("."))
        elif kind is None and "state" in event:  # format 1
            states[device] = copy.deepcopy(event["state"])
        elif kind is None and ("set" in event or "del" in event) and device in states:
            apply_patch(states[device], event)

    def state_at(self, t: float | None = None) -> dict[str, dict]:
        """The state of every device at time ``t`` (seconds since the start); without ``t`` the state at the end."""
        states = self._initial()
        for event in self.events:
            if t is not None and event["t"] > t:
                break
            self._apply(states, event)
        return states

    def changes(self, device: str | None = None, by: str | None = None) -> Iterator[dict]:
        """Events, optionally of one device and/or caused by ``by`` (one caller exactly: "ui", "script", "device", ``device:<id>``, ``run:<id>``, ``mcp:<name>``, ...).

        Each is a line of ``events.jsonl``: ``kind`` ``value`` (``field``, ``value``), ``removed`` (``field``), ``action``
        (``action``, ``args``) or ``status`` (``status``, ``error``), with ``t``, ``device`` and ``by``."""
        for event in self.events:
            if (device is None or event["device"] == device) and (by is None or by in event["by"].split(",")):
                yield event

    def series(self, field: str | Callable[[Any], Any]):
        """Times and values of a state field: the value at the start, then at every change. ``field`` is its address, the device first
        (``"pressure.chamber.pressure"``: a channel by its name in this recording's header, or by index, ``"pressure.channels.1.pressure"``),
        or a function of the states, for a quantity made of several fields: ``lambda s: s.pressure.chamber.pressure - s.pressure.load_lock.pressure``
        (``s.<device>``, then fields, channels by name or ``[index]``; ``None`` while a field it reads has no value). Returns numpy arrays if
        numpy is installed, else lists."""
        from . import _fields

        if callable(field):
            times, values = self._series_of(field)
        else:
            states = self._initial()
            try:
                device, path = _fields.resolve(states, field)
            except KeyError:
                device, path = _fields.resolve(self.state_at(), field)  # a field that appeared during the recording
            keys = [str(k) for k in path]
            times, values = [0.0], [_get(states[device], keys)]
            for event in self.events:
                if event["device"] != device:
                    continue
                self._apply(states, event)
                value = _get(states.get(device), keys)
                if value != values[-1] or type(value) is not type(values[-1]):
                    times.append(event["t"])
                    values.append(value)
        try:
            import numpy as np

            return np.array(times), np.array(values)
        except ImportError:
            return times, values

    def _series_of(self, function: Callable[[Any], Any]) -> tuple[list[float], list[Any]]:
        """Evaluates a function of the states after every change of a device it reads; a value that cannot be computed (a field not there
        yet) is None, and a function that never gives a value raises its error."""
        from . import _fields

        states, devices, error = self._initial(), set(), None
        times: list[float] = []
        values: list[Any] = []

        def run(t: float) -> None:
            nonlocal error
            try:
                value, reads = _fields.evaluate(function, states)
                devices.update(d for d, _ in reads)
            except (AttributeError, KeyError, IndexError, TypeError, ValueError, ArithmeticError) as e:
                value, error = None, e
            if not values or value != values[-1] or type(value) is not type(values[-1]):
                times.append(t)
                values.append(value)

        run(0.0)
        for event in self.events:
            self._apply(states, event)
            if not devices or event["device"] in devices:
                run(event["t"])
        if error is not None and all(v is None for v in values):
            raise error
        return times, values

    def _data(self, device: str, file: str) -> Path:
        """The path of a data file of the recording; a missing one says why when the device's data was left out of the recording."""
        path = self.base / file
        if not path.exists():
            if self._initial().get(device, {}).get("record_data") is False:
                raise FileNotFoundError(f"{device} was not recorded in {self.base.name}: its record_data was off (it was only watched)")
            raise FileNotFoundError(f"{self.base.name} has no {file}")
        return path

    def channel(self, device: str, channel: int | str | None = None, mmap: bool = True):
        """A data stream the device wrote (``<device>_C<n>.npy``), by default as a memory map. ``channel`` is the channel's name
        (``"photodiode"``), looked up in this recording's own header, so that the same name finds the right input in recordings made before and
        after the cables were swapped; or its index, counted from 0 as in the state's ``channels``. Left out when the device wrote one stream
        (an oscilloscope with one input on)."""
        import numpy as np

        return np.load(self._data(device, self._stream_file(device, "C", self._file_index(device, channel))), mmap_mode="r" if mmap else None)

    def _stream_file(self, device: str, kind: str, index: int) -> str:
        """The file of a channel's stream: numbered from 0 since format 2, from 1 before."""
        return f"{device}_{kind}{index + (1 if self._format < 2 else 0)}.npy"

    @property
    def _format(self) -> int:
        return self.header.get("format", 1) if isinstance(self.header.get("format"), int) else 1

    def _saved(self, device: str) -> list[int]:
        """The channel indices (from 0) of the streams the device wrote (``<device>_C<n>.npy``)."""
        prefix, offset = f"{device}_C", 1 if self._format < 2 else 0
        return sorted(int(f.stem[len(prefix):]) - offset for f in self.base.glob(f"{prefix}*.npy") if f.stem[len(prefix):].isdigit())

    def _file_index(self, device: str, channel: int | str | None) -> int:
        """The index of a channel (from 0): as given, found by its name in the state at the start, or the only stream the device wrote. A
        name matches the channel's name or its label written as a name ("Photodiode" and "photodiode" alike; older recordings have labels
        only)."""
        from ._channels import snake

        channels = [c if isinstance(c, dict) else {} for c in (self._initial().get(device) or {}).get("channels") or []]
        saved = self._saved(device)
        described = ", ".join(f"{n} ({channels[n].get('name')})" if n < len(channels) and channels[n].get("name") else str(n) for n in saved)
        if channel is None:
            if len(saved) == 1:
                return saved[0]
            if not saved:
                self._data(device, self._stream_file(device, "C", 0))  # says why nothing was written (record_data off) or that nothing is there
            raise ValueError(f"{device} wrote {len(saved)} streams in {self.base.name}: say which ({described})")
        if not isinstance(channel, str):
            return int(channel)
        wanted = snake(channel)
        for i, c in enumerate(channels):
            if wanted in (snake(c.get("name") or ""), snake(c.get("label") or "")):
                if saved and i not in saved:
                    raise FileNotFoundError(f"{device} wrote no stream of {channel} in {self.base.name} (it was off); written: {described}")
                return i
        names = [c.get("name") for c in channels]
        raise KeyError(f"{device} has no channel '{channel}' in {self.base.name} (channels then: {', '.join(map(str, names)) or 'none'})")

    def frames(self, device: str, mmap: bool = True):
        """The images of a camera as an array of shape ``(frames, height, width)`` (unsigned 16 bit, the camera's raw values), by default
        as a memory map: only what is read is loaded."""
        import numpy as np

        return np.load(self._data(device, f"{device}.npy"), mmap_mode="r" if mmap else None)

    def frame_rate(self, device: str) -> float:
        """Frames per second of a camera's recording: the rate it was set to (``frame_rate_target`` at the start), or for a camera that ran
        freely the mean rate the camera measured over the recording (``recording_frame_rate`` at the end; after a crash, which has no end,
        the measured ``frame_rate`` at the start, an estimate: a warning says so)."""
        import warnings

        start = self._initial().get(device) or {}
        target = start.get("frame_rate_target") or 0
        if target > 0:
            return float(target)
        end = ((self.header.get("final_state") or {}).get(device) or {}).get("state") or {}
        if (end.get("recording_frame_rate") or 0) > 0:
            return float(end["recording_frame_rate"])
        if (start.get("frame_rate") or 0) > 0:
            warnings.warn(f"{self.base.name} has no mean frame rate of {device} (it did not end properly): the rate measured at the start is used",
                          stacklevel=2)
            return float(start["frame_rate"])
        raise ValueError(f"{self.base.name} has no frame rate of {device}")

    def frame_times(self, device: str):
        """The time of each frame of a camera in seconds from the start of its recording. From the camera's own clock when the driver gives
        one (the file ``<device>_t.npy``), else frame n is at n / ``frame_rate(device)``, like the samples of an oscilloscope (the arrival on
        the computer jitters). Frames the recording lost (``recording_dropped``) shift the later ones: a warning says so."""
        import warnings

        import numpy as np

        n = len(self.frames(device))
        times = self.base / f"{device}_t.npy"
        if times.exists():
            return np.load(times)[:n]  # after a crash the two files may differ by the last few frames
        end = ((self.header.get("final_state") or {}).get(device) or {}).get("state") or {}
        if (end.get("recording_dropped") or 0) > 0:
            warnings.warn(f"The recording lost {end['recording_dropped']} frames of {device}: the times of the frames after them are too early",
                          stacklevel=2)
        return np.arange(n) / self.frame_rate(device)

    def tag(self, key: str, unit: str | None = None):
        """The value of a tag; with ``unit``, a number converted into it from the unit it was typed with.

        ``rec.tag("expected_peak", "Hz")`` is 833000.0 for a tag typed as ``833 kHz``. Only SI prefixes are converted
        (``kHz`` to ``Hz``, ``mV`` to ``V``, ``us``/``µs`` to ``s``); a tag without a unit, or with one that does not
        convert, raises ``ValueError`` naming both. A missing tag raises ``KeyError``.
        """
        value = self.tags[key]
        if unit is None:
            return value
        typed = self.tag_units.get(key)
        if typed is None or not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ValueError(f"The tag {key!r} is {value!r} without a unit, so it cannot be given in {unit}")
        if typed == unit:
            return float(value)
        prefix = typed[: -len(unit)] if typed.endswith(unit) else None
        if prefix not in _SI_PREFIXES:
            raise ValueError(f"The tag {key!r} is in {typed}, which does not convert to {unit}")
        return value * _SI_PREFIXES[prefix]

    def sample_rate(self, device: str) -> float:
        """Samples per second of the streams a device wrote (its state field ``sample_rate`` at the start: an oscilloscope has it)."""
        state = self._initial().get(device)
        if state is None:
            raise KeyError(f"No device '{device}' in this recording (devices: {', '.join(self.devices)})")
        rate = state.get("sample_rate")
        if not isinstance(rate, (int, float)) or rate <= 0:
            raise KeyError(f"The device '{device}' has no sample_rate in its state: it did not write a stream with a known rate")
        return float(rate)

    def spectrum(self, device: str, channel: int | str | None = None, fft_length: int = 8192, window: str = "blackman", start_s: float = 0,
                 stop_s: float | None = None, f_min: float | None = None, f_max: float | None = None):
        """The power spectrum of a stream (``channel`` as in :meth:`channel`: its name, or 0 for the first input; left out when there is one) averaged over the whole recording (or ``start_s`` to ``stop_s``): segments of ``fft_length``
        samples with half of them overlapping, each windowed (``"blackman"``, ``"hann"``, ``"rectangular"``), as a one-sided power spectral
        density in V²/Hz (the area under a peak is its power, in V²). Returns ``(frequencies, psd)`` as numpy arrays, cut to ``f_min``..``f_max``.
        The data is read in blocks from the memory map, so a recording of any length fits. Needs numpy (name it in the procedure's header)."""
        import numpy as np

        rate = self.sample_rate(device)
        data = self.channel(device, channel)
        first = max(0, int(start_s * rate))
        last = len(data) if stop_s is None else min(len(data), int(stop_s * rate))
        if last - first < fft_length:
            raise ValueError(f"{device} channel {channel} has {last - first} samples in that time, fewer than fft_length = {fft_length}")
        windows = {"blackman": np.blackman, "hann": np.hanning, "hanning": np.hanning, "rectangular": np.ones, "none": np.ones}
        if window not in windows:
            raise ValueError(f"Unknown window '{window}' (windows: blackman, hann, rectangular)")
        w = windows[window](fft_length).astype(np.float64)
        hop = fft_length // 2
        starts = range(first, last - fft_length + 1, hop)
        total = np.zeros(fft_length // 2 + 1)
        batch = max(1, (1 << 24) // fft_length)  # about 16 M samples (128 MB as float64) at a time
        starts = list(starts)
        for i in range(0, len(starts), batch):
            chunk = starts[i:i + batch]
            block = np.asarray(data[chunk[0]:chunk[-1] + fft_length], dtype=np.float64)
            segments = np.lib.stride_tricks.sliding_window_view(block, fft_length)[::hop][: len(chunk)]
            total += (np.abs(np.fft.rfft(segments * w, axis=1)) ** 2).sum(axis=0)
        psd = total / len(starts) / (rate * (w ** 2).sum())
        psd[1:-1] *= 2  # one-sided: the negative frequencies' power
        frequencies = np.fft.rfftfreq(fft_length, 1 / rate)
        keep = np.ones(len(frequencies), bool)
        if f_min is not None:
            keep &= frequencies >= f_min
        if f_max is not None:
            keep &= frequencies <= f_max
        return frequencies[keep], psd[keep]

    def saved_spectrum(self, device: str, channel: int | str | None = None):
        """The spectrum an oscilloscope showed when the recording ended (its live average, in dBV rms: a sine of 1 V rms is 0 dBV; ``channel`` as in
        :meth:`channel`), as ``(frequencies, dbv)``: what was on the screen, not an average over the whole recording (that is :meth:`spectrum`).
        Recordings of format 1 stored another scale (10 log10(fft_length x the power spectral density)); they are converted to dBV."""
        import numpy as np

        frequencies = np.load(self._data(device, f"{device}_f.npy"))
        values = np.load(self._data(device, self._stream_file(device, "F", self._file_index(device, channel))))
        if self._format < 2 and len(frequencies) > 1:
            import warnings

            end = ((self.header.get("final_state") or {}).get(device) or {}).get("state") or {}
            window = end.get("fft_window_function") or self._initial().get(device, {}).get("fft_window_function")
            try:
                values = values + np.float32(_old_scale_to_dbv(str(window), frequencies))
            except ValueError as e:
                warnings.warn(f"{self.base.name}: the spectrum of {device} is left in its old scale (not dBV): {e}", stacklevel=2)
        return frequencies, values

    def __repr__(self) -> str:
        what = f"{len(self.events)} events, {self.duration} s" if self.kind == "recording" else "snapshot"
        return f"<{self.kind} '{self.name}': {what}{', interrupted' if self.interrupted else ''}>"


def _old_scale_to_dbv(window: str, frequencies) -> float:
    """What to add to a spectrum of format 1 (10 log10(N x one-sided PSD), the window scaled to sum(w²) = N²) to make it dBV rms:
    10 log10(ENBW x df / N), with the bin width df and N = 2 (bins - 1) from the frequencies, ENBW of the window in bins."""
    import math

    import numpy as np

    n = 2 * (len(frequencies) - 1)
    df = float(frequencies[1] - frequencies[0])
    x = 2 * np.pi * np.arange(n) / (n - 1)
    coefficients = {"rectangular": [1.0], "hann": [0.5, -0.5], "blackman": [0.42, -0.5, 0.08], "nuttall": [0.355768, -0.487396, 0.144232, -0.012604],
                    "blackman_nuttall": [0.3635819, -0.4891775, 0.1365995, -0.0106411]}.get(window.replace("-", "_"))
    if coefficients is None or not df > 0:
        raise ValueError(f"the window ({window}) or the frequencies are not known")
    w = sum(c * np.cos(k * x) for k, c in enumerate(coefficients)) if len(coefficients) > 1 else np.ones(n)
    bandwidth = n * float(np.sum(w * w)) / float(np.sum(w)) ** 2
    return 10 * math.log10(bandwidth * df / n)


def load_recording(path: str | Path) -> Recording:
    """Load a recording or snapshot: pass the ``.yaml`` file or the name without extension."""
    text = str(path)
    yaml_file = Path(text if text.endswith(".yaml") else text + ".yaml")
    base = Path(str(yaml_file)[: -len(".yaml")])
    header = _yaml_load(yaml_file.read_text(encoding="utf-8"))
    if isinstance(header.get("format"), int) and header["format"] > FORMAT:
        raise ValueError(f"{yaml_file.name} has format {header['format']}, newer than this laborchestra package reads ({FORMAT}): "
                         "pip install -U laborchestra")
    events = _read_events(base) if header.get("kind", "recording") == "recording" else []
    return Recording(base, header, events)
