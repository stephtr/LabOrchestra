import json

import pytest
import yaml

from laborchestra import load_recording
from laborchestra.recording import Recording

HEADER = {
    "format": 1,
    "kind": "recording",
    "name": "run 1.5",
    "start_time": "2026-11-24T12:00:00.000Z",
    "tags": {"detuning": 1.5},
    "devices": {
        "pressure": {"class": "Gauge", "status": "ready", "state": {"channels": [{"pressure": 1.0e-2}, {"pressure": 2.0e-8}]}},
        "name_tag": {"class": "Name", "status": "ready", "state": {"name": "Ada"}},
    },
}
EVENTS = [
    {"t": 1.0, "device": "pressure", "by": "device", "set": {"channels.1.pressure": 3.0e-8}},
    {"t": 2.0, "device": "pressure", "by": "script", "action": "set_pressure", "args": [0, 1]},
    {"t": 2.1, "device": "pressure", "by": "script", "set": {"channels.0.pressure": 1}},
    {"t": 3.0, "device": "pressure", "by": "supervisor", "status": "error", "error": "gone"},
    {"t": 4.0, "device": "pressure", "by": "device", "state": {"channels": [{"pressure": 5.0}]}},
    {"t": 5.0, "device": "name_tag", "by": "ui", "set": {"name": "Grace"}},
]


def write(tmp_path, events_text, header=HEADER, name="run 1.5"):
    (tmp_path / f"{name}.yaml").write_text(yaml.safe_dump(header))
    (tmp_path / name).mkdir()
    (tmp_path / name / "events.json").write_text(events_text)
    return tmp_path / name


def finished(events):
    return "[\n" + ",".join(json.dumps(e) + "\n" for e in events) + "]\n"


def test_reads_header_events_and_reconstructs_states(tmp_path):  # format 1
    rec = load_recording(write(tmp_path, finished(EVENTS)))  # a name with a dot is not an extension
    assert rec.tags == {"detuning": 1.5} and rec.kind == "recording" and not rec.interrupted
    assert rec.start_time.year == 2026 and rec.start_time.tzinfo is not None and rec.end_time is None
    assert sorted(rec.devices) == ["name_tag", "pressure"] and rec.duration == 5.0

    assert rec.state_at(0)["pressure"]["channels"][1]["pressure"] == 2.0e-8
    assert rec.state_at(1.5)["pressure"]["channels"][1]["pressure"] == 3.0e-8
    assert rec.state_at(2.5)["pressure"]["channels"][0]["pressure"] == 1
    assert rec.state_at()["pressure"] == {"channels": [{"pressure": 5.0}]}  # replaced as a whole
    assert rec.state_at(4.5)["name_tag"]["name"] == "Ada" and rec.state_at()["name_tag"]["name"] == "Grace"


def test_series_has_the_start_value_and_every_change(tmp_path):
    rec = load_recording(write(tmp_path, finished(EVENTS)))
    t, v = rec.series("pressure.channels.1.pressure")
    assert list(t) == [0.0, 1.0, 4.0] and list(v) == [2.0e-8, 3.0e-8, None]  # gone after the replacement
    t, v = rec.series("name_tag.name")
    assert list(t) == [0.0, 5.0] and list(v) == ["Ada", "Grace"]
    with pytest.raises(KeyError, match="No device"):
        rec.series("nothing.x")


def test_changes_can_be_filtered_by_device_and_cause(tmp_path):
    rec = load_recording(write(tmp_path, finished(EVENTS)))
    assert [e["t"] for e in rec.changes(by="script")] == [2.0, 2.1]
    assert [e["t"] for e in rec.changes(device="name_tag")] == [5.0]
    assert [e["t"] for e in rec.changes(by="ui")] == [5.0]


def test_a_recording_that_was_cut_off_is_read_up_to_the_last_complete_event(tmp_path):
    cut = "[\n" + ",".join(json.dumps(e) + "\n" for e in EVENTS[:3]) + ',{"t": 2.5, "device": "pres'
    header = {**HEADER, "interrupted": True}
    rec = load_recording(write(tmp_path, cut, header))
    assert rec.interrupted and len(rec.events) == 3 and rec.duration == 2.1
    assert rec.state_at()["pressure"]["channels"][0]["pressure"] == 1


LINES = [  # format 2: one line per field, a new object or list empty before its fields
    {"t": 1.0, "kind": "value", "device": "pressure", "field": "channels.1.pressure", "value": 3.0e-8, "by": "device"},
    {"t": 2.0, "kind": "action", "device": "pressure", "action": "set_pressure", "args": [0, 1], "by": "script"},
    {"t": 2.1, "kind": "status", "device": "pressure", "status": "error", "error": "gone", "by": "supervisor"},
    {"t": 3.0, "kind": "removed", "device": "pressure", "field": "channels.1", "by": "device"},
    {"t": 3.0, "kind": "value", "device": "pressure", "field": "ranges", "value": {}, "by": "device"},
    {"t": 3.0, "kind": "value", "device": "pressure", "field": "ranges.0", "value": 10, "by": "device"},
    {"t": 3.5, "kind": "value", "device": "pressure", "field": "channels.1", "value": {}, "by": "device"},
    {"t": 3.5, "kind": "value", "device": "pressure", "field": "channels.1.pressure", "value": None, "by": "device"},
    {"t": 4.0, "kind": "removed", "device": "name_tag", "field": "name", "by": "ui"},
]


def test_format_2_has_a_line_per_field_and_a_cut_last_line_is_dropped(tmp_path):
    base = write(tmp_path, "", {**HEADER, "format": 2})
    (base / "events.json").unlink()
    (base / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in LINES) + '{"t": 9, "kind": "val')
    rec = load_recording(base)
    assert len(rec.events) == len(LINES) and rec.duration == 4.0
    assert rec.state_at(2.5)["pressure"]["channels"][1]["pressure"] == 3.0e-8
    assert rec.state_at(3.0)["pressure"] == {"channels": [{"pressure": 1.0e-2}], "ranges": {"0": 10}}  # an object, though its key is a number
    assert rec.state_at()["pressure"]["channels"] == [{"pressure": 1.0e-2}, {"pressure": None}]
    assert rec.state_at()["name_tag"] == {}
    t, v = rec.series("pressure.channels.1.pressure")
    assert list(t) == [0.0, 1.0, 3.0] and list(v) == [2.0e-8, 3.0e-8, None]
    assert [e["kind"] for e in rec.changes(by="script")] == ["action"]

    (tmp_path / "run 1.5.yaml").write_text(yaml.safe_dump({**HEADER, "format": 3}))
    with pytest.raises(ValueError, match="format 3, newer"):
        load_recording(base)


def test_snapshots_have_no_events(tmp_path):
    (tmp_path / "snap.yaml").write_text(yaml.safe_dump({**HEADER, "kind": "snapshot", "name": "snap", "time": "x"}))
    rec = load_recording(tmp_path / "snap")
    assert rec.kind == "snapshot" and rec.events == [] and rec.state_at()["name_tag"]["name"] == "Ada"


@pytest.mark.parametrize("fmt, first", [(2, 0), (1, 1)])  # files count from 0 since format 2, from 1 before
def test_a_stream_is_found_by_the_channel_name_of_that_recording_or_alone_without_one(tmp_path, fmt, first):
    np = pytest.importorskip("numpy")
    channels = [{"name": "reference", "label": "Reference"}, {"name": "photodiode", "label": "Photodiode"}]
    rec = Recording(tmp_path, {"format": fmt, "devices": {"osc": {"state": {"channels": channels}}}}, [])
    np.save(tmp_path / f"osc_C{first + 1}.npy", np.arange(4, dtype=np.float32))  # only the second input was on
    assert list(rec.channel("osc")) == [0, 1, 2, 3]  # the only stream: no channel needed
    assert list(rec.channel("osc", "Photodiode")) == list(rec.channel("osc", 1))
    with pytest.raises(FileNotFoundError, match=r"no stream of reference .*written: 1 \(photodiode\)"):
        rec.channel("osc", "reference")
    np.save(tmp_path / f"osc_C{first}.npy", np.zeros(4, dtype=np.float32))
    with pytest.raises(ValueError, match=r"wrote 2 streams .*say which \(0 \(reference\), 1 \(photodiode\)\)"):
        rec.channel("osc")
