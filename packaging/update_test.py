"""Updates between real releases: takes a packed release, makes "newer versions" of it, and lets the installed one update itself, with
everything a user has: the launcher or the application bundle, the trimmed tray app, a running server with a device, files being renamed.

    python packaging/update_test.py dist/LabOrchestra-<version>-<platform>.tar.gz     (or .zip, .dmg)

A released tray app believes only the keys built into it, so this test publishes the tray app once more with throwaway keys and puts that in.
Everything else is the release as it is. It checks, in turn: a download that is not the signed file; a version that would break the setup;
a refusal while recording; an update; going back; and **a new version that passes the check and then does not start**, which must end with the
old version running again. Needs the .NET SDK and the laborchestra package. On a computer with a screen the last update also starts the new
tray app with its icon (--no-windows to leave that out).
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import zipfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import laborchestra

sys.path.insert(0, str(Path(__file__).resolve().parent))
from package import EXE, WINDOWS, host, run, write_archive  # noqa: E402
from smoke import bare_environment, check, unpack, wait_for  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
MAC = sys.platform == "darwin"
KEY_PASSPHRASE = "a throwaway passphrase for this test"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def release_folder(app: Path, version: str) -> Path:
    return app / "LabOrchestra.app" / "Contents" / "Resources" / "server" if MAC else app / "versions" / version


def tray_in(app: Path, version: str) -> Path:
    return app / "LabOrchestra.app" / "Contents" / "MacOS" / "LabOrchestra" if MAC else app / "versions" / version / f"LabOrchestra{EXE}"


def publish_test_tray(keys_file: Path, into: Path, rid: str) -> Path:
    # a folder of its own for what is built, so that no build with test keys is left where a release is made from
    run("dotnet", "publish", ROOT / "desktop" / "LabOrchestra.Tray", "-c", "Release", "-r", rid, "--self-contained", "true", "-p:PublishSingleFile=true",
        "-p:IncludeNativeLibrariesForSelfExtract=true", "-p:DebugType=none", "-p:DebugSymbols=false", f"-p:UpdateKeysFile={keys_file}",
        "--artifacts-path", into / "build", "-o", into / "out", "--nologo", "-v", "q")
    return into / "out" / f"LabOrchestra{EXE}"


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


class Lab:
    """An installed release with its own settings, a workspace with one device, and a place to get updates from."""

    def __init__(self, temporary: Path, source: Path, rid: str):
        self.temporary, self.rid = temporary, rid
        (temporary / "unpacked").mkdir()
        self.original = unpack(source, temporary / "unpacked")
        self.version = json.loads((self._release_json(self.original)).read_text())["version"]

        self.keys = temporary / "update-keys.json"
        self.keys.write_text('{"keys": []}')
        self.sign("keys", "--folder", temporary / "private", "--keys-file", self.keys)
        tray = publish_test_tray(self.keys, temporary / "tray", rid)
        shutil.copy2(tray, tray_in(self.original, self.version))

        self.install = temporary / "installed"
        shutil.copytree(self.original, self.install, symlinks=True)

        self.site = temporary / "site"
        self.site.mkdir()
        handler = partial(Quiet, directory=str(self.site))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

        self.url = f"http://127.0.0.1:{free_port()}"
        self.config = temporary / "config.json"
        self.config.write_text(json.dumps({"version": 1, "urls": self.url, "workspace": "workspace", "recordings_dir": "recordings", "data_dir": "data",
                                           "update_url": f"{self.base}/stable.json"}))
        (temporary / "workspace").mkdir()
        (temporary / "workspace" / "devices.json").write_text('{"version": 1, "devices": {"scope": {"driver": "simulated_oscilloscope"}}}')
        self.environment = bare_environment(temporary)

    def _release_json(self, app: Path) -> Path:
        if MAC:
            return app / "LabOrchestra.app" / "Contents" / "Resources" / "server" / "release.json"
        return app / "versions" / json.loads((app / "current.json").read_text())["version"] / "release.json"

    def sign(self, *arguments):
        done = subprocess.run(["dotnet", "run", "--project", str(ROOT / "packaging" / "sign"), "-c", "Release", "--", *map(str, arguments)],
                              capture_output=True, text=True, env={**os.environ, "LABORCHESTRA_SIGNING_PASSPHRASE": KEY_PASSPHRASE}, stdin=subprocess.DEVNULL)
        if done.returncode != 0:
            raise AssertionError(f"sign {arguments}: {done.stdout}\n{done.stderr}")

    def offer(self, version: str, spoil=None) -> Path:
        """Puts a signed release of a new version on the site: the installed one with another version number, changed by ``spoil``."""
        name = f"LabOrchestra-{version}-{self.rid}"
        app = self.temporary / "made" / name
        shutil.copytree(self.original, app, symlinks=True)
        if not MAC:
            (app / "versions" / self.version).rename(app / "versions" / version)
            (app / "current.json").write_text(json.dumps({"version": version}))
        release = release_folder(app, version)
        info = json.loads((release / "release.json").read_text())
        (release / "release.json").write_text(json.dumps({**info, "version": version}))
        if spoil:
            spoil(release)
        for old in self.site.iterdir():
            old.unlink()
        archive = write_archive(app)
        archive = Path(shutil.move(archive, self.site / archive.name))
        # a release has a package for each platform: stand-ins for the other two, which only say what they are
        for other in ("linux-x64", "osx-arm64", "win-x64"):
            if other == self.rid:
                continue
            stand_in = self.site / f"LabOrchestra-{version}-{other}.zip"
            with zipfile.ZipFile(stand_in, "w") as z:
                z.writestr(f"x/versions/{version}/release.json", json.dumps({**info, "version": version, "platform": other}))
        (self.temporary / "notes.md").write_text("- an update for the test")
        self.sign("sign", "--packages", self.site, "--base-url", self.base, "--notes", self.temporary / "notes.md",
                  "--key", self.temporary / "private" / "release.key.pem", "--keys-file", self.keys, "--out", self.site / "stable.json")
        shutil.rmtree(app)
        return archive

    def running(self) -> str:
        """The version that is in the place where it runs from."""
        return json.loads(self._release_json(self.install).read_text())["version"]

    def program(self) -> Path:
        # what a user starts: the bundle's program on macOS, elsewhere the launcher
        return tray_in(self.install, self.version) if MAC else self.install / f"LabOrchestra{EXE}"

    def command(self, *arguments, expect=0) -> str:
        done = subprocess.run([str(self.program()), "--command", *arguments, "--config", str(self.config)], capture_output=True, text=True, timeout=600,
                              env=self.environment, cwd=self.temporary)
        if done.returncode != expect:
            raise AssertionError(f"tray {arguments}: {done.returncode}, expected {expect}\n{done.stdout}\n{done.stderr}")
        return done.stdout + done.stderr

    def status(self) -> dict:
        return json.loads(self.command("status").strip().splitlines()[-1])

    def outcome(self) -> dict:
        """Waits for the installer (which runs on after the command that started it) to say how it went."""
        state = self.temporary / "data" / "update-state.json"
        result = wait_for(lambda: json.loads(state.read_text()) if state.exists() else None, "the installer to finish", 400)
        return result

    def switch(self, *arguments) -> dict:
        state = self.temporary / "data" / "update-state.json"
        state.unlink(missing_ok=True)
        self.command(*arguments)
        return self.outcome()

    def device_ready(self):
        with laborchestra.connect(self.url, (self.temporary / "data" / "passphrase").read_text().strip()) as lab:
            lab.scope.wait_ready(60)

    def log(self) -> str:
        file = self.temporary / "data" / "logs" / "update.log"
        return file.read_text(errors="replace") if file.exists() else ""


def run_test(lab: Lab, windows: bool) -> None:
    first = lab.version
    major, minor, patch = (int(x) for x in first.split("-")[0].split("."))
    second, third, fourth, fifth = (f"{major}.{minor}.{patch + n}" for n in (1, 2, 3, 4))

    lab.command("start")
    lab.device_ready()
    pid = lab.status()["status"]["Pid"]
    untouched = lambda: lab.running() == first and lab.status()["status"] and lab.status()["status"]["Pid"] == pid

    archive = lab.offer(second)
    good = archive.read_bytes()
    archive.write_bytes(good[:-100] + bytes(100))
    check("not the one that was signed" in lab.command("update", expect=1) and untouched(), "a download that is not the signed file is not used; nothing changes")

    def without_the_driver(release: Path):
        for plugin in (release / "plugins").glob("*Oscilloscope*.dll"):
            plugin.unlink()

    lab.offer(fifth, spoil=without_the_driver)
    said = lab.command("update", expect=3)
    check("would stop working: device:scope" in said and untouched(), "a version without a driver that is in use is not installed by itself, and says why")

    lab.offer(second)
    with laborchestra.connect(lab.url, (lab.temporary / "data" / "passphrase").read_text().strip()) as connection:
        connection.start_recording("measurement")
        check("recording" in lab.command("update", expect=1) and untouched(), "nothing is installed while a recording is going on")
        connection.stop_recording()

    done = lab.switch("update")
    check(done["ok"] and done["from"] == first and done["to"] == second, f"an update from {first} to {second} succeeds ({done['message'] or 'no problem'})")
    after = lab.status()
    check(lab.running() == second and after["probe"] == "Running" and after["status"]["Pid"] != pid, "the new version is in place and its server runs")
    lab.device_ready()
    check(done["newly_failing"] == [] and (Path(done["backup"]) / "files.txt").exists(), "the device runs again, and the settings from before are backed up")
    if not MAC:
        check(json.loads((lab.install / "current.json").read_text())["version"] == second and (lab.install / "versions" / first).is_dir(),
              "current.json names the new version, and the old one is kept")

    back = lab.switch("rollback")
    check(back["ok"] and back["kind"] == "rollback" and lab.running() == first and lab.status()["probe"] == "Running",
          f"going back to {first} succeeds ({back['message'] or 'no problem'})")

    def does_not_start(release: Path):
        # passes the check, which does not need it, and fails when the server really starts
        (release / "Microsoft.Data.Sqlite.dll").write_bytes(b"this is not a program library")

    lab.offer(third, spoil=does_not_start)
    devices = (lab.temporary / "workspace" / "devices.json").read_bytes()
    failed = lab.switch("update")
    check(not failed["ok"] and failed["to"] == third and "could not start its server" in failed["message"], f"a version that does not start is reported: {failed['message'][:200]}")
    wait_for(lambda: lab.status()["probe"] == "Running", "the version before to run again", 90)
    check(lab.running() == first and (lab.temporary / "workspace" / "devices.json").read_bytes() == devices, f"and {first} is back in place and running, with its settings")
    lab.device_ready()
    if not MAC:
        check(json.loads((lab.install / "current.json").read_text())["version"] == first and not (lab.install / "versions" / third).exists(),
              "current.json was never changed, and the broken version is gone")

    # somebody who ran a test version and follows stable: the newest stable may be older. Offered, never done by itself.
    older = "0.0.1"
    lab.offer(older)
    found = json.loads(lab.command("check-update").strip().splitlines()[-1])
    if "-" in first:
        check(found["state"] == "Older" and found["version"] == older, f"stable {older} is older than the test version {first}: offered as a downgrade, not as an update")
        pid_before = lab.status()["status"]["Pid"]  # (the server was restarted by the steps before)
        said = lab.command("update", expect=1)
        check("--downgrade" in said and lab.running() == first and lab.status()["status"]["Pid"] == pid_before, "and it is not installed without the explicit request")
        down = lab.switch("update", "--downgrade")
        check(down["ok"] and down["kind"] == "downgrade" and lab.running() == older and lab.status()["probe"] == "Running", f"the downgrade to {older} works ({down['message'] or 'no problem'})")
        lab.device_ready()
        back = lab.switch("rollback", "--version", first)
        check(back["ok"] and lab.running() == first, f"and {first} can be put back from the kept version")
        lab.offer(second)
    else:
        check(found["state"] == "UpToDate", "somebody on a stable version is never offered an older one")

    screen = not sys.platform.startswith("linux") or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    if windows and screen:
        # the same with the new tray app as users run it: with its icon, saying by itself that its server runs
        lab.offer(fourth)
        shown = lab.switch("update", "--windows")
        check(shown["ok"] and lab.running() == fourth, f"the tray app of the new version, with its icon, reports that it works ({shown['message'] or 'no problem'})")
        wait_for(lambda: json.loads((lab.temporary / "data" / "update-state.json").read_text())["shown"], "the new tray app to tell the user", 60)
        check(True, "and tells the user how the update went")
    else:
        print("skip  the new tray app with its icon (" + ("left out" if screen else "no screen here") + ")")


def kill_what_is_left(folder: Path) -> None:
    """The tray app of the last step keeps running, as it should: the test ends it (and anything else started from its folder)."""
    needle = str(folder.resolve())
    if WINDOWS:
        subprocess.run(["powershell", "-NoProfile", "-Command", f"Get-Process | Where-Object {{ $_.Path -like '{needle}*' }} | Stop-Process -Force"], capture_output=True)
    else:
        subprocess.run(["pkill", "-9", "-f", needle], capture_output=True)
        subprocess.run(["pkill", "-9", "-f", str(folder)], capture_output=True)


def main() -> int:
    source = Path(sys.argv[1]).resolve()
    rid = host()[0]
    temporary = Path(tempfile.mkdtemp(prefix="lo-update-")).resolve()
    lab = None
    passed = False
    try:
        lab = Lab(temporary, source, rid)
        run_test(lab, windows="--no-windows" not in sys.argv)
        passed = True
        print("\nUpdating, going back and recovering from a broken version work.")
        return 0
    finally:
        if lab:
            if not passed:
                print("--- update.log (end) ---\n" + "\n".join(lab.log().splitlines()[-80:]))
            kill_what_is_left(temporary / "installed")  # the tray app first: it would start the server again
            try:
                lab.command("stop")
            except Exception as e:
                print(f"(stopping: {e})")
            lab.server.shutdown()
        kill_what_is_left(temporary / "installed")
        shutil.rmtree(temporary, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
