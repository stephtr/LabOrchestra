"""A running recording is not interrupted: a device that restarts by itself (auto_restart) waits for it to end, and a restart that somebody asks
for is refused until the recording has been stopped."""

import json
import os
import time

import pytest

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server, wait_for
from laborchestra import RemoteError

DEVICE = '''import os

from laborchestra import Device


class Gauge(Device):
    state = {"pid": 0}

    def connect(self):
        self.state["pid"] = os.getpid()

    def run(self):
        while self.running:
            self.sleep(0.2)
'''


def test_a_recording_is_not_cut_by_a_restart(tmp_path):
    build_server()
    workspace, data = tmp_path / "ws", tmp_path / "data"
    (workspace / "devices").mkdir(parents=True)
    file = workspace / "devices" / "gauge.py"
    file.write_text(DEVICE)
    (workspace / "devices.json").write_text(json.dumps({"version": 1, "devices": {"gauge": {"file": "devices/gauge.py", "auto_restart": True}}}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            lab.gauge.wait_ready(60)
            first = lab.gauge.state["pid"]
            lab.start_recording("measurement")

            time.sleep(1.1)  # (the time of the file is what is looked at)
            file.write_text(DEVICE + "\n# changed during the recording\n")
            wait_for(lambda: lab._run(lab._async._hub.invoke("list_devices"))["gauge"]["changed"], 20, "the change of the file to be noticed")
            with pytest.raises(RemoteError, match="A recording is going on"):
                lab.restart_device("gauge")  # asked for by a person: refused
            time.sleep(5)  # and it does not restart by itself either
            assert lab.gauge.state["pid"] == first and lab.gauge.status == "ready"

            lab.stop_recording()
            wait_for(lambda: lab.gauge.status == "ready" and lab.gauge.state["pid"] != first, 30, "the device to restart after the recording")
            assert not lab._run(lab._async._hub.invoke("list_devices"))["gauge"]["changed"]
            lab.restart_device("gauge")  # no recording: as before
    finally:
        print(stop_server(process, log, workspace, url))
