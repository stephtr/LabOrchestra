"""Does a packed release work on its own? Unpacks it away from the repository and starts it with an empty workspace and a PATH without .NET,
Node and uv, then uses everything the release brought: the client, the C# plugins with pffft, a Python device (bundled uv and wheel), a new
device from a template, and a widget (bundled esbuild, Tailwind).

    python packaging/smoke.py dist/LabOrchestra-<version>-<platform>.tar.gz     (or .zip, .dmg, or the folder)

This script itself needs the laborchestra package (it is the client that asks). Building a Python environment needs the network the first time
(the package's dependencies, and a Python if the computer has none that fits).
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

import laborchestra

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = sys.platform == "win32"
PASSPHRASE = "smoke-passphrase"


def check(condition, what: str) -> None:
    if not condition:
        raise AssertionError(what)
    print("ok  ", what, flush=True)


def wait_for(condition, what: str, timeout: float = 120):
    end, last = time.time() + timeout, None
    while time.time() < end:
        try:
            if value := condition():
                return value
        except Exception as e:
            last = e
        time.sleep(0.3)
    raise AssertionError(f"Timed out waiting for {what}" + (f" ({last})" if last else ""))


def unpack(source: Path, into: Path) -> Path:
    if source.is_dir():
        shutil.copytree(source, into / source.name, symlinks=True)
    elif source.suffix == ".zip":
        with zipfile.ZipFile(source) as z:
            z.extractall(into)
    elif source.suffix == ".dmg":  # macOS: mount, copy the app out (ditto keeps modes, links and the seal), detach
        mount = into.parent / f"{into.name}-mount"
        mount.mkdir()
        subprocess.run(["hdiutil", "attach", source, "-nobrowse", "-readonly", "-noverify", "-mountpoint", mount], check=True, capture_output=True)
        try:
            target = into / source.stem
            target.mkdir()
            subprocess.run(["ditto", mount / "LabOrchestra.app", target / "LabOrchestra.app"], check=True)
        finally:
            subprocess.run(["hdiutil", "detach", mount, "-force"], capture_output=True)
    else:
        with tarfile.open(source) as t:
            t.extractall(into, filter="tar")
    return next(into.iterdir())


def release_folder(app: Path) -> Path:
    """Where the server lies: the layout of desktop/LabOrchestra.Tray/Core/InstallLayout.cs."""
    if sys.platform == "darwin":
        return app / "LabOrchestra.app" / "Contents" / "Resources" / "server"
    return app / "versions" / json.loads((app / "current.json").read_text())["version"]


def bare_environment(home: Path) -> dict:
    """What a computer without developer tools offers: the system's own folders on the PATH, no .NET, uv, Python or LabOrchestra settings."""
    keep = {k: v for k, v in os.environ.items() if not k.upper().startswith(("DOTNET", "LABORCHESTRA_", "UV_", "PYTHON", "VIRTUAL_ENV", "NODE"))}
    system = os.environ.get("SystemRoot", r"C:\Windows")
    keep["PATH"] = os.pathsep.join([rf"{system}\System32", system]) if WINDOWS else "/usr/bin:/bin"  # what an app gets that Finder or the login started
    keep["UV_CACHE_DIR"] = str(home / "uv-cache")  # nothing that is left from the build
    keep["UV_PYTHON_INSTALL_DIR"] = str(home / "uv-python")  # a downloaded Python stays in the test's folder
    return keep


def check_tray(app: Path, temporary: Path, environment: dict) -> None:
    """The tray app of the release finds the release's server, starts it, sees it and stops it (without its windows: no screen needed)."""
    # what a user starts: the bundle's program on macOS, elsewhere the launcher, which starts the current version
    program = app / ("LabOrchestra.app/Contents/MacOS/LabOrchestra" if sys.platform == "darwin" else "LabOrchestra.exe" if WINDOWS else "LabOrchestra")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    config = temporary / "tray-config.json"
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        network_port = s.getsockname()[1]
    config.write_text(f'{{"version": 1, "urls": "http://127.0.0.1:{port}", "workspace": "tray-workspace", "recordings_dir": "tray-recordings", "data_dir": "tray-data", '
                      f'"network": "true", "network_names": "localhost", "network_port": "{network_port}"}}')

    def command(name: str) -> str:
        done = subprocess.run([str(program), "--command", name, "--config", str(config)], capture_output=True, text=True, timeout=120, env=environment, cwd=temporary / "elsewhere")
        if done.returncode != 0:
            raise AssertionError(f"tray {name}: {done.returncode}\n{done.stdout}\n{done.stderr}")
        return done.stdout

    try:
        command("start")
        check('"probe":"Running"' in command("status"), "the tray app of the release starts its server")
        check("/#login=" in command("login-url"), "and gets a one-time login link")
        # the update check knows what is installed, and a released app listens to its own keys only, whatever the environment says
        pretend = temporary / "pretend-release.json"
        pretend.write_text('{"version": "99.0.0", "platform": "linux-x64"}')
        environment["LABORCHESTRA_UPDATE_RELEASE_JSON"] = str(pretend)
        environment["LABORCHESTRA_UPDATE_KEYS"] = str(temporary / "no-such-file.json")  # reading it would fail the command
        environment["LABORCHESTRA_UPDATE_URL"] = f"http://127.0.0.1:{port}/no-version-file"
        answer = json.loads(command("check-update"))
        number = json.loads((release_folder(app) / "release.json").read_text())["version"]
        check(answer["installed"] == number and answer["state"] == "Failed", f"the update check knows what is installed ({answer['problem']})")
        if not WINDOWS:  # (on Windows this would be the registry of whoever runs the test)
            environment["LABORCHESTRA_AUTOSTART_DIR"] = str(temporary / "autostart")
            command("autostart-on")
            entry = next((temporary / "autostart").iterdir()).read_text()
            check(str(program.resolve()) in entry and "/versions/" not in entry, "autostart uses the place that an update leaves where it is")
            command("autostart-off")
        # the network listener of the release, with the certificate it made itself (each system loads and serves it in its own way)
        certificate = urllib.request.urlopen(f"http://127.0.0.1:{port}/api/certificate", timeout=20).read().decode()
        believing_only_it = ssl.create_default_context(cadata=certificate)
        with urllib.request.urlopen(f"https://localhost:{network_port}/api/protocol", timeout=30, context=believing_only_it) as response:
            check(response.status == 200, "it serves other computers over https with its own certificate")
    finally:
        command("stop")
    check('"probe":"Nothing"' in command("status"), "and stops it")
    # the windows of the trimmed app: only where there is a screen (the CI's Linux machines have none)
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        print("skip  the windows of the tray app (no screen here)")
        return
    pictures = temporary / "pictures"
    done = subprocess.run([str(program), "--ui-check", str(pictures), "--config", str(temporary / "ui-check.json")], capture_output=True, text=True, timeout=120, env=environment, cwd=temporary / "elsewhere")
    print(done.stdout.strip())
    check(done.returncode == 0 and "ui ok" in done.stdout, f"the windows of the tray app open, and the first-run dialog saves ({done.stderr.strip()[-1500:] or 'no errors'})")
    check((temporary / "ui-check.json").exists() and all((pictures / f"{name}.png").stat().st_size > 5000 for name in ("setup", "update", "question")), "with something to see in them")
    if keep := os.environ.get("SMOKE_PICTURES"):
        shutil.copytree(pictures, keep, dirs_exist_ok=True)


def main() -> int:
    source = Path(sys.argv[1]).resolve()
    temporary = Path(tempfile.mkdtemp(prefix="lo-smoke-"))
    (temporary / "release").mkdir()
    (temporary / "elsewhere").mkdir()
    app = unpack(source, temporary / "release")
    release = release_folder(app)
    workspace, data = temporary / "workspace", temporary / "data"  # neither exists yet: a first start
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    # the workspace is named in a config.json (never the one of the user who runs this test)
    (temporary / "config.json").write_text('{"version": 1, "workspace": "workspace"}')
    environment = {**bare_environment(temporary), "LABORCHESTRA_CONFIG_FILE": str(temporary / "config.json"), "LABORCHESTRA_DATA_DIR": str(data), "LABORCHESTRA_PASSPHRASE": PASSPHRASE}
    log = (temporary / "server.log").open("w")
    server = subprocess.Popen([str(release / ("LabOrchestra.Server.exe" if WINDOWS else "LabOrchestra.Server")), "--urls", url], cwd=temporary / "elsewhere", env=environment, stdout=log, stderr=subprocess.STDOUT)
    passed = False
    try:
        def page():
            if server.poll() is not None:
                raise RuntimeError(f"the server ended with code {server.returncode}")
            with urllib.request.urlopen(url, timeout=2) as response:
                return response.read().decode()

        check('id="root"' in wait_for(page, "the server to answer", 60), "the server starts by itself and serves its web client")
        check(workspace.is_dir(), "the settings come from config.json, and a first start makes the workspace")
        notices = urllib.request.urlopen(f"{url}/api/third-party-notices", timeout=10).read().decode()
        check("react " in notices and "Microsoft.NETCore.App" in notices and "uv" in notices, "the release carries the third-party licenses and serves them")
        with laborchestra.connect(url, PASSPHRASE) as lab:
            def invoke(method, *args):
                return lab._run(lab._async._hub.invoke(method, *args))

            lab.add_device("acq", driver="simulated_oscilloscope")
            lab.acq.wait_ready(60)
            lab.acq.start()
            wait_for(lambda: lab.acq.state["fft_engine"] == "pffft", "the oscilloscope to use pffft", 30)
            check(True, "a C# plugin runs, with the native FFT")

            (workspace / "devices").mkdir(exist_ok=True)
            shutil.copy(ROOT / "templates" / "demo" / "devices" / "demo_pressure.py", workspace / "devices" / "pressure.py")
            lab.add_device("pressure", file="devices/pressure.py")
            status = lambda: invoke("list_devices")["pressure"]
            wait_for(lambda: status()["status"] in ("ready", "error"), "the Python device to start or to say why not", 600)
            if status()["status"] == "error":
                # this computer has no Python that fits: the server says so, and downloads one when asked (the "Download Python" button)
                check("Download Python" in status()["error"], f"without a Python, the error says what to do: {status()['error']}")
                invoke("install_python")
            lab.pressure.wait_ready(600)  # the first environment: downloads the dependencies
            check([(c["label"], c["name"]) for c in lab.pressure.state["channels"]] == [("Fore vacuum", "fore_vacuum"), ("Chamber", "chamber")], "a Python device runs, in an environment made by the bundled uv from the bundled wheel")

            invoke("scaffold_device", "blank", "scaffolded", "none", None)
            lab.scaffolded.wait_ready(300)
            check((workspace / "devices" / "scaffolded.py").exists(), "a new device from a bundled template runs")

            # what ships as a procedure: the timed recording and its presets
            check(any(p["id"] == "record_1_min" and not p["error"] for p in lab.list_presets()), "the shipped presets are there")
            done = lab.wait_for_run(lab.start_procedure("timed_recording", duration_s=2, name="smoke")["id"], 600)
            check(done["status"] == "finished", f"the shipped timed recording runs ({done.get('error') or 'no error'})")

            invoke("scaffold_widget", "blank", "smoke_widget")
            widget = wait_for(lambda: next((w for w in invoke("list_widgets")["widgets"] if w["name"] == "ws:smoke_widget"), None), "the widget to be listed", 60)
            check(not widget.get("error"), f"a widget is built by the bundled esbuild ({widget.get('error') or 'no error'})")
            css = wait_for(lambda: invoke("get_widget_css"), "the widget stylesheet", 60)
            check(len(css) > 1000, "the server compiles the stylesheet")
        check_tray(app, temporary, bare_environment(temporary))
        passed = True
        print("\nThe release works on its own.")
        return 0
    finally:
        server.terminate()
        try:
            server.wait(30)
        except subprocess.TimeoutExpired:
            server.kill()
        log.close()
        if not passed:
            print("--- server log (end) ---\n" + "\n".join((temporary / "server.log").read_text(errors="replace").splitlines()[-80:]))
        time.sleep(1)
        shutil.rmtree(temporary, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
