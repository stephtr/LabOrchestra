"""Opens the disk image like a user would: mounts it, checks that the app is in it with a valid seal, that the Applications link and the window
layout are there, and detaches it again.    python packaging/dmg/test_dmg.py dist/LabOrchestra-<version>-osx-arm64.dmg"""

from __future__ import annotations

import plistlib
import subprocess
import sys
from pathlib import Path


def main() -> None:
    image = Path(sys.argv[1]).resolve()
    out = subprocess.run(["hdiutil", "attach", image, "-nobrowse", "-readonly", "-plist"], check=True, capture_output=True).stdout
    mount = next(Path(e["mount-point"]) for e in plistlib.loads(out)["system-entities"] if "mount-point" in e)
    try:
        app = mount / "LabOrchestra.app"
        assert app.is_dir(), f"no LabOrchestra.app in {mount}"
        assert (mount / "Applications").is_symlink() and str((mount / "Applications").readlink()) == "/Applications", "no link to /Applications"
        assert (mount / ".DS_Store").exists(), "no window layout (.DS_Store)"
        assert (mount / ".background").exists() or any(mount.glob(".background*")), "no background picture"
        subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
        assert (app / "Contents" / "MacOS" / "LabOrchestra").exists()
        print(f"ok   {image.name}: the app (valid seal), the Applications link, layout and background")
    finally:
        subprocess.run(["hdiutil", "detach", mount, "-force"], capture_output=True)


if __name__ == "__main__":
    main()
