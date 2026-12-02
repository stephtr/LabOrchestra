"""Builds started by the tests must not leave MSBuild nodes behind: on Windows such a node keeps the plugin DLLs of the server's build folder locked,
and the next test's build then fails with "the file is locked by .NET Host"."""

import os
import sys

os.environ.setdefault("MSBUILDDISABLENODEREUSE", "1")
os.environ.setdefault("DOTNET_CLI_USE_MSBUILD_SERVER", "0")
os.environ.setdefault("UseSharedCompilation", "false")

import psutil
import pytest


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
