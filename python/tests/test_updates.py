"""The tray app's update check, against a version file served from this computer and signed with throwaway keys; and how a notice reaches the
server for the dashboard. (``LabOrchestra --command check-update`` and ``watch`` use the same code as the tray menu.)"""

import json
import stat
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import laborchestra
from helpers import DOTNET, free_port, wait_for
from test_release_signing import built as signing_tool  # noqa: F401  (a fixture)
from test_release_signing import make_keys, make_packages, tool
from test_tray import SERVER_DLL, TRAY_DLL, Tray, built, clean_environment  # noqa: F401


class Site:
    """Stands in for laborchestra.com and GitHub: serves files, redirects, and writes down what it was asked."""

    def __init__(self):
        self.files, self.redirects, self.requests = {}, {}, []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                site.requests.append((self.path, dict(self.headers)))
                if self.path in site.redirects:
                    self.send_response(302)
                    self.send_header("Location", site.redirects[self.path])
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = site.files.get(self.path)
                self.send_response(200 if body is not None else 404)
                self.send_header("Content-Length", str(len(body or b"")))
                self.end_headers()
                self.wfile.write(body or b"")

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture()
def site():
    site = Site()
    yield site
    site.server.shutdown()


@pytest.fixture(scope="module")
def keys(signing_tool, tmp_path_factory):  # noqa: F811
    return make_keys(tmp_path_factory.mktemp("keys"))


def version_file(keys, folder, version, notes="- something new"):
    """A real signed version file for a release with this version."""
    packages = make_packages(folder / f"packages-{version}", version=version)
    (packages / "notes.md").write_text(notes, encoding="utf-8")
    channel = "preview" if "-" in version else "stable"
    tool("sign", "--packages", packages, "--base-url", f"https://example.org/v{version}", "--notes", packages / "notes.md",
         "--key", keys[0] / "release.key.pem", "--keys-file", keys[1])
    return (packages / f"{channel}.json").read_bytes()


class Installed(Tray):
    """The tray app as if it belonged to an installed release of some version (a development build may be told so, a released one not)."""

    def __init__(self, folder, keys, address, version="1.0.0", platform="linux-x64"):
        super().__init__(folder)
        settings = json.loads(self.config.read_text())
        self.config.write_text(json.dumps({**settings, "update_url": address}))
        (folder / "release.json").write_text(json.dumps({"name": "LabOrchestra", "version": version, "platform": platform}))
        self.environment = {"LABORCHESTRA_UPDATE_RELEASE_JSON": str(folder / "release.json"), "LABORCHESTRA_UPDATE_KEYS": str(keys[1])}

    def check(self, **settings):
        if settings:
            (self.folder / "release.json").write_text(json.dumps({"name": "LabOrchestra", "platform": "linux-x64", **settings}))
        return json.loads(self.run("check-update", **self.environment))


def test_a_newer_version_is_found_through_a_redirect_and_the_request_says_nothing(built, keys, site, tmp_path):  # noqa: F811
    site.redirects["/updates/v1/stable.json"] = "/download/stable.json"
    site.files["/download/stable.json"] = version_file(keys, tmp_path, "1.2.0", notes="- cameras, mit Ümlaut")
    (tmp_path / "tray").mkdir()
    found = Installed(tmp_path / "tray", keys, site.url + "/updates/v1/stable.json").check()
    assert found == {"state": "Available", "installed": "1.0.0", "version": "1.2.0", "notes": "- cameras, mit Ümlaut",
                     "download": "https://example.org/v1.2.0/LabOrchestra-1.2.0-linux-x64.tar.gz", "problem": None}
    assert [path for path, _ in site.requests] == ["/updates/v1/stable.json", "/download/stable.json"]  # no query
    for _, headers in site.requests:
        assert {name.lower() for name in headers} <= {"host", "user-agent"}, headers  # no passphrase, no cookie, nothing about this computer
        assert headers["User-Agent"] == "LabOrchestra-update-check"


def test_only_a_newer_version_counts(built, keys, site, tmp_path):  # noqa: F811
    site.files["/stable.json"] = version_file(keys, tmp_path, "1.10.0")
    (tmp_path / "tray").mkdir()
    tray = Installed(tmp_path / "tray", keys, site.url + "/stable.json")
    for installed, state in [("1.9.0", "Available"), ("1.10.0-rc.2", "Available"), ("1.10.0", "UpToDate"),
                             ("1.10.1", "UpToDate"), ("2.0.0", "UpToDate"),
                             # a test version, on the stable channel, with an older stable one: offered as a downgrade (never as an update)
                             ("1.11.0-rc.1", "Older")]:
        found = tray.check(version=installed)
        assert found["state"] == state, f"{installed}: {found}"
        assert (found["download"] is None) == (state == "UpToDate")
    # newer, but there is nothing for this kind of computer: said, with no download
    found = tray.check(version="1.0.0", platform="linux-arm64")
    assert found["state"] == "Available" and found["download"] is None


def test_what_cannot_be_believed_or_reached_is_a_failure_with_a_reason(built, keys, site, tmp_path):  # noqa: F811
    (tmp_path / "tray").mkdir()
    tray = Installed(tmp_path / "tray", keys, site.url + "/stable.json")
    assert "HTTP 404" in tray.check()["problem"]  # before the first release
    (tmp_path / "other").mkdir()
    site.files["/stable.json"] = version_file(make_keys(tmp_path / "other"), tmp_path, "9.0.0")
    found = tray.check()
    assert found["state"] == "Failed" and "not signed with a key" in found["problem"] and found["version"] is None and found["download"] is None
    site.files["/stable.json"] = b"<html>a login page of the university network</html>"
    assert "cannot be read" in tray.check()["problem"]
    site.files["/stable.json"] = b"x" * 3_000_000
    assert tray.check()["state"] == "Failed"
    site.files["/stable.json"] = version_file(keys, tmp_path, "9.0.0-rc.1")  # signed, but a test release
    assert "channel 'preview'" in tray.check()["problem"]
    nobody = Installed(tmp_path / "tray", keys, f"http://127.0.0.1:{free_port()}/stable.json")
    assert "cannot be reached" in nobody.check()["problem"]
    plain = Installed(tmp_path / "tray", keys, "http://updates.example.org/stable.json")
    assert "not an https address" in plain.check()["problem"]


def test_a_source_checkout_is_not_checked(built, tmp_path):  # noqa: F811
    tray = Tray(tmp_path)
    found = json.loads(tray.run("check-update"))  # no release.json beside the development server
    assert found["state"] == "NotARelease"


def status(tray):
    request = urllib.request.Request(tray.url + "/api/status", headers={"Authorization": f"Bearer {tray.passphrase()}"})
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read())


def post_notice(url, body, token=None):
    request = urllib.request.Request(url + "/api/update-notice", data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status
    except urllib.error.HTTPError as e:
        return e.code


def test_the_watching_app_tells_the_server_also_after_the_server_was_restarted(built, keys, site, tmp_path):  # noqa: F811
    site.files["/stable.json"] = version_file(keys, tmp_path, "1.2.0")
    (tmp_path / "tray").mkdir()
    tray = Installed(tmp_path / "tray", keys, site.url + "/stable.json")
    watching = subprocess.Popen(tray.arguments("watch"), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT, env=clean_environment(**tray.environment))
    try:
        wait_for(lambda: status(tray)["update"] == "1.2.0", 90, "the server to hear of the new version")
        with laborchestra.connect(tray.url, tray.passphrase()) as lab:
            assert lab._run(lab._async._hub.invoke("get_update")) == {"version": "1.2.0", "notes": "- something new"}

        # what only the app on this computer may say, and only in this shape
        assert post_notice(tray.url, {"version": "6.6.6"}) == 401
        for bad in ({"version": "<script>"}, {"version": "1.0.0\n"}, {"version": "6.6.6", "notes": "x" * 20_001}):
            assert post_notice(tray.url, bad, tray.passphrase()) == 400, bad
        assert status(tray)["update"] == "1.2.0"

        # the server does not keep it: after a restart the app says it again
        before = status(tray)["pid"]
        request = urllib.request.Request(tray.url + "/api/shutdown", method="POST", headers={"Authorization": f"Bearer {tray.passphrase()}"})
        urllib.request.urlopen(request, timeout=10).close()
        wait_for(lambda: status(tray)["pid"] != before and status(tray)["update"] == "1.2.0", 90, "the restarted server to hear of it")
        assert len([path for path, _ in site.requests]) == 1  # told from what is known: not asked again
    finally:
        watching.stdin.close()
        watching.wait(30)
        tray.run("stop")


def test_a_backup_puts_the_settings_back_as_they_were(built, tmp_path):  # noqa: F811
    tray = Tray(tmp_path)
    workspace, data = tmp_path / "ws", tmp_path / "data"
    for folder in (workspace / "views", data / "settings", data / "logs", data / "envs" / "abc"):
        folder.mkdir(parents=True)
    before = {workspace / "devices.json": b'{"version": 1}', workspace / "views" / "main.json": b'{"version": 2}', workspace / "presets.json": b"{}",
              data / "tokens.json": b"[]", data / "settings" / "scope.json": b'{"fft": 1}', data / "runs.db": b"the old database", data / "passphrase": b"secret-passphrase"}
    for file, content in before.items():
        file.write_bytes(content)
    (data / "passphrase").chmod(0o600)
    (data / "events.db").write_bytes(b"history, possibly gigabytes")
    for file in (data / "logs" / "server.log", data / "envs" / "abc" / "big", workspace / "devices.py"):
        file.write_bytes(b"not a setting")
    backup = Path(tray.run("backup"))
    assert backup.parent == data / "backups"
    if sys.platform != "win32":
        assert stat.S_IMODE(backup.stat().st_mode) == 0o700  # it holds the passphrase
        assert stat.S_IMODE(next(backup.glob("*-passphrase")).stat().st_mode) == 0o600
    kept = sorted(line.split("\t")[1] for line in (backup / "files.txt").read_text().splitlines())
    assert kept == sorted(str(f.resolve()) for f in [*before, tray.config])

    # what a newer version might do: change, convert, and leave a journal beside its database
    for file in before:
        file.write_bytes(b"changed by a newer version")
    (data / "runs.db-wal").write_bytes(b"journal of the new database")
    (data / "events.db").write_bytes(b"history of the newer version")
    (workspace / "views" / "main.json").unlink()
    (workspace / "new_file.json").write_text("{}")
    tray.run("restore", folder=str(backup))
    assert {file: file.read_bytes() for file in before} == before
    assert not (data / "runs.db-wal").exists()  # it must not be applied to the old database
    assert (data / "events.db").read_bytes() == b"history of the newer version"  # the event log is not part of a backup
    assert (workspace / "new_file.json").exists()  # nothing is deleted that was not saved
    assert "not a backup" in tray.run("restore", ok=False, folder=str(tmp_path))


def preflight(config):
    done = subprocess.run([DOTNET, str(SERVER_DLL), "--preflight", "--config_file", str(config)], capture_output=True, text=True, timeout=600, env=clean_environment(LABORCHESTRA_PYTHON=sys.executable))
    assert done.returncode == 0, done.stdout + done.stderr
    answer = json.loads(next(line for line in done.stdout.splitlines() if line.startswith("LABORCHESTRA-PREFLIGHT ")).split(" ", 1)[1])
    assert answer["format"] == 1
    return {p["what"]: p["message"] for p in answer["problems"]}


def test_the_check_before_an_update_names_what_does_not_work_and_starts_and_changes_nothing(built, tmp_path):  # noqa: F811
    workspace = tmp_path / "ws"
    for folder in ("devices", "views", "procedures", "plugins"):
        (workspace / folder).mkdir(parents=True)
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"version": 1, "workspace": "ws", "data_dir": "data", "urls": f"http://127.0.0.1:{free_port()}"}))
    # started, the device would leave a file behind
    (workspace / "devices" / "good.py").write_text("from pathlib import Path\nfrom laborchestra import Device\n\n\n"
                                                   "class Good(Device):\n    def run(self):\n        Path('it-was-started').write_text('')\n")
    (workspace / "devices" / "broken.py").write_text("import a_library_that_is_not_there\n")
    (workspace / "plugins" / "damaged.dll").write_bytes(b"not a library")  # (the native pffft.dll among the server's own plugins is no problem)
    (workspace / "procedures" / "wrong.py").write_text("this is not Python\n")
    (workspace / "procedures" / "_helper.py").write_text("this one is not looked at\n")
    (workspace / "views" / "newer.json").write_text('{"version": 99}')
    (workspace / "presets.json").write_text('{"version": 99, "presets": {}}')
    (workspace / "devices.json").write_text(json.dumps({"version": 1, "devices": {
        "good": {"file": "devices/good.py"}, "broken": {"file": "devices/broken.py"}, "scope": {"driver": "simulated_oscilloscope"},
        "gone": {"driver": "a_driver_nobody_has"}, "elsewhere": {"remote": True}}}))

    def contents():
        return {str(f.relative_to(workspace)): f.read_bytes() for f in workspace.rglob("*") if f.is_file()}

    before = contents()
    problems = preflight(config)
    assert set(problems) == {"device:broken", "device:gone", "procedure:wrong.py", "view:newer", "presets", "plugin:damaged.dll"}, problems
    assert "a_library_that_is_not_there" in problems["device:broken"] and "a_driver_nobody_has" in problems["device:gone"]
    assert contents() == before  # nothing started, nothing written (no __pycache__ either)
    assert not (tmp_path / "data" / "passphrase").exists() and not (tmp_path / "data" / "events.db").exists()  # the server itself did not start

    (workspace / "devices.json").write_text('{"version": 99, "devices": {}}')
    assert set(preflight(config)) == {"workspace"}
