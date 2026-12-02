"""Installs the setup silently into a throw-away folder, looks at the result, and uninstalls it again (Windows only; CI).

    python packaging/installer/test_installer.py dist/LabOrchestra-<version>-win-x64-setup.exe
"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path


def check(condition: bool, what: str) -> None:
    if not condition:
        raise AssertionError(what)
    print("ok  ", what)


def run(*arguments, timeout=600):
    return subprocess.run([str(a) for a in arguments], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)


def main() -> int:
    if sys.platform != "win32":
        print("skip  the installer is for Windows")
        return 0
    setup = Path(sys.argv[1]).resolve()
    work = Path(tempfile.mkdtemp(prefix="lo-installer-")).resolve()
    target = work / "LabOrchestra"
    log = work / "setup.log"
    arguments = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-", f"/DIR={target}", f"/LOG={log}"]
    done = run(setup, *arguments, "/TASKS=preview")
    check(done.returncode == 0, f"the installer runs without a window and without asking for rights (exit {done.returncode})\n{log.read_text(errors='replace')[-2000:] if log.exists() else ''}")
    version = json.loads((target / "current.json").read_text())["version"]
    check((target / "LabOrchestra.exe").is_file() and (target / "versions" / version / "LabOrchestra.exe").is_file(), f"launcher and version {version} are in place")
    check((target / "versions" / version / "release.json").is_file() and (target / "LabOrchestra.ico").is_file(), "it is a release, with its icon")
    check(json.loads((target / "install.json").read_text()) == {"update_channel": "preview"}, "the box for test versions was written as a hint for the first start")
    uninstaller = next(target.glob("unins*.exe"))
    check(uninstaller.is_file(), "there is an uninstaller")

    # the app puts a later version there by itself: the uninstaller removes all of it
    (target / "versions" / "9.9.9").mkdir()
    (target / "versions" / "9.9.9" / "x.txt").write_text("an update")
    (target / ".update").mkdir()
    done = run(uninstaller, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART")
    check(done.returncode == 0, f"the uninstaller runs (exit {done.returncode})")
    for _ in range(50):  # it ends itself a moment after it returned
        if not target.exists() or not any(target.iterdir()):
            break
        import time
        time.sleep(0.2)
    check(not target.exists() or not any(target.iterdir()), f"nothing is left of it ({sorted(p.name for p in target.iterdir()) if target.exists() else ''})")
    print("\nThe installer installs and uninstalls cleanly.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
