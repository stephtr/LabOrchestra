"""A worker that keeps a processor core busy is marked for the Devices page and reported once in the device's log; the mark goes when it calms down.
(The memory mark works the same way and has no test: it would need a gigabyte.)"""

import json

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server, wait_for

BUSY = """from laborchestra import Device, action


class Busy(Device):
    state = {"value": 1.0}

    def run(self):
        while self.running:
            if self.state["value"] > 1.5:
                self.sleep(0.2)
            else:
                sum(range(10000))  # no pause

    @action
    def calm_down(self):
        self.state["value"] = 2.0
"""


def test_a_busy_worker_is_marked_and_reported_once_and_the_mark_goes_when_it_calms_down(tmp_path):
    build_server()
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    (workspace / "devices").mkdir(parents=True)
    (workspace / "devices" / "busy.py").write_text(BUSY)
    (workspace / "devices.json").write_text(json.dumps({"devices": {"busy": {"file": "devices/busy.py"}}}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url, env={"LABORCHESTRA_RESOURCE_WINDOW_S": "3", "LABORCHESTRA_RESOURCE_INTERVAL_S": "0.5"})
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            call = lambda method, *args: lab._run(lab._async._hub.invoke(method, *args))
            info = lambda: call("list_devices")["busy"]
            marked = wait_for(lambda: (i := info()).get("resources") and i["resources"]["high_cpu"] and i, 90, "the busy worker to be marked")
            assert marked["resources"]["cpu_cores"] >= 0.9 and not marked["resources"]["high_memory"]
            warnings = [e for e in call("get_logs", "device:busy", None, 0, 200) if "processor core" in e["message"] and e["level"] == "WARNING"]
            assert len(warnings) == 1
            lab.busy.calm_down()
            wait_for(lambda: not info().get("resources"), 60, "the mark to go when the worker sleeps")
            assert any("no longer keeps" in e["message"] for e in call("get_logs", "device:busy", None, 0, 200))
    finally:
        print(stop_server(process, log, workspace, url))


def test_a_file_that_asks_for_arrays_is_warned_at_the_start_when_its_environment_has_no_numpy(tmp_path, monkeypatch, caplog):
    import importlib.util

    from laborchestra import worker

    path = tmp_path / "svc.py"
    path.write_text("def f(lab):\n    return lab.scope.get_fft(0, 0, 0)\n")
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a: None if name == "numpy" else real(name, *a))
    worker._warn_without_numpy(str(path))
    assert 'dependencies = ["numpy"]' in caplog.text and "get_fft" in caplog.text
    caplog.clear()
    monkeypatch.setattr(importlib.util, "find_spec", real)  # numpy is there (the test environment has it)
    worker._warn_without_numpy(str(path))
    assert not caplog.text
