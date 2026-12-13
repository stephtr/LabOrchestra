"""The demo setup: an empty workspace can load simulated instruments, a dashboard and a procedure with one click."""

import json

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server, wait_for


def test_the_demo_setup_fills_an_empty_workspace_once(tmp_path):
    build_server()
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    workspace.mkdir()
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            call = lambda method, *args: lab._run(lab._async._hub.invoke(method, *args))
            result = call("load_demo")
            assert {"acq", "pressure", "turbo", "waveplates", "rf"} <= set(result["devices"])
            devices = json.loads((workspace / "devices.json").read_text())["devices"]
            assert devices["waveplates"]["driver"] == "thorlabs_elliptec"  # the shipped drivers are used in place, named like C# drivers
            assert (workspace / "devices" / "demo_pressure.py").exists() and not (workspace / "devices" / "thorlabs_elliptec.py").exists()
            assert (workspace / "views" / "dashboard.json").exists() and (workspace / "procedures" / "detuning_scan.py").exists()
            lab.pressure.wait_ready(60)
            wait_for(lambda: all(d["status"] == "ready" for d in call("list_devices").values()), 90, "all demo devices to be ready")
            try:
                call("load_demo")
                raise AssertionError("the demo is only for an empty workspace")
            except Exception as e:
                assert "devices already" in str(e)
    finally:
        stop_server(process, log, workspace, url)
