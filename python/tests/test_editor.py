"""A device that runs in an editor (``laborchestra dev``): the server's own worker steps aside, the device runs in the process that started it
(so a debugger can stop in it and its errors appear in that terminal), and the server's worker comes back when that process ends, also when
it is killed. Real server, real processes."""

import json
import os
import signal
import subprocess
import sys
import threading
import time

import psutil
import pytest

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server, wait_for
from laborchestra import RemoteError

PROBE = '''import os

from laborchestra import Device, action


class Probe(Device):
    greeting = "none"
    state = {"pid": 0, "greeting": "", "count": 0}

    def connect(self):
        self.state["pid"] = os.getpid()
        self.state["greeting"] = self.greeting

    @action
    def bump(self):
        self.state["count"] += 1

    @action
    def boom(self):
        raise RuntimeError("boom in the editor")

    def run(self):
        while self.running:
            self.sleep(0.2)
'''


class Editor:
    """``laborchestra dev`` started as a user (or an editor's debug configuration) does, with what it prints kept."""

    def __init__(self, server, *arguments):
        self.output = []
        self.process = subprocess.Popen(
            [sys.executable, "-u", "-m", "laborchestra.dev", *arguments, "--url", server.url, "--token", PASSPHRASE],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=server.workspace,
        )
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.process.stdout:
            self.output.append(line)

    @property
    def text(self):
        return "".join(self.output)

    def pids(self):
        """This process and what it started (``laborchestra dev`` runs the device in the device's own environment, which on Windows is another process)."""
        try:
            return {self.process.pid, *(c.pid for c in psutil.Process(self.process.pid).children(recursive=True))}
        except psutil.NoSuchProcess:
            return {self.process.pid}

    def stop(self):
        for pid in self.pids() - {self.process.pid}:
            try:
                psutil.Process(pid).kill()
            except psutil.NoSuchProcess:
                pass
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(10)


class Server:
    def __init__(self, url, workspace, data):
        self.url, self.workspace, self.data = url, workspace, data
        self.lab = None

    def devices(self):
        return self.lab._run(self.lab._async._hub.invoke("list_devices"))

    def device(self, id="probe"):
        return self.devices()[id]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    build_server()
    workspace, data = tmp_path_factory.mktemp("ws"), tmp_path_factory.mktemp("data")
    (workspace / "devices").mkdir()
    (workspace / "devices" / "probe.py").write_text(PROBE)
    (workspace / "devices.json").write_text(json.dumps({"version": 1, "devices": {
        "probe": {"file": "devices/probe.py", "config": {"greeting": "hello"}},
        "scope": {"driver": "simulated_oscilloscope"},
        "elsewhere": {"remote": True},
    }}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url)
    result = Server(url, workspace, data)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            result.lab = lab
            lab.probe.wait_ready(60)
            yield result
    finally:
        print(stop_server(process, log, workspace, url))


@pytest.fixture()
def editor(server):
    started = []

    def start(*arguments):
        started.append(Editor(server, *arguments))
        return started[-1]

    yield start
    for e in started:
        e.stop()
    # whatever happened, the server's own worker is back before the next test
    wait_for(lambda: not server.device()["in_editor"] and server.device()["status"] == "ready", 30, "the server's worker to be back")


def in_editor(server, editor=None):
    info = server.device()
    return info["in_editor"] and info["status"] == "ready" and (editor is None or info["state"]["pid"] in editor.pids())


def test_the_device_runs_in_the_editors_process_and_the_servers_worker_comes_back_when_it_is_killed(server, editor):
    before = server.device()["state"]["pid"]
    running = editor("devices/probe.py")
    wait_for(lambda: in_editor(server, running), 60, f"the device to run in the editor (editor pid {running.process.pid}, output {running.text!r}, device {server.device()})")
    state = server.device()["state"]
    assert state["greeting"] == "hello"  # its options, as the server has them
    assert not psutil.pid_exists(before) or psutil.Process(before).status() == psutil.STATUS_ZOMBIE  # the worker of the server stepped aside
    server.lab.probe.bump()  # and it is the device, for everything else
    assert server.device()["state"]["count"] == 1

    with pytest.raises(laborchestra.LabOrchestraError, match="runs in an editor"):
        server.lab.probe.restart()  # nothing starts a second copy of the device
    again = editor("devices/probe.py")  # nor can another editor take it
    assert again.process.wait(60) == 2 and "runs in an editor already" in again.text

    running.process.kill()  # what the stop button of a debugger does: no goodbye
    running.process.wait(10)  # (the editor that started it collects it, too: a process nobody has collected still "exists")
    wait_for(lambda: not server.device()["in_editor"] and server.device()["status"] == "ready", 30, "the server's worker to come back")
    assert server.device()["state"]["pid"] not in (running.process.pid, before) and server.device()["state"]["count"] == 0


@pytest.mark.skipif(sys.platform == "win32", reason="a console program is stopped with Ctrl+C there, not with a signal")
def test_an_error_of_the_device_appears_in_the_terminal_that_runs_it(server, editor):
    running = editor("devices/probe.py")
    wait_for(lambda: in_editor(server, running), 60, "the device to run in the editor")
    with pytest.raises(RemoteError, match="boom in the editor"):
        server.lab.probe.boom()  # the caller gets it ...
    wait_for(lambda: "boom in the editor" in running.text, 10, "the error in the editor's output")
    assert "Traceback" in running.text and "in boom" in running.text  # ... and so does the developer, with the line
    running.process.send_signal(signal.SIGINT)  # Ctrl+C in that terminal
    assert running.process.wait(30) == 0
    wait_for(lambda: not server.device()["in_editor"], 30, "the server's worker to come back")


@pytest.mark.skipif(sys.platform == "win32", reason="ended with a signal, which Windows does not have for a console program")
def test_stop_editing_on_the_server_ends_the_editors_process_too(server, editor):
    running = editor("devices/probe.py")
    wait_for(lambda: in_editor(server, running), 60, "the device to run in the editor")
    server.lab._run(server.lab._async._hub.invoke("end_editor_session", "probe"))
    assert running.process.wait(30) == 0 and "ended on the server" in running.text
    wait_for(lambda: not server.device()["in_editor"] and server.device()["state"]["pid"] != running.process.pid, 30, "the server's worker to come back")


def test_what_cannot_run_in_an_editor_says_why(server, editor):
    nothing = editor("devices/not_a_device.py")
    assert nothing.process.wait(60) == 2 and "is not a device of this server" in nothing.text
    for device, why in [("scope", "runs inside the server"), ("elsewhere", "runs on another machine")]:
        refused = editor("--id", device)
        assert refused.process.wait(60) == 2 and why in refused.text, refused.text
    # a file that two devices use needs to be told which
    server.lab.add_device("probe_twin", file="devices/probe.py")
    try:
        ambiguous = editor("devices/probe.py")
        assert ambiguous.process.wait(60) == 2 and "probe, probe_twin" in ambiguous.text
    finally:
        server.lab.remove_device("probe_twin")


def test_debug_configurations_for_vscode_are_written_and_a_file_with_comments_is_left_alone(server):
    # what the server does by itself after a start and a change of devices.json (WorkspaceFiles, switched off in the tests), at a known moment
    def setup_vscode():
        return server.lab._run(server.lab._async._hub.invoke("setup_vscode"))

    launch_json = server.workspace / ".vscode" / "launch.json"
    setup_vscode()
    written = json.loads(launch_json.read_text())
    entry = next(c for c in written["configurations"] if c["name"] == "LabOrchestra: debug probe")
    assert [c["name"] for c in written["configurations"]] == ["LabOrchestra: debug probe"]  # not for the C# device, nor the remote one
    assert entry["module"] == "laborchestra.dev" and entry["args"] == ["${workspaceFolder}/devices/probe.py", "--id", "probe"]
    assert entry["python"] == sys.executable and entry["type"] == "debugpy" and entry["console"] == "integratedTerminal"

    # the other configurations of a plain JSON file stay, and ours are replaced, not added again
    written["configurations"].insert(0, {"name": "My own", "type": "node", "request": "launch"})
    launch_json.write_text(json.dumps(written))
    setup_vscode()
    names = [c["name"] for c in json.loads(launch_json.read_text())["configurations"]]
    assert names == ["My own", "LabOrchestra: debug probe"]

    # VS Code allows comments in the file; rewriting would lose them, so it is not rewritten
    commented = '// my notes\n{"version": "0.2.0", "configurations": []}\n'
    launch_json.write_text(commented)
    with pytest.raises(RemoteError, match="was not changed") as refused:
        setup_vscode()
    assert "LabOrchestra: debug probe" in str(refused.value)
    assert launch_json.read_text() == commented
