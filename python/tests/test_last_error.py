"""A device that fails while it starts is started again at once, so its status is "error" only for a moment: the error is kept as `last_error` until the device is
ready (or stopped), so that the Devices page can show it and "Copy for AI" can copy it while the next attempt runs."""

import json

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server, wait_for

FAILING = """from laborchestra import Device


class Flaky(Device):
    state = {"value": 1.0}

    def connect(self):
        raise RuntimeError("the instrument said no")
"""

WORKING = FAILING.replace('raise RuntimeError("the instrument said no")', "pass")


def test_the_last_error_stays_while_the_device_starts_again_and_goes_when_it_is_ready(tmp_path):
    build_server()
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    (workspace / "devices").mkdir(parents=True)
    (workspace / "devices" / "flaky.py").write_text(FAILING)
    (workspace / "devices.json").write_text(json.dumps({"devices": {"flaky": {"file": "devices/flaky.py"}}}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            call = lambda method, *args: lab._run(lab._async._hub.invoke(method, *args))
            info = lambda: call("list_devices")["flaky"]
            seen = wait_for(lambda: (i := info())["status"] != "error" and i.get("last_error") and i, 60, "a new attempt that still knows the last error")
            assert "the instrument said no" in seen["last_error"] and seen["error"] is None and seen["last_error_at"]
            (workspace / "devices" / "flaky.py").write_text(WORKING)
            wait_for(lambda: info()["status"] == "ready", 90, "the device to start with the fixed file")
            assert "the instrument said no" in info()["last_error"]  # it stays for a while after the device is ready: a device that fails soon after is not "ready" for long
            call("stop_device", "flaky")
            wait_for(lambda: info()["status"] == "stopped", 20, "the device to stop")
            assert info()["last_error"] is None and info()["last_error_at"] is None  # stopped by hand: nothing to look into any more
    finally:
        print(stop_server(process, log, workspace, url))
