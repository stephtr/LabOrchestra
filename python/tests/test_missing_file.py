"""A device whose file is removed or renamed: the Devices page says so while it runs, and it does not start again into an unclear error."""

import json

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server, wait_for

DEVICE = """from laborchestra import Device, action


class Thing(Device):
    state = {"value": 1.0}

    @action
    def get_value(self) -> float:
        return self.state["value"]
"""


def test_a_removed_or_renamed_device_file_is_noticed_and_comes_back_when_restored(tmp_path):
    build_server()
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    (workspace / "devices").mkdir(parents=True)
    (workspace / "devices" / "thing.py").write_text(DEVICE)
    (workspace / "devices.json").write_text(json.dumps({"devices": {"thing": {"file": "devices/thing.py"}}}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            call = lambda method, *args: lab._run(lab._async._hub.invoke(method, *args))
            info = lambda: call("list_devices")["thing"]
            lab.thing.wait_ready(60)
            assert info()["file_missing"] is False
            (workspace / "devices" / "thing.py").rename(workspace / "devices" / "renamed.py")
            wait_for(lambda: info()["file_missing"] is True, 10, "the page to say that the file is missing")
            assert info()["status"] == "ready" and lab.thing.get_value() == 1.0  # it runs on what it had loaded
            assert info()["changed"] is False  # not "changed": nothing to restart into
            (workspace / "devices" / "renamed.py").rename(workspace / "devices" / "thing.py")  # restored
            wait_for(lambda: info()["file_missing"] is False, 10, "the notice to go")

            (workspace / "devices" / "thing.py").unlink()
            wait_for(lambda: info()["file_missing"] is True, 10, "missing again")
            call("restart_device", "thing")  # it would start into an error: the error says what to do
            wait_for(lambda: info()["status"] == "error" and "was removed or renamed" in (info()["error"] or ""), 30, "an error that says what happened")
            assert "devices/thing.py" in info()["error"] and "devices.json" in info()["error"]
    finally:
        print(stop_server(process, log, workspace, url))
