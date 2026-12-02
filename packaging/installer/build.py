"""Builds the Windows installer from the release folder that packaging/package.py made.

    python packaging/installer/build.py                # the newest dist/LabOrchestra-<version>-win-x64/
    python packaging/installer/build.py --release <folder>

Needs Inno Setup 6 (``choco install innosetup``, or https://jrsoftware.org/isinfo.php): found through ISCC, the PATH or its usual folders.
Result: dist/LabOrchestra-<version>-win-x64-setup.exe (not part of the signed packages: the app updates itself from the .zip)."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent


def find_iscc() -> str:
    candidates = [os.environ.get("ISCC"), shutil.which("iscc")]
    for variable in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = os.environ.get(variable)
        if base:
            candidates += [str(Path(base) / "Inno Setup 6" / "ISCC.exe"), str(Path(base) / "Programs" / "Inno Setup 6" / "ISCC.exe")]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    raise SystemExit("Inno Setup 6 (ISCC.exe) was not found: install it (choco install innosetup) or set ISCC")


def release_folder(given: str | None) -> Path:
    if given:
        return Path(given).resolve()
    found = sorted((ROOT / "dist").glob("LabOrchestra-*-win-x64"), key=lambda p: p.stat().st_mtime)
    if not found:
        raise SystemExit("There is no dist/LabOrchestra-<version>-win-x64: run packaging/package.py on Windows first")
    return found[-1]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--release", help="the release folder (default: the newest in dist/)")
    args = parser.parse_args()
    release = release_folder(args.release)
    current = json.loads((release / "current.json").read_text())["version"]
    info = json.loads((release / "versions" / current / "release.json").read_text())
    if info["platform"] != "win-x64" or not (release / "LabOrchestra.exe").is_file():
        raise SystemExit(f"{release} is not a Windows release folder (no LabOrchestra.exe launcher, or not win-x64)")
    number = [int(x) for x in re.match(r"\d+(\.\d+){0,2}", current).group(0).split(".")]
    number += [0] * (4 - len(number))  # Windows' version resource: four numbers, no suffix
    command = [
        find_iscc(), f"/DAppVersion={current}", f"/DVersionNumber={'.'.join(map(str, number))}", f"/DSourceDir={release}",
        f"/DIconFile={ROOT / 'desktop' / 'LabOrchestra.Tray' / 'Assets' / 'server.ico'}",
        f"/DPlainIconFile={ROOT / 'desktop' / 'LabOrchestra.Tray' / 'Assets' / 'icon.ico'}", f"/DOutputDir={ROOT / 'dist'}", "/Qp", str(HERE / "LabOrchestra.iss"),
    ]
    subprocess.run(command, check=True)
    setup = ROOT / "dist" / f"LabOrchestra-{current}-win-x64-setup.exe"
    print(f"{setup}  ({setup.stat().st_size / 1e6:.0f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
