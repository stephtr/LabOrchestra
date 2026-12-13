"""A number that changes all the time (a position read ten times a second) must not fill a recording's events file: floating-point values are
written at most once per `recording_float_interval_s` per field (the first change at once, then the latest value), everything else at once."""

import json
import time

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server

DEVICE = '''import random

from laborchestra import Device, action


class Stage(Device):
    state = {"position": 0.0, "steps": 0, "moving": False}

    @action
    def count(self):
        self.state["steps"] += 1

    def run(self):
        while self.running:
            self.state["position"] = random.random()  # noise in the last digits, 20 times a second
            self.sleep(0.05)
'''


def test_continuous_numbers_are_written_once_per_interval_and_discrete_changes_always(tmp_path):
    build_server()
    workspace, data = tmp_path / "ws", tmp_path / "data"
    (workspace / "devices").mkdir(parents=True)
    (workspace / "devices" / "stage.py").write_text(DEVICE)
    (workspace / "devices.json").write_text(json.dumps({"version": 1, "devices": {"stage": {"file": "devices/stage.py"}}}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url, env={"LABORCHESTRA_RECORDING_FLOAT_INTERVAL_S": "0.5", "LABORCHESTRA_RECORDINGS_DIR": str(tmp_path / "rec")})
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            lab.stage.wait_ready(60)
            name = lab.start_recording("noise")["name"]
            started = time.time()
            for _ in range(5):
                lab.stage.count()  # whole numbers: every change counts
                time.sleep(0.8)
            lab.stop_recording()
            seconds = time.time() - started
        events = [json.loads(line) for line in (tmp_path / "rec" / name / "events.jsonl").read_text().splitlines()]
        assert {e["field"] for e in events if e["by"] == "start" and e["kind"] == "value"} >= {"position", "steps"}  # the state at the start
        events = [e for e in events if e["by"] != "start"]
        positions = [e for e in events if e.get("field") == "position"]
        steps = [e for e in events if e.get("field") == "steps"]
        assert len(steps) == 5
        assert 3 <= len(positions) <= seconds / 0.5 + 3, (len(positions), seconds)  # not 20 per second
        assert [e["t"] for e in events] == sorted(e["t"] for e in events)
    finally:
        stop_server(process, log, workspace, url)
