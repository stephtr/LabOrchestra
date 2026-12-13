"""The folder recordings go to: set while the server runs (from the browser), a pattern with placeholders."""

import datetime
import json
import os
import subprocess

import pytest

import laborchestra
from helpers import CSPROJ, DOTNET, PASSPHRASE, build_server, free_port, launch, stop_server, wait_for
from laborchestra import RemoteError

DEVICE = '''from laborchestra import Device


class Namer(Device):
    state = {"particle": "Petra/Ground: well..", "channels": [{"value": 3.5}], "nothing": None}
'''


def invoke(lab, method, *args):
    return lab._run(lab._async._hub.invoke(method, *args))


def lab_day() -> str:
    return (datetime.datetime.now() - datetime.timedelta(hours=4)).strftime("%Y-%m-%d")


@pytest.fixture()
def workspace(tmp_path):
    build_server()
    workspace = tmp_path / "workspace"
    (workspace / "devices").mkdir(parents=True)
    (workspace / "devices" / "namer.py").write_text(DEVICE)
    (workspace / "devices.json").write_text(json.dumps({"devices": {"namer": {"file": "devices/namer.py"}}}))
    return workspace


def started(workspace, data, **options):
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url, **options)
    lab = laborchestra.connect(url, PASSPHRASE)
    lab.namer.wait_ready(60)
    return lab, process, log, url


def record(lab, name):
    lab.start_recording(name)
    lab.stop_recording()


def test_the_folder_changes_while_the_server_runs_with_placeholders_and_everything_stays_listed(workspace, tmp_path):
    data = tmp_path / "data"
    lab, process, log, url = started(workspace, data)
    try:
        with lab:
            assert invoke(lab, "get_recording_directory")["folder"] == str(data / "recordings")
            record(lab, "before")
            pattern = str(tmp_path / "measured" / "{date}" / "{namer.particle}" / "ch_{namer.channels.0.value}")
            expected = tmp_path / "measured" / lab_day() / "Petra-Ground- well" / "ch_3.5"  # a value cannot add folders, or leave a name that Windows refuses
            preview = invoke(lab, "preview_recording_directory", pattern)
            assert preview["folder"] == str(expected) and preview["missing"] == [] and not preview["exists"] and preview["free_bytes"] > 0
            assert not (tmp_path / "measured").exists()  # looking changes nothing
            assert invoke(lab, "set_recording_directory", pattern)["pattern"] == pattern
            assert (tmp_path / "measured").is_dir() and not expected.exists()
            record(lab, "after")
            lab.take_snapshot("shot")
            assert (expected / "after.yaml").exists() and (expected / "shot.yaml").exists() and not (data / "recordings" / "after.yaml").exists()
            listed = {r["name"]: r["folder"] for r in lab.list_recordings()}
            assert listed == {"before": str(data / "recordings"), "after": str(expected), "shot": str(expected)}
            # a change while recording: that recording stays where it started
            lab.start_recording("running")
            invoke(lab, "set_recording_directory", str(tmp_path / "elsewhere"))
            lab.stop_recording()
            assert "end_time: " in (expected / "running.yaml").read_text()
            # a value that is not there never keeps someone from recording
            invoke(lab, "set_recording_directory", str(tmp_path / "x" / "{namer.nothing}_{gone.value}_{nonsense}"))
            assert invoke(lab, "get_recording_directory")["missing"] == ["namer.nothing", "gone.value", "nonsense"]
            record(lab, "anyway")
            assert (tmp_path / "x" / "namer.nothing_gone.value_nonsense" / "anyway.yaml").exists()
            invoke(lab, "set_recording_directory", str(tmp_path / "last"))
    finally:
        stop_server(process, log, workspace, url)
    lab, process, log, url = started(workspace, data)
    try:
        with lab:
            assert invoke(lab, "get_recording_directory")["pattern"] == str(tmp_path / "last")  # kept over a restart
            assert {"before", "after", "anyway"} <= {r["name"] for r in lab.list_recordings()}
    finally:
        stop_server(process, log, workspace, url)


def test_patterns_that_cannot_be_used_are_refused_with_the_reason(workspace, tmp_path):
    lab, process, log, url = started(workspace, tmp_path / "data")
    try:
        with lab:
            (tmp_path / "a-file").write_text("")
            before = invoke(lab, "get_recording_directory")["pattern"]
            root = os.path.abspath(os.sep)
            for pattern, why in [("", "Give a folder"), ("relative/folder", "full path"), (str(tmp_path / "{date"), "placeholder is written"),
                                 (str(tmp_path / "{date}}"), "placeholder is written"), (root + "{date}", "before the first placeholder"), (str(tmp_path / "a-file" / "sub"), "cannot write")]:
                with pytest.raises(RemoteError, match=why):
                    invoke(lab, "set_recording_directory", pattern)
                if "cannot write" not in why:
                    assert why in invoke(lab, "preview_recording_directory", pattern)["problem"]
            assert invoke(lab, "get_recording_directory")["pattern"] == before
            assert invoke(lab, "preview_recording_directory", "~/Data")["folder"] == os.path.join(os.path.expanduser("~"), "Data")
    finally:
        stop_server(process, log, workspace, url)


def test_a_recording_that_a_crash_interrupted_in_an_earlier_folder_is_still_repaired(workspace, tmp_path):
    data = tmp_path / "data"
    lab, process, log, url = started(workspace, data)
    invoke(lab, "set_recording_directory", str(tmp_path / "first"))
    lab.start_recording("cut_off")
    invoke(lab, "set_recording_directory", str(tmp_path / "second"))
    process.kill()
    process.wait(30)
    lab.close()
    lab, process, log, url = started(workspace, data)
    try:
        with lab:
            assert "interrupted: true" in (tmp_path / "first" / "cut_off.yaml").read_text()
            assert [(r["name"], r["interrupted"]) for r in lab.list_recordings()] == [("cut_off", True)]
    finally:
        stop_server(process, log, workspace, url)


def test_it_is_saved_in_config_json_and_a_folder_given_at_the_start_cannot_be_changed(workspace, tmp_path):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"version": 1, "recordings_dir": str(tmp_path / "from-config"), "history_interval_s": 5, "recording_numbering": False}))
    lab, process, log, url = started(workspace, tmp_path / "data", env={"LABORCHESTRA_CONFIG_FILE": str(config)})
    try:
        with lab:
            assert invoke(lab, "get_recording_directory")["pattern"] == str(tmp_path / "from-config")
            invoke(lab, "set_recording_directory", str(tmp_path / "chosen" / "{year}"))
    finally:
        stop_server(process, log, workspace, url)
    saved = json.loads(config.read_text())
    assert saved["recordings_dir"] == str(tmp_path / "chosen" / "{year}") and saved["history_interval_s"] == 5  # the other settings stay
    lab, process, log, url = started(workspace, tmp_path / "data", env={"LABORCHESTRA_RECORDINGS_DIR": str(tmp_path / "pinned")})
    try:
        with lab:
            info = invoke(lab, "get_recording_directory")
            assert info["pattern"] == str(tmp_path / "pinned") and "recordings_dir" in info["fixed"]
            with pytest.raises(RemoteError, match="cannot be changed here"):
                invoke(lab, "set_recording_directory", str(tmp_path / "no"))
    finally:
        stop_server(process, log, workspace, url)
