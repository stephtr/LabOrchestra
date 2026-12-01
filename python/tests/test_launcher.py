"""The launcher of an installed LabOrchestra (desktop/LabOrchestra.Launcher): it starts the tray app of the version that current.json names.
Here with a shell script as the "tray app"; on Windows the release's smoke test goes through the real launcher."""

import json
import shutil
import subprocess
import sys

import pytest

from helpers import DOTNET, ROOT

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the stand-in for the tray app is a shell script")

PROJECT = ROOT / "desktop" / "LabOrchestra.Launcher"


@pytest.fixture(scope="module")
def build():
    done = subprocess.run([DOTNET, "build", str(PROJECT), "-c", "Release", "-v", "q", "--nologo"], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    return PROJECT / "bin" / "Release" / "net11.0"


@pytest.fixture()
def installed(build, tmp_path):
    """An installation folder with the launcher in it and no version yet."""
    for file in build.glob("LabOrchestra.*"):
        shutil.copy(file, tmp_path / file.name)
    return tmp_path


def add_version(root, version, status=0):
    folder = root / "versions" / version
    folder.mkdir(parents=True)
    program = folder / "LabOrchestra"
    program.write_text(f'#!/bin/sh\necho "this is {version}: $*"\nexit {status}\n')
    program.chmod(0o755)


def launch(root, *arguments):
    return subprocess.run([DOTNET, str(root / "LabOrchestra.dll"), *arguments], capture_output=True, text=True, timeout=60, cwd=root.parent)


def current(root, text):
    (root / "current.json").write_text(text)


def test_it_starts_the_current_version_with_the_arguments_and_passes_on_the_result(installed):
    add_version(installed, "0.1.0")
    add_version(installed, "0.2.0-rc.1", status=3)
    current(installed, json.dumps({"version": "0.1.0"}))
    done = launch(installed, "--command", "status", "--config", "a b.json")
    assert done.returncode == 0 and done.stdout.strip() == "this is 0.1.0: --command status --config a b.json", done.stderr
    current(installed, json.dumps({"version": "0.2.0-rc.1"}))
    done = launch(installed, "--command", "status")
    assert done.returncode == 3 and "this is 0.2.0-rc.1" in done.stdout


def test_without_a_usable_current_json_it_starts_the_only_version_and_never_guesses(installed):
    add_version(installed, "0.1.0")
    assert "this is 0.1.0" in launch(installed, "--command", "x").stdout  # no current.json at all
    add_version(installed, "0.2.0")
    for broken in ("not json", "{}", "[]", '{"version": "0.3.0"}', '{"version": "../versions/0.1.0"}', '{"version": "0.1.0\\n"}'):
        current(installed, broken)
        done = launch(installed, "--command", "x")
        assert done.returncode == 1 and "current.json" in done.stderr and "this is" not in done.stdout, f"{broken}: {done.stdout}{done.stderr}"
