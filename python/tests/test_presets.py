"""Numbered recordings, the shipped timed recording, and presets of procedures."""

import json
import time

import pytest

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server, wait_for
from laborchestra import RemoteError

PROCEDURES = '''from laborchestra import procedure


@procedure(devices=[])
async def label(lab, text: str, times: int = 1):
    return {"text": text * times}


@procedure(devices=[])
async def records_and_is_overtaken(lab):
    async with lab.recording("mine"):
        await lab.sleep(3)  # meanwhile a person stops it and starts another one
'''


def invoke(lab, method, *args):
    return lab._run(lab._async._hub.invoke(method, *args))


@pytest.fixture()
def server(tmp_path):
    build_server()
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    (workspace / "procedures").mkdir(parents=True)
    (workspace / "procedures" / "label.py").write_text(PROCEDURES)
    (workspace / "devices.json").write_text(json.dumps({"devices": {}}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            yield lab, workspace, data / "recordings"
    finally:
        stop_server(process, log, workspace, url)


def names(folder):
    return sorted(p.stem for p in folder.glob("*.yaml"))


def test_recordings_and_snapshots_are_numbered_on_in_their_folder(server, tmp_path):
    lab, _, folder = server
    assert lab.get_recording()["numbering"] is False  # the tests' setting
    invoke(lab, "set_recording_numbering", True)
    assert lab.get_recording()["numbering"] is True
    assert lab.start_recording("scan")["name"] == "1 scan"
    lab.stop_recording()
    assert lab.take_snapshot("shot")["name"] == "2 shot"
    assert lab.start_recording("")["name"] == "3"  # a number is name enough
    lab.stop_recording()
    (folder / "41 by hand.txt").write_text("")  # any entry that starts with a number counts, as before
    (folder / "2024-data").mkdir()  # not a number of ours: no space or dot after it
    assert invoke(lab, "get_recording_directory")["next_number"] == 42
    year = time.strftime("%Y", time.localtime(time.time() - 4 * 3600))  # the lab's day ends at 4
    assert lab.start_recording("{label_that_is_gone.name} {year}")["name"] == f"42 label_that_is_gone.name {year}"
    lab.discard_recording()
    assert lab.start_recording("scan")["name"] == "42 scan"  # a discarded one gives its number back
    lab.stop_recording()
    invoke(lab, "set_recording_directory", str(tmp_path / "next-day"))
    assert lab.take_snapshot("fresh")["name"] == "1 fresh"  # every folder counts for itself
    invoke(lab, "set_recording_numbering", False)
    with pytest.raises(RemoteError, match="A name consists of"):
        lab.start_recording("")


def test_the_shipped_timed_recording_records_for_its_time_and_ends_early_when_stopped_by_hand(server):
    lab, _, folder = server
    listed = {p["name"]: p for p in lab.list_procedures() if "name" in p}
    assert listed["timed_recording"]["builtin"] is True and listed["label"]["builtin"] is False
    run = lab.wait_for_run(lab.start_procedure("timed_recording", duration_s=2, name="two_seconds")["id"], 90)
    assert run["status"] == "finished" and run["result"] == {"ended_early": False}, run
    header = (folder / "two_seconds.yaml").read_text()
    duration = float(header.split("duration_s: ")[1].split()[0])
    assert 1.9 <= duration < 8, duration
    assert run["progress"]["done"] == 2 == run["progress"]["total"]
    run = lab.start_procedure("timed_recording", duration_s=60, name="stopped")
    wait_for(lambda: lab.get_recording().get("name") == "stopped", 60)
    lab.stop_recording()
    done = lab.wait_for_run(run["id"], 60)
    assert done["status"] == "finished" and done["result"] == {"ended_early": True}, done
    run = lab.wait_for_run(lab.start_procedure("timed_recording", duration_s=1)["id"], 90)  # no name, no numbers: it makes one up
    assert run["status"] == "finished" and any(n.startswith("recording_") for n in names(folder))


def test_a_recording_block_never_ends_a_recording_it_did_not_start(server):
    lab, _, folder = server
    run = lab.start_procedure("records_and_is_overtaken")
    wait_for(lambda: lab.get_recording().get("name") == "mine", 60)
    lab.stop_recording()
    lab.start_recording("someone_elses")
    done = lab.wait_for_run(run["id"], 60)
    assert done["status"] == "finished", done
    assert lab.get_recording()["name"] == "someone_elses"  # still going
    lab.stop_recording()


def test_presets_are_shipped_saved_in_the_workspace_and_started_with_one_call(server):
    lab, workspace, folder = server
    shipped = {p["id"]: p for p in lab.list_presets()}
    assert shipped["record_5_min"] == {**shipped["record_5_min"], "procedure": "timed_recording", "params": {"duration_s": 300}, "builtin": True, "missing": [], "procedure_title": "Timed recording", "error": None}
    assert not (workspace / "presets.json").exists()
    lab.save_preset("twice", "label", title="Say it twice", times=2)
    twice = next(p for p in lab.list_presets() if p["id"] == "twice")
    assert twice["missing"] == ["text"] and twice["builtin"] is False and twice["params"] == {"times": 2}  # the required one is asked at the start
    saved = json.loads((workspace / "presets.json").read_text())
    assert saved == {"version": 1, "presets": {"twice": {"title": "Say it twice", "procedure": "label", "params": {"times": 2}}}}
    run = lab.wait_for_run(lab.start_preset("twice", text="ab")["id"], 60)
    assert run["status"] == "finished" and run["result"] == {"text": "abab"} and run["preset"] == "twice"
    run = lab.wait_for_run(lab.start_preset("twice", text="x", times=3)["id"], 60)  # what is given replaces the preset's value
    assert run["result"] == {"text": "xxx"}
    failed = lab.wait_for_run(lab.start_preset("twice")["id"], 60, check=False)
    assert failed["status"] == "failed" and "'text' is required" in failed["error"]["message"]
    # a shipped preset can be replaced and removed; a hand edit shows up; a broken file hides only the workspace's presets and is not overwritten
    lab.save_preset("record_30_s", "timed_recording", title="Half a minute", duration_s=31)
    assert next(p for p in lab.list_presets() if p["id"] == "record_30_s")["title"] == "Half a minute"
    lab.delete_preset("record_30_s")
    lab.delete_preset("twice")
    assert {"record_30_s", "twice"}.isdisjoint(p["id"] for p in lab.list_presets())
    # an id may start with a digit: "Save as preset…" makes 500_khz_detuning from "500 kHz detuning"
    (workspace / "presets.json").write_text(json.dumps({"presets": {"orphan": {"procedure": "nothing", "params": {}}, "500_khz": {"procedure": "label", "params": {}}}}))
    listed = {p["id"]: p for p in lab.list_presets()}
    assert listed["orphan"]["error"] == "There is no procedure 'nothing'" and "500_khz" in listed
    (workspace / "presets.json").write_text("{broken")
    listing = invoke(lab, "list_presets")
    assert "is not valid" in listing["problem"] and any(p["id"] == "record_1_min" for p in listing["presets"])
    with pytest.raises(RemoteError, match="is not valid"):
        lab.save_preset("new_one", "label", text="a")
    assert (workspace / "presets.json").read_text() == "{broken"
    for bad, why in [("Bad Id", "snake_case"), ("fine", "title")]:
        (workspace / "presets.json").write_text('{"presets": {}}')
        with pytest.raises(RemoteError, match=why):
            invoke(lab, "save_preset", bad, "" if why == "title" else "T", "label", {})
