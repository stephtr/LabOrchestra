"""Environments with uv: every device gets the dependencies of its own file. Needs uv (a dev dependency) and network access."""

import json
import shutil
import sys
import time
from pathlib import Path

import pytest

import laborchestra
from helpers import DEMO, PASSPHRASE, build_server, free_port, launch, stop_server, wait_for
from laborchestra import RemoteError

TEMPLATE = '''# /// script
# requires-python = ">=3.11"
# dependencies = [{deps}]
# ///
import sys

from laborchestra import Device


class Probe(Device):
    state = {{"python": "", "six": ""}}

    def connect(self):
        import six  # only there in environments that ask for it

        self.state["python"] = sys.executable
        self.state["six"] = six.__version__
'''


def finished(data: Path) -> list[str]:
    """The environments that are complete (the failing device builds and removes one all the time)."""
    return sorted(p.parent.name for p in (data / "envs").glob("*/.ready"))


def explain(lab, device: str) -> str:
    entries = "\n".join(f"  {e['level']} {e['logger']}: {e['message']}" for e in lab[device].get_logs())
    return f"{device}: status={lab[device].status}\nerror={lab[device].error}\nlog:\n{entries}\nserver log:\n" + "\n".join(
        f"  {e['level']} {e['message']}" for e in lab.get_logs('server', limit=40)
    )


def until(lab, device: str, condition, timeout: float, message: str):
    """wait_for that says what the device was doing when it gave up."""
    try:
        wait_for(condition, timeout, message)
    except AssertionError as e:
        raise AssertionError(f"{e}\n{explain(lab, device)}") from None


def uv_path() -> str:
    found = shutil.which("uv") or str(Path(sys.executable).parent / ("uv.exe" if sys.platform == "win32" else "uv"))
    if not Path(found).exists():
        pytest.fail("uv is needed for these tests (pip install uv)")
    return found


@pytest.fixture(scope="module")
def uv_server(tmp_path_factory):
    build_server()
    workspace, data = tmp_path_factory.mktemp("workspace"), tmp_path_factory.mktemp("data")
    (workspace / "devices").mkdir()
    shutil.copy(DEMO, workspace / "devices" / "plain.py")
    for name, deps in {"six_a": '"six"', "six_b": '"six"', "six_idna": '"six", "idna>=3"', "wrong": '"no-such-package-xyz-123"'}.items():
        text = TEMPLATE.format(deps=deps)
        # six_a is saved with Windows line endings on every platform: many users edit their devices there
        (workspace / "devices" / f"{name}.py").write_bytes((text.replace("\n", "\r\n") if name == "six_a" else text).encode())
    # a header that names laborchestra itself must not make uv look for it on PyPI
    (workspace / "devices" / "names_itself.py").write_text(TEMPLATE.format(deps='"six", "laborchestra>=0"'))
    # a vendor library that is not on PyPI: its wheel in vendor/, and a driver named like it (lab_vendor_lib.py imports lab_vendor_lib)
    source = tmp_path_factory.mktemp("vendor_source")
    (source / "pyproject.toml").write_text('[build-system]\nrequires = ["setuptools>=61"]\nbuild-backend = "setuptools.build_meta"\n'
                                           '[project]\nname = "lab-vendor-lib"\nversion = "1.0"\n[tool.setuptools]\npy-modules = ["lab_vendor_lib"]\n')
    (source / "lab_vendor_lib.py").write_text('ANSWER = "from the vendor"\n')
    import subprocess

    subprocess.run([uv_path(), "build", "--wheel", "--quiet", "--out-dir", str(workspace / "vendor"), str(source)], check=True)
    (workspace / "devices" / "lab_vendor_lib.py").write_text('''# /// script
# dependencies = ["lab-vendor-lib"]
# ///
from laborchestra import Device


class Vendored(Device):
    state = {"answer": ""}

    def connect(self):
        import lab_vendor_lib  # the library, not this file

        self.state["answer"] = lab_vendor_lib.ANSWER
''')
    devices = {n: {"file": f"devices/{n}.py"} for n in ("plain", "six_a", "six_b", "six_idna", "wrong", "names_itself", "lab_vendor_lib")}
    (workspace / "devices.json").write_text(json.dumps({"devices": devices}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url, python=None, env={"LABORCHESTRA_UV": uv_path()})
    try:
        yield workspace, data, url
    finally:
        print(stop_server(process, log, workspace, url))


@pytest.fixture()
def lab(uv_server):
    with laborchestra.connect(uv_server[2], PASSPHRASE, timeout=30) as lab:
        yield lab


def test_each_device_gets_the_environment_its_file_asks_for(uv_server, lab):
    workspace, data, _ = uv_server
    for device in ("plain", "six_a", "six_b", "six_idna", "names_itself"):
        until(lab, device, lambda: lab[device].status == "ready", 120, f"{device} ready")
    python = {d: lab[d].state.get("python") for d in ("six_a", "six_b", "six_idna", "names_itself")}
    assert python["six_a"] == python["six_b"] == python["names_itself"]  # same needs: one environment
    assert python["six_idna"] != python["six_a"]  # other dependencies: another one
    assert lab.six_a.state["six"] and all(str(data / "envs") in p for p in python.values())

    until(lab, "lab_vendor_lib", lambda: lab.lab_vendor_lib.status == "ready", 120, "the device with a library from vendor/")
    assert lab.lab_vendor_lib.state["answer"] == "from the vendor"
    assert len(finished(data)) == 4, finished(data)  # plain (nothing extra), six, six + idna, the vendor's library

    prepared = [d for d in ("six_a", "six_b", "names_itself") if any("Preparing the Python environment" in e["message"] for e in lab[d].get_logs())]
    assert len(prepared) == 1  # the others found it ready or waited for it


def test_restart_reuses_the_environment(uv_server, lab):
    data = uv_server[1]
    until(lab, "six_a", lambda: lab.six_a.status == "ready", 120, "six_a ready")
    before = finished(data)
    lab.six_a.restart()
    wait_for(lambda: lab.six_a.status == "ready", 20, "restart")
    assert finished(data) == before


def test_an_environment_that_no_longer_works_is_built_again(uv_server, lab):
    data = uv_server[1]
    until(lab, "six_idna", lambda: lab.six_idna.status == "ready", 120, "six_idna ready")
    environment = Path(lab.six_idna.state["python"]).parent.parent
    (environment / "pyvenv.cfg").unlink()  # the interpreter now runs as the plain one, without the packages of the environment: like a Python that was removed
    lab.six_idna.restart()
    until(lab, "six_idna", lambda: (environment / "pyvenv.cfg").exists() and lab.six_idna.status == "ready", 120, "the environment to be built again")
    assert any("no longer works" in e["message"] for e in lab.six_idna.get_logs())
    assert environment.name in finished(data)


def test_a_dependency_that_cannot_be_installed_is_reported_and_leaves_nothing_behind(uv_server, lab):
    workspace, data, _ = uv_server
    until(lab, "wrong", lambda: lab.wrong.status == "error" and "no-such-package-xyz-123" in (lab.wrong.error or ""), 120, "install error")
    assert "Could not start the worker" in lab.wrong.error
    # not on PyPI: the dashboard is told which, and the error says where such a library goes
    assert lab.wrong._device._info.get("missing_packages") == ["no-such-package-xyz-123"] and "vendor" in lab.wrong.error
    assert any(e["logger"] == "uv" and e["level"] == "ERROR" for e in lab.wrong.get_logs())
    # between two attempts nothing half-built is left in the folder
    wait_for(lambda: all((d / ".ready").exists() for d in (data / "envs").iterdir()), 40, "cleaned up", interval=0.02)

    (workspace / "devices" / "wrong.py").write_text(TEMPLATE.format(deps='"six"'))  # fixed: restarting picks it up
    lab.wrong.restart()
    until(lab, "wrong", lambda: lab.wrong.status == "ready", 60, "ready after the fix")
    assert lab.wrong.state["python"] == lab.six_a.state["python"]
    assert lab.wrong._device._info.get("missing_packages") is None


def test_environments_are_listed_and_unused_old_ones_are_cleaned_up(uv_server, lab):
    data = uv_server[1]
    for device in ("plain", "six_a", "six_b", "six_idna"):
        until(lab, device, lambda: lab[device].status == "ready", 120, f"{device} ready")
    environments = lab.list_environments()
    shared = [e for e in environments if {"six_a", "six_b"} <= set(e["used_by"])]
    assert len(shared) == 1 and "six" in shared[0]["dependencies"] and shared[0]["size_mb"] > 0 and shared[0]["last_used"] > 0
    in_use = {e["key"] for e in environments if e["used_by"]}

    old = data / "envs" / "0123456789abcdef"  # what an older version of a device file left behind
    (old / "bin").mkdir(parents=True)
    (old / ".ready").write_text(json.dumps({"wanted": None, "dependencies": ["six==1.0"]}))
    (old / ".used").write_text(str(int(time.time()) - 40 * 86400))
    assert "0123456789abcdef" in [e["key"] for e in lab.list_environments()]
    assert lab.clean_up_environments(60) == []  # not unused for that long: going back to the older file still works
    assert [e["key"] for e in lab.clean_up_environments(30)] == ["0123456789abcdef"] and not old.exists()
    assert lab.clean_up_environments(0) == []  # what a device runs in is never removed
    assert in_use <= {e["key"] for e in lab.list_environments()}


def test_the_pythons_that_can_be_chosen_are_listed(lab):
    pythons = lab.list_pythons()
    assert pythons and all(p["version"] and p["path"] for p in pythons)


@pytest.mark.skipif(sys.platform == "win32", reason="a shell script stands in for uv, and symlinks need rights on Windows")
def test_an_interpreter_that_uv_lists_under_several_names_is_listed_once(tmp_path):
    build_server()
    real = tmp_path / "framework" / "bin" / "python3.15"
    real.parent.mkdir(parents=True)
    real.write_text("")
    other = tmp_path / "other" / "python3.14"
    other.parent.mkdir()
    other.write_text("")
    links = tmp_path / "usr" / "bin"
    links.mkdir(parents=True)
    (links / "python3").symlink_to(real)
    (links / "python3.15").symlink_to("../../framework/bin/python3.15")  # a relative link, as installers make them
    listing = [{"version": "3.15.0", "path": str(p), "implementation": "cpython"} for p in (links / "python3", real, links / "python3.15", other)]
    fake_uv = tmp_path / "uv"
    fake_uv.write_text("#!/bin/sh\ncat <<'EOF'\n" + json.dumps(listing) + "\nEOF\n")
    fake_uv.chmod(0o755)
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    workspace.mkdir()
    (workspace / "devices.json").write_text(json.dumps({"devices": {}}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url, env={"LABORCHESTRA_UV": str(fake_uv)})
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            assert sorted(p["path"] for p in lab.list_pythons()) == sorted([str(real), str(other)])  # the real file, not its links
    finally:
        stop_server(process, log, workspace, url)


@pytest.mark.skipif(sys.platform == "win32", reason="relies on a PATH without any Python that has laborchestra")
def test_without_uv_and_without_the_package_the_error_says_what_to_do(tmp_path):
    build_server()
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    (workspace / "devices").mkdir(parents=True)
    shutil.copy(DEMO, workspace / "devices" / "plain.py")
    (workspace / "devices.json").write_text(json.dumps({"devices": {"plain": {"file": "devices/plain.py"}}}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url, python=None, env={"LABORCHESTRA_UV": "/nonexistent/uv", "PATH": "/usr/bin:/bin", "LABORCHESTRA_EXTEND_PATH": "false"})
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            wait_for(lambda: lab.plain.status == "error" and "Install uv" in (lab.plain.error or ""), 30, "hint")
            assert "No module named" in lab.plain.error
    finally:
        stop_server(process, log, workspace, url)
