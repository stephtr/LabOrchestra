"""A server started with the short PATH of a desktop app still finds the programs a user has installed."""

import json
import os
import sys

import pytest

import laborchestra
from helpers import DOTNET, PASSPHRASE, build_server, free_port, launch, stop_server

DEVICE = '''import os

from laborchestra import Device


class Looker(Device):
    state = {"path": ""}

    def connect(self):
        self.state["path"] = os.environ["PATH"]
'''


@pytest.mark.skipif(sys.platform == "win32", reason="Windows gives every program the same PATH")
def test_the_usual_install_folders_are_added_to_a_short_path_after_what_is_there(tmp_path):
    build_server()
    workspace, home = tmp_path / "workspace", tmp_path / "home"
    (workspace / "devices").mkdir(parents=True)
    (home / ".local" / "bin").mkdir(parents=True)
    (workspace / "devices" / "looker.py").write_text(DEVICE)
    (workspace / "devices.json").write_text(json.dumps({"devices": {"looker": {"file": "devices/looker.py"}}}))
    url = f"http://127.0.0.1:{free_port()}"
    short = "/usr/bin:/bin"
    process, log = launch(workspace, tmp_path / "data", url, env={"PATH": short, "HOME": str(home), "DOTNET_ROOT": os.path.dirname(os.path.realpath(DOTNET)), "DOTNET_CLI_HOME": str(home)})
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            lab.looker.wait_ready(60)
            path = lab.looker.state["path"].split(":")
        assert path[:2] == short.split(":"), path  # what was there keeps its place
        assert str(home / ".local" / "bin") in path
        if os.path.isdir("/usr/local/bin"):
            assert "/usr/local/bin" in path
        assert len(path) == len(set(path)) and all(os.path.isdir(p) for p in path)
    finally:
        stop_server(process, log, workspace, url)
