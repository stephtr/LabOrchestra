"""The tray app, without its windows: ``LabOrchestra --command ...`` uses the same code as the menu to start, watch and stop a real server."""

import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

import laborchestra
from helpers import CSPROJ, DOTNET, ROOT, build_server, exclusive, free_port, wait_for

TRAY = ROOT / "desktop" / "LabOrchestra.Tray"
TRAY_DLL = TRAY / "bin" / "Release" / "net11.0" / "LabOrchestra.dll"
SERVER_DLL = CSPROJ.parent / "bin" / "Release" / "net11.0" / "LabOrchestra.Server.dll"


@pytest.fixture(scope="module")
def built():
    build_server()
    with exclusive("tray-build"):  # test_tray and test_updates build it, and parallel workers must not build into one folder at once
        done = subprocess.run([DOTNET, "build", str(TRAY), "-c", "Release", "-v", "q", "--nologo"], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr


def clean_environment(**more):
    return {**{k: v for k, v in os.environ.items() if not k.startswith("LABORCHESTRA_")}, **more}


class Tray:
    def __init__(self, folder, port=None):
        self.url = f"http://127.0.0.1:{port or free_port()}"
        self.folder = folder
        self.config = folder / "config.json"
        self.config.write_text(json.dumps({"version": 1, "urls": self.url, "workspace": "ws", "recordings_dir": "rec", "data_dir": "data", "recording_numbering": False}))

    def arguments(self, command):
        return [DOTNET, str(TRAY_DLL), "--command", command, "--config", str(self.config), "--server", str(SERVER_DLL)]

    def run(self, command, ok=True, folder=None, **env):
        done = subprocess.run([*self.arguments(command), *(["--folder", folder] if folder else [])], capture_output=True, text=True, timeout=120, env=clean_environment(**env))
        assert (done.returncode == 0) == ok, f"{command}: {done.returncode}\n{done.stdout}\n{done.stderr}"
        return done.stdout.strip() if ok else done.stderr.strip()

    def status(self):
        return json.loads(self.run("status"))

    def passphrase(self):
        return (self.folder / "data" / "passphrase").read_text().strip()


@pytest.fixture()
def tray(built, tmp_path):
    tray = Tray(tmp_path)
    yield tray
    subprocess.run(tray.arguments("stop"), capture_output=True, timeout=120, env=clean_environment())


def post(url, path, body=None, token=None):
    request = urllib.request.Request(url + path, data=json.dumps(body or {}).encode(), method="POST",
                                     headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            text = response.read().decode()
            return response.status, json.loads(text) if text else None
    except urllib.error.HTTPError as e:
        return e.code, None


def test_the_status_says_how_other_computers_connect(tray):
    tray.run("start")
    assert tray.status()["status"]["Network"]["Wanted"] is False
    tray.run("stop")
    port = free_port()
    settings = json.loads(tray.config.read_text()) | {"network": "true", "network_names": "localhost", "network_port": str(port)}
    tray.config.write_text(json.dumps(settings))
    tray.run("start")
    # the listener for other computers comes up a moment after the local one (longer on a busy computer)
    wait_for(lambda: tray.status()["status"]["Network"]["Active"], 30, "the network listener")
    network = tray.status()["status"]["Network"]
    assert network["Active"] and network["Urls"] == [f"https://localhost:{port}"] and len(network["Fingerprint"]) == 95
    assert network["DaysLeft"] > 700 and not network["ExpiresSoon"]


def test_the_server_is_started_once_outlives_the_app_and_is_stopped_in_an_orderly_way(tray):
    assert tray.status()["probe"] == "Nothing"
    first = json.loads(tray.run("start"))  # this process of the app has ended when we get its answer
    again = json.loads(tray.run("start"))
    assert again["Pid"] == first["Pid"], "a server that answers is taken over, never a second one started"
    assert tray.status()["status"]["Pid"] == first["Pid"] and tray.status()["busy"] is None
    # the app that started it is gone: the server goes on, also when it writes to the console nobody reads any more
    with laborchestra.connect(tray.url, tray.passphrase()) as lab:
        lab.add_device("acq", driver="simulated_oscilloscope")
        lab.acq.wait_ready(60)
        lab.acq.start()
        # a procedure whose cleanup needs a device: at a shutdown the devices must still be there when it runs
        marker = tray.folder / "cleaned_up"
        (tray.folder / "ws" / "procedures").mkdir(exist_ok=True)
        (tray.folder / "ws" / "procedures" / "waiting.py").write_text(
            "from laborchestra import procedure\n\n\n@procedure(devices=['acq'])\nasync def waiting(lab):\n"
            "    try:\n        await lab.sleep(600)\n    finally:\n        await lab.acq.stop()\n"
            f"        open({str(marker)!r}, 'w').write(str(lab.acq.state['is_running']))\n")
        wait_for(lambda: any(p.get("name") == "waiting" for p in lab.list_procedures()), 60, "the procedure to be found")
        run = lab.start_procedure("waiting")
        wait_for(lambda: lab.get_run(run["id"])["status"] == "running", 90, "the run")
        for i in range(20):
            lab.start_recording(f"noise_{i}")
            lab.stop_recording()
        lab.start_recording("still_open")
        status = tray.status()
        assert status["status"]["Pid"] == first["Pid"] and status["status"]["Recording"] == "still_open" and "still_open" in status["busy"]
        assert status["status"]["Devices"] == 1 and status["status"]["RunsActive"] == 1 and "procedure run" in status["busy"]
    tray.run("stop")
    assert tray.status()["probe"] == "Nothing"
    header = (tray.folder / "rec" / "still_open.yaml").read_text()
    assert "end_time: " in header and "end_reason: the server was stopped" in header  # stopped in an orderly way: the recording was closed
    assert marker.read_text() == "False"  # the cleanup reached the oscilloscope: it was stopped before the devices were


def test_a_login_link_works_once_and_the_local_endpoints_want_the_passphrase(tray):
    tray.run("start")
    link = tray.run("login-url")
    assert link.startswith(tray.url + "/#login=") and tray.passphrase() not in link
    code = link.split("#login=")[1]
    assert post(tray.url, "/api/login", {"code": "made-up"})[0] == 401
    status, body = post(tray.url, "/api/login", {"code": code})
    assert status == 200 and body == {"token": tray.passphrase()}
    assert post(tray.url, "/api/login", {"code": code})[0] == 401  # once
    assert post(tray.url, "/api/shutdown")[0] == 401 and post(tray.url, "/api/login-code")[0] == 401
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(tray.url + "/api/status", timeout=10)
    assert e.value.code == 401
    assert tray.status()["probe"] == "Running"


def test_something_else_on_the_address_is_not_taken_over(tray):
    tray.run("start")
    stranger = tray.folder / "other"
    stranger.mkdir()
    other = Tray(stranger, port=int(tray.url.rsplit(":", 1)[1]))  # the same address, its own data folder and so another passphrase
    (stranger / "data").mkdir()
    (stranger / "data" / "passphrase").write_text("not-the-one")
    assert other.status()["probe"] == "Foreign"
    assert "Something else answers" in other.run("start", ok=False)
    other.run("stop")  # must not end what is not ours
    assert tray.status()["probe"] == "Running"


def test_a_server_that_dies_is_started_again_and_one_that_cannot_start_says_why(tray):
    process = subprocess.Popen(tray.arguments("watch"), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=clean_environment())
    lines: queue.Queue = queue.Queue()
    threading.Thread(target=lambda: [lines.put(line) for line in process.stdout], daemon=True).start()

    def next_state(wanted, timeout=90):
        end = time.time() + timeout
        while time.time() < end:
            try:
                event = json.loads(lines.get(timeout=1))
            except (queue.Empty, json.JSONDecodeError):
                continue
            if event["state"] == wanted:
                return event
        raise AssertionError(f"never {wanted}")

    try:
        first = next_state("Running")["pid"]
        os.kill(first, signal.SIGTERM if os.name == "nt" else signal.SIGKILL)  # a crash
        assert "unexpectedly" in next_state("Failed")["error"]
        second = next_state("Running")["pid"]
        assert second != first
    finally:
        process.stdin.close()
        process.wait(60)
    tray.run("stop")
    # (a broken devices.json no longer stops the server: it starts without devices and says so)
    tray.config.write_text(json.dumps({**json.loads(tray.config.read_text()), "history_days": "many"}))
    message = tray.run("start", ok=False)
    assert "ended at once" in message and "The setting history_days" in message  # the server's own words
    assert "#token=" not in message


@pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps autostart in the registry of the user who runs the test")
def test_start_at_login_writes_and_removes_the_entry(tray):
    folder = tray.folder / "autostart"
    env = {"LABORCHESTRA_AUTOSTART_DIR": str(folder)}
    assert tray.run("autostart-status", **env) == "off"
    assert tray.run("autostart-on", **env) == "on"
    (entry,) = folder.iterdir()
    text = entry.read_text()
    assert "--hidden" in text and str(tray.config) in text
    if sys.platform == "darwin":
        assert subprocess.run(["plutil", "-lint", str(entry)], capture_output=True).returncode == 0
    assert tray.run("autostart-off", **env) == "off" and not entry.exists()


def test_on_macos_the_browser_is_opened_through_the_system_not_as_a_part_of_this_app(tray):
    program, *arguments = tray.run("browser-command").splitlines()
    if sys.platform == "darwin":
        # started as a child, a browser may not read its own profile and ends without a window
        assert program == "/usr/bin/open", program
        if arguments[0] == "-na":
            assert arguments[1].endswith(".app") and arguments[2] == "--args" and arguments[3].startswith(f"--app={tray.url}")
        else:
            assert arguments == [tray.url + "/"]  # no Chromium browser: the default one
    else:
        assert program and not program.endswith(".app")


@pytest.mark.skipif(sys.platform != "darwin", reason="an installed web app is a bundle on macOS only")
def test_an_installed_web_app_is_used_only_if_it_shows_this_server(tray):
    import plistlib

    apps = tray.folder / "Applications"
    env = {"LABORCHESTRA_APPS_DIR": str(apps)}
    port = tray.url.rsplit(":", 1)[1]

    def bundle(path, content, binary=False):
        (apps / path / "Contents").mkdir(parents=True)
        (apps / path / "Contents" / "Info.plist").write_bytes(plistlib.dumps(content, fmt=plistlib.FMT_BINARY if binary else plistlib.FMT_XML))
        return str(apps / path)

    def edge(path, url, **more):
        return bundle(path, {"CFBundleIdentifier": "com.microsoft.edgemac.app.abc", "CrAppModeShortcutName": "LabOrchestra", "CrAppModeShortcutURL": url}, **more)

    assert tray.run("installed-app", **env) == ""  # no folder at all
    # what must not be opened: an app of another server with the same name (the old version in the lab), another port, a page below, other apps
    edge("Edge Apps.localized/LabOrchestra.app", "https://lab.example.org:5095/")
    edge("Edge Apps.localized/Other port.app", "http://127.0.0.1:1/")
    edge("Edge Apps.localized/Below.app", f"http://127.0.0.1:{port}/devices")
    bundle("LabOrchestra.app", {"CFBundleIdentifier": "com.laborchestra.tray", "CFBundleName": "LabOrchestra"})  # the tray app itself
    bundle("Notes.app", {"CFBundleIdentifier": "com.example.notes", "Homepage": f"http://127.0.0.1:{port}/"})  # no web app
    (apps / "Broken.app" / "Contents").mkdir(parents=True)
    (apps / "Broken.app" / "Contents" / "Info.plist").write_text("not a plist")
    assert tray.run("installed-app", **env) == ""
    ours = edge("Edge Apps.localized/LabOrchestra 1.app", f"http://localhost:{port}/", binary=True)  # localhost is this computer too
    assert tray.run("installed-app", **env) == ours
    import shutil

    shutil.rmtree(ours)
    safari = bundle("My Lab.app", {"CFBundleIdentifier": "com.apple.Safari.WebApp.1234", "Manifest": {"start_url": f"http://127.0.0.1:{port}/"}})
    assert tray.run("installed-app", **env) == safari
