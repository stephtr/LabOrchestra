"""``laborchestra dev``: runs a device of the server **in this process**, so that it can be debugged and its errors are seen where it runs.

    laborchestra dev devices/gauge.py            run the device that this file is (also: --id <device> if several use it)
    laborchestra dev --setup-vscode              write a debug configuration for each Python device into .vscode/launch.json

The server's own worker of that device stops while this runs (a serial port cannot be opened twice) and starts again when it ends, also when
it is killed (the server watches this process). Its options, secrets and saved settings are the device's, and it shows in the dashboard as
"in editor". Only on the server's own computer. The device runs in the Python environment that the server makes for it; started with another
Python, this starts that one (a debugger that starts it there needs no such step: the VS Code configuration names that Python).
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import subprocess
import sys
import threading
from pathlib import Path

from ._local import find_server
from .errors import LabOrchestraError
from .lab import Lab

log = logging.getLogger("laborchestra.dev")


def _same_environment(python: str) -> bool:
    """Whether this process runs in the environment of ``python`` (a venv's interpreter, or any interpreter)."""
    if "debugpy" in sys.modules or sys.gettrace() is not None:
        return True  # a debugger started this in the environment that was asked for: do not start it again, in a process it does not see
    folder = Path(python).parent
    # a venv's interpreter is in bin/ or Scripts/, a Windows installation's python.exe is in the prefix itself
    return os.path.realpath(sys.prefix) in (os.path.realpath(folder.parent), os.path.realpath(folder))


def _stop_myself() -> None:
    """The worker stops on SIGINT (it ends the device in order)."""
    if sys.platform == "win32":
        signal.raise_signal(signal.SIGINT)
    else:
        os.kill(os.getpid(), signal.SIGINT)


def build_parser() -> argparse.ArgumentParser:
    """The options of ``laborchestra dev`` (also read by the documentation's generator)."""
    parser = argparse.ArgumentParser(prog="laborchestra dev", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("target", nargs="?", help="the device file (or entry:<name> of a package device)")
    parser.add_argument("--id", help="the device, if several devices use the file")
    parser.add_argument("--url", help="the server (default: the one on this computer)")
    parser.add_argument("--token", help="its passphrase (default: read from the server's data folder)")
    parser.add_argument("--setup-vscode", action="store_true", help="write the debug configurations into .vscode/launch.json of the workspace")
    parser.add_argument("--no-restart-in-environment", action="store_true", help=argparse.SUPPRESS)
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(argv)
    logging.basicConfig(stream=sys.stderr, level=os.environ.get("LABORCHESTRA_LOG_LEVEL", "INFO"), format="%(levelname)s %(name)s: %(message)s")

    try:
        url, token = find_server(args.url, args.token)
        lab = Lab(url, token, name="dev")
        lab.__enter__()
    except LabOrchestraError as e:
        print(f"{e}", file=sys.stderr)
        return 2
    try:
        return _run(lab, args, argv, url)
    except LabOrchestraError as e:
        print(f"{_message(e)}", file=sys.stderr)
        return 2
    finally:
        lab.__exit__(None, None, None)


def _message(e: Exception) -> str:
    """The text of an error that came from the server (its type and message are in it as JSON)."""
    return getattr(e, "message", None) or str(e)


def _invoke(lab: Lab, method: str, *arguments):
    return lab._run(lab._async._hub.invoke(method, *arguments))


def _run(lab: Lab, args, argv: list[str], url: str) -> int:
    if args.setup_vscode:
        done = _invoke(lab, "setup_vscode")
        print(f"{done['file']}")
        for name in done["configurations"]:
            print(f"  {name}")
        for skipped in done["skipped"]:
            print(f"  not for {skipped['id']}: {skipped['reason']}", file=sys.stderr)
        print("Pick one in VS Code (Run and Debug) and press F5. Breakpoints stop the device; errors appear in the terminal.")
        return 0
    if not args.target and not args.id:
        print("Name the device file, e.g. laborchestra dev devices/gauge.py (or --id <device>, or --setup-vscode)", file=sys.stderr)
        return 2
    file = None if not args.target or args.target.startswith("entry:") else os.path.abspath(args.target)
    prepared = _invoke(lab, "prepare_editor_session", file, args.id)
    device_id, target = prepared["id"], prepared["target"]  # (the server knows the device's file or package)
    if not args.no_restart_in_environment and not _same_environment(prepared["python"]):
        # the Python of the device's environment has its libraries; this one may not
        log.info("Starting %s in its environment (%s)", device_id, prepared["python"])
        lab.__exit__(None, None, None)
        try:
            return subprocess.run([prepared["python"], "-m", "laborchestra.dev", *argv, "--no-restart-in-environment"]).returncode
        except KeyboardInterrupt:
            return 130
        finally:
            lab.__enter__()
    started = _invoke(lab, "begin_editor_session", device_id, os.getpid())
    log.info("Running %s here, for the server at %s. Its own worker is stopped until this ends.", device_id, url)
    from .worker import Worker, _LogForwarder

    forwarder = _LogForwarder()
    logging.getLogger().addHandler(forwarder)
    ended = threading.Event()

    def watch_session() -> None:
        # "Stop editing" in the dashboard (or the device's removal) ends the session: this stops, as Ctrl+C would
        while not ended.wait(2.0):
            try:
                if not _invoke(lab, "is_editor_session_active", device_id):
                    log.warning("The editor session of %s was ended on the server: stopping.", device_id)
                    _stop_myself()
                    return
            except Exception:  # noqa: BLE001 - the server is gone for a moment
                pass

    threading.Thread(target=watch_session, name="session-watch", daemon=True).start()
    try:
        return Worker(target, device_id, started["url"], started["token"], started["config"], False, forwarder, started["settings"]).run()
    finally:
        ended.set()
        try:
            _invoke(lab, "end_editor_session", device_id)
        except Exception:  # noqa: BLE001 - nothing more to do: the server notices that this process ended
            pass


if __name__ == "__main__":
    sys.exit(main())
