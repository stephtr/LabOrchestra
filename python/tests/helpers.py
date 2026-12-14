"""Starting the real server for tests."""

import contextlib
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CSPROJ = ROOT / "server" / "LabOrchestra.Server" / "LabOrchestra.Server.csproj"
DEMO = ROOT / "python" / "tests" / "devices" / "demo_pressure.py"  # the shipped demo gauge plus process_id in its state
DEVICES = Path(__file__).parent / "devices"
PASSPHRASE = "test-passphrase"
DOTNET = shutil.which("dotnet") or "dotnet"


def wait_for(condition, timeout=20, message="condition", interval=0.1):
    end = time.time() + timeout
    while time.time() < end:
        try:
            value = condition()
            if value:
                return value
        except Exception:
            pass
        time.sleep(interval)
    raise AssertionError(f"Timed out waiting for {message}")


_WORKER = int(os.environ.get("PYTEST_XDIST_WORKER", "gw0").removeprefix("gw") or 0)
_PORTS_PER_WORKER = 400
_next_port = os.getpid() % _PORTS_PER_WORKER


def free_port() -> int:
    """A free port from this xdist worker's own range (20000 + 400 per worker, below every system's range for port 0). Asking the system
    for port 0 let two workers get the same port: one server could not bind it, and its tests talked to the other worker's server."""
    global _next_port
    for _ in range(_PORTS_PER_WORKER):
        port = 20000 + _WORKER * _PORTS_PER_WORKER + _next_port
        _next_port = (_next_port + 1) % _PORTS_PER_WORKER
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
        return port
    raise AssertionError(f"no free port for worker {_WORKER}")


@contextlib.contextmanager
def exclusive(name: str, stale_s: float = 900):
    """Only one test process at a time (xdist workers are processes): for builds into the same folder, which Windows refuses while
    another build holds a file. A lock left by a killed run counts as gone after `stale_s`."""
    path = Path(tempfile.gettempdir()) / f"laborchestra-test-{name}.lock"
    while True:
        try:
            handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            try:
                if time.time() - path.stat().st_mtime > stale_s:
                    path.unlink()
            except FileNotFoundError:
                pass
            time.sleep(0.2)
    try:
        yield
    finally:
        os.close(handle)
        path.unlink(missing_ok=True)


BUILT = "LABORCHESTRA_TEST_SERVER_BUILT"  # set once the server was built in this run (inherited by the xdist workers)


def build_server(force: bool = False) -> None:
    """Builds the server once per test run (conftest builds it at the start, before any xdist worker exists): an up-to-date build still takes
    about 2 s, and parallel workers must not build into the same folder at once. ``force`` builds again."""
    if os.environ.get(BUILT) == "1" and not force:
        return
    build = subprocess.run([DOTNET, "build", str(CSPROJ), "-c", "Release", "-v", "q", "--nologo", "-nodeReuse:false", "--disable-build-servers"], capture_output=True, text=True)
    assert build.returncode == 0, build.stdout + build.stderr
    os.environ[BUILT] = "1"


def launch(workspace: Path, data_dir: Path, url: str, python: str | None = sys.executable, env: dict | None = None):
    """Start the server (already built). ``python=None``: no interpreter is named, so environments are made with uv."""
    dll = CSPROJ.parent / "bin" / "Release" / "net11.0" / "LabOrchestra.Server.dll"
    settings = {
        **{k: v for k, v in os.environ.items() if k != "LABORCHESTRA_PYTHON"},
        "LABORCHESTRA_WORKSPACE": str(workspace),
        "LABORCHESTRA_PASSPHRASE": PASSPHRASE,
        "LABORCHESTRA_DATA_DIR": str(data_dir),
        **({"LABORCHESTRA_PYTHON": python} if python else {}),
        "LABORCHESTRA_WORKSPACE_FILES": "false",  # no .vscode and .claude folders appear by themselves (a test of its own switches it on)
        **(env or {}),
    }
    # recordings get exactly the names the tests give them (numbering, on by default, has tests of its own)
    data_dir.mkdir(parents=True, exist_ok=True)
    if not (data_dir / "recordings.json").exists():
        (data_dir / "recordings.json").write_text('{"recording_numbering": "false"}')
    log = (workspace / f"server-{url.rsplit(':', 1)[1]}.log").open("w")
    process = subprocess.Popen(
        [DOTNET, str(dll), "--urls", url], env=settings, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL
    )
    port = int(url.rsplit(":", 1)[1])

    def up():
        if process.poll() is not None:  # ended (e.g. the port was taken): whatever answers there is not this server
            raise AssertionError(f"the server ended with code {process.returncode}")
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True

    try:
        wait_for(up, 30, "server start")
    except AssertionError as e:
        # say why: what the server wrote, and whether it is still there; and do not leave it running
        log.flush()
        state = "is still running" if process.poll() is None else f"ended with code {process.returncode}"
        process.kill()
        tail = "\n".join(Path(log.name).read_text(errors="replace").splitlines()[-40:])
        raise AssertionError(f"{e}: the server {state}. Its output ends with:\n{tail}") from None
    return process, log


def stop_server(process, log, workspace: Path, url: str) -> str:
    process.terminate()
    try:
        process.wait(15)
    except subprocess.TimeoutExpired:
        process.kill()
    log.close()
    return (workspace / f"server-{url.rsplit(':', 1)[1]}.log").read_text()
