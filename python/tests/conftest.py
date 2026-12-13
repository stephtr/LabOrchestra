"""Builds started by the tests must not leave MSBuild nodes behind: on Windows such a node keeps the plugin DLLs of the server's build folder locked,
and the next test's build then fails with "the file is locked by .NET Host"."""

import os
import sys

os.environ.setdefault("MSBUILDDISABLENODEREUSE", "1")
os.environ.setdefault("DOTNET_CLI_USE_MSBUILD_SERVER", "0")
os.environ.setdefault("UseSharedCompilation", "false")

from pathlib import Path

import psutil
import pytest

sys.path.insert(0, str(Path(__file__).parent))
import helpers  # noqa: E402


def pytest_sessionstart(session):
    """With xdist (``-n``) the server is built here, in the main process before the workers start: they inherit that it was built and never build
    at the same time. A plain run builds at the first ``build_server()`` of a test, once (a run of unit tests alone does not build at all)."""
    if hasattr(session.config, "workerinput"):
        return  # an xdist worker
    if session.config.pluginmanager.hasplugin("xdist") and session.config.getoption("numprocesses", None):
        _build(session)


def _build(session):
    try:
        helpers.build_server()
    except AssertionError as e:
        pytest.exit(f"The server could not be built:\n{e}", returncode=1)


@pytest.fixture(autouse=True, scope="module")
def no_server_left_behind(request):
    """A server that a test module started and left running keeps its DLLs locked on Windows (the next build fails): end it, and say which module it was.
    Only processes started by this test run are touched."""
    yield
    for child in psutil.Process().children(recursive=True):
        try:
            if any("LabOrchestra.Server.dll" in part for part in child.cmdline()):
                sys.__stderr__.write(f"\nLEFT RUNNING by {request.module.__name__}: server process {child.pid}\n")
                child.kill()
                child.wait(10)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.TimeoutExpired):
            pass
