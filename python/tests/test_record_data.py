"""A device that is only watched: with record_data off, a recording takes no data of it (its state is still recorded), and the switch is
kept across a restart."""

import json
import time

import pytest

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server, wait_for


def test_a_watched_camera_is_left_out_of_the_recording_of_the_oscilloscope(tmp_path):
    build_server()
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    workspace.mkdir()
    devices = {"osc": {"driver": "simulated_oscilloscope"},
               "cam": {"driver": "simulated_camera", "config": {"width": 64, "height": 48, "frame_rate": 50}}}
    (workspace / "devices.json").write_text(json.dumps({"devices": devices}))
    url = f"http://127.0.0.1:{free_port()}"

    process, log = launch(workspace, data, url)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            lab.osc.wait_ready(30)
            lab.cam.wait_ready(30)
            assert lab.cam.state["record_data"] is True and lab.osc.state["record_data"] is True
            lab.osc.start()
            lab.cam.start()
            wait_for(lambda: lab.osc.state["is_running"] and lab.cam.state["is_running"], 10)
            lab.cam.set_record_data(False)
            lab.start_recording("scope only")
            wait_for(lambda: lab.osc.state["is_recording"], 5)
            with pytest.raises(laborchestra.RemoteError, match="Not while recording"):
                lab.cam.set_record_data(True)
            lab.cam.set_exposure(5.0)  # its state is recorded all the same
            time.sleep(0.5)
            assert not lab.cam.state["is_recording"]
            lab.stop_recording()
            wait_for(lambda: not lab.osc.state["is_recording"], 5)
            lab.cam.stop()
            lab.osc.stop()
    finally:
        stop_server(process, log, workspace, url)

    folder = data / "recordings" / "scope only"
    names = {p.name for p in folder.iterdir()}
    assert "osc_C0.npy" in names and not any(n.startswith("cam") for n in names), names
    rec = laborchestra.load_recording(folder)
    assert len(rec.channel("osc", 0)) > 0
    assert rec.state_at()["cam"]["record_data"] is False
    times, values = rec.series("cam.exposure")
    assert values[-1] == 5.0
    with pytest.raises(FileNotFoundError, match="record_data was off"):
        rec.frames("cam")

    # kept across a restart
    process, log = launch(workspace, data, url)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            lab.cam.wait_ready(30)
            assert lab.cam.state["record_data"] is False
    finally:
        stop_server(process, log, workspace, url)
