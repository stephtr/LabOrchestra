"""Makes the macOS disk image for the first installation: the window with the app, an arrow and the Applications folder (background.png). It is the macOS
package: first installation and updates (the updater mounts it, see Core/Updates/UpdateFiles.cs); package.py calls build().

    python packaging/dmg/make_dmg.py [dist/LabOrchestra-<version>-osx-arm64]     -> dist/LabOrchestra-<version>-osx-arm64.dmg

Needs macOS (hdiutil, tiffutil) and `pip install dmgbuild` (pure Python: it writes the window's layout itself, so no Finder and no screen is
needed, which is why it works on a CI runner). Signing: the app inside was signed by package.py; the image itself is signed with
LABORCHESTRA_SIGN_IDENTITY when that is a Developer ID (ad hoc images need no signature).
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
APP_POSITION, FOLDER_POSITION = (170, 190), (470, 190)  # the same places make_background.py draws the arrow between


def build(folder: Path) -> Path:
    """The disk image of a release folder (the one with LabOrchestra.app in it), next to it."""
    if sys.platform != "darwin":
        raise SystemExit("A disk image is built on macOS.")
    import dmgbuild

    folder = folder.resolve()
    app = folder / "LabOrchestra.app"
    image = folder.parent / f"{folder.name}.dmg"
    image.unlink(missing_ok=True)

    with tempfile.TemporaryDirectory() as temporary:
        # one file for both screen densities: Finder picks the sharp one on a Retina display
        background = Path(temporary) / "background.tiff"
        subprocess.run(["tiffutil", "-cathidpicheck", HERE / "background.png", HERE / "background@2x.png", "-out", background], check=True, capture_output=True)
        settings = {
            "format": "UDZO",
            "filesystem": "HFS+",
            "files": [str(app)],
            "symlinks": {"Applications": "/Applications"},
            "icon": str(app / "Contents" / "Resources" / "LabOrchestra.icns"),  # the icon of the mounted volume
            "background": str(background),
            "window_rect": ((200, 160), (640, 446)),  # the window includes the title bar and the bottom bar: 400 points are left for the picture
            "icon_size": 112,
            "text_size": 13,
            "icon_locations": {"LabOrchestra.app": APP_POSITION, "Applications": FOLDER_POSITION},
            "show_status_bar": False,
            "show_tab_view": False,
            "show_toolbar": False,
            "show_pathbar": False,
            "show_statusbar": False,
            "show_sidebar": False,
            "default_view": "icon-view",
            "arrange_by": None,
        }
        dmgbuild.build_dmg(str(image), "LabOrchestra", settings=settings)

    identity = os.environ.get("LABORCHESTRA_SIGN_IDENTITY", "-")
    if identity != "-":
        subprocess.run(["codesign", "--force", "--sign", identity, "--timestamp", image], check=True)
    return image


def main() -> None:
    folders = sorted(f for f in (ROOT / "dist").glob("LabOrchestra-*-osx-*") if f.is_dir()) if len(sys.argv) < 2 else [Path(sys.argv[1])]
    if not folders:
        raise SystemExit("No release folder: run packaging/package.py first, or name it.")
    image = build(folders[-1])
    print(f"{image}  ({image.stat().st_size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
