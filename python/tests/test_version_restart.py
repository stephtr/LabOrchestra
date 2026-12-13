"""A client that stays connected while the server restarts must see the new state: the version of a device (which clients use to ignore an older snapshot than the one they
have) goes on above the one of the earlier run, it does not start from 0 again."""

import json

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server

DEVICE = """from laborchestra import Device


class Thing(Device):
    state = {"value": 1.0}
"""


def test_the_versions_of_a_new_run_are_above_those_of_the_run_before(tmp_path):
    build_server()
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    (workspace / "devices").mkdir(parents=True)
    (workspace / "devices" / "thing.py").write_text(DEVICE)
    (workspace / "devices.json").write_text(json.dumps({"devices": {"thing": {"file": "devices/thing.py"}}}))
    versions = []
    for _ in range(2):
        url = f"http://127.0.0.1:{free_port()}"
        process, log = launch(workspace, data, url)
        try:
            with laborchestra.connect(url, PASSPHRASE) as lab:
                lab.thing.wait_ready(60)
                versions.append(lab._run(lab._async._hub.invoke("list_devices"))["thing"]["version"])
        finally:
            print(stop_server(process, log, workspace, url))
    assert versions[1] > versions[0], versions
