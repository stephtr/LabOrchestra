"""A device that needs a 32-bit Python (a vendor DLL that exists only as 32-bit): the `python` option names the interpreter and the device runs in it.

Runs only where a 32-bit Python exists: set LABORCHESTRA_TEST_PYTHON32 to its python.exe (CI does this on Windows). Needs uv and network access."""

import json
import os
import shutil
from pathlib import Path

import pytest

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server, wait_for
from test_environments import explain, uv_path

PYTHON32 = os.environ.get("LABORCHESTRA_TEST_PYTHON32")

DEVICE = '''import ctypes
import struct
import sys

from laborchestra import Device, action


class Narrow(Device):
    state = {"bits": 0, "executable": ""}

    def connect(self):
        self.state["bits"] = struct.calcsize("P") * 8
        self.state["executable"] = sys.executable
        ctypes.sizeof(ctypes.c_void_p)  # the foreign function interface a vendor DLL goes through

    @action
    def pointer_bytes(self) -> int:
        return ctypes.sizeof(ctypes.c_void_p)
'''


@pytest.mark.skipif(not PYTHON32 or not Path(PYTHON32).exists(), reason="no 32-bit Python (LABORCHESTRA_TEST_PYTHON32)")
def test_a_device_runs_in_a_32_bit_python_named_by_the_python_option(tmp_path):
    build_server()
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    (workspace / "devices").mkdir(parents=True)
    (workspace / "devices" / "narrow.py").write_text(DEVICE)
    (workspace / "devices.json").write_text(json.dumps({"devices": {"narrow": {"file": "devices/narrow.py", "python": PYTHON32}}}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url, python=None, env={"LABORCHESTRA_UV": uv_path()})
    try:
        with laborchestra.connect(url, PASSPHRASE, timeout=30) as lab:
            try:
                wait_for(lambda: lab.narrow.status == "ready", 180, "the device to be ready in the 32-bit Python")
            except AssertionError as e:
                raise AssertionError(f"{e}\n{explain(lab, 'narrow')}") from None
            assert lab.narrow.state["bits"] == 32
            assert lab.narrow.pointer_bytes() == 4
            assert str(data / "envs") in lab.narrow.state["executable"]  # an environment made from that interpreter
    finally:
        print(stop_server(process, log, workspace, url))
