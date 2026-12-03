"""Signs and publishes a release: the steps of DEVELOPMENT.md "Releasing", from step 2 on, in one go.

    python packaging/release.py [v0.1.0-alpha.3] [--notes ~/notes-0.1.0-alpha.3.md] [--folder ~/release-0.1.0-alpha.3] [--no-publish] [-y]

Without a tag it takes the newest draft release (the one the `release` workflow made). It then:
  1. lists the assets of the release and downloads the packages into a new, empty folder (the version files are not downloaded),
  2. runs the signing tool on them (packaging/sign): **it asks for the passphrase of your release key in this terminal**, nothing else sees it,
  3. verifies the version files the way an installed copy would,
  4. asks, then uploads them to the release and sets its notes (--notes; the file's text is the release text and the update's notes),
  5. asks, then publishes the draft (a prerelease for a version with a suffix) and replaces `preview.json` of the release `update-preview`.
--no-publish stops after step 3 (nothing is uploaded). Needs the GitHub CLI (`gh auth login`), the .NET SDK and the keys of `laborchestra-sign keys`.
Uploading and publishing are outward steps, so each one asks first (-y answers yes to both).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SIGN = ["dotnet", "run", "--project", str(ROOT / "packaging" / "sign"), "-c", "Release", "--"]


def gh(*args: str, capture: bool = True) -> str:
    done = subprocess.run(["gh", *args], text=True, capture_output=capture, cwd=ROOT)
    if done.returncode != 0:
        raise SystemExit(f"gh {' '.join(args)} failed:\n{done.stderr if capture else ''}")
    return done.stdout if capture else ""


def sign(*args: str) -> None:
    """The signing tool in this terminal (it asks for the passphrase itself)."""
    print("+ laborchestra-sign", " ".join(args), flush=True)
    if subprocess.run([*SIGN, *args], cwd=ROOT).returncode != 0:
        raise SystemExit("Signing failed; nothing was uploaded.")


def confirm(question: str, yes: bool) -> None:
    if yes:
        print(f"{question} yes (-y)")
        return
    if input(f"{question} [y/N] ").strip().lower() not in ("y", "yes"):
        raise SystemExit("Stopped; nothing more was done.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("tag", nargs="?", help="the release's tag (default: the newest draft)")
    parser.add_argument("--notes", help="a file with the release notes (default ~/notes-<version>.md)")
    parser.add_argument("--folder", help="where to download and sign (new or empty; default ~/release-<version>)")
    parser.add_argument("--no-publish", action="store_true", help="stop after signing and verifying")
    parser.add_argument("-y", "--yes", action="store_true", help="do not ask before uploading and publishing")
    args = parser.parse_args()

    repo = json.loads(gh("repo", "view", "--json", "nameWithOwner"))["nameWithOwner"]
    tag = args.tag
    if tag is None:
        drafts = [r for r in json.loads(gh("release", "list", "--json", "tagName,isDraft,createdAt", "--limit", "20")) if r["isDraft"]]
        if not drafts:
            raise SystemExit("There is no draft release. Push a version tag first (the workflow `release` makes the draft).")
        tag = max(drafts, key=lambda r: r["createdAt"])["tagName"]
    version = tag.removeprefix("v")
    preview = "-" in version
    release = json.loads(gh("release", "view", tag, "--json", "assets,isDraft,isPrerelease,url"))

    print(f"\nRelease {tag} ({'draft' if release['isDraft'] else 'PUBLISHED'}, {'prerelease' if preview else 'stable'}) in {repo}:")
    for a in sorted(release["assets"], key=lambda a: a["name"]):
        print(f"  {a['name']:60} {a['size'] / 1e6:8.1f} MB")
    if not release["isDraft"]:
        raise SystemExit("This release is already published; signing only makes sense for a draft.")
    names = [a["name"] for a in release["assets"]]
    missing = [p for p in ("win-x64", "linux-x64", "osx-arm64") if not any(f"-{p}." in n and n.endswith((".zip", ".tar.gz", ".dmg")) for n in names)]
    if missing:
        raise SystemExit(f"The release has no package for {', '.join(missing)}: the workflow did not finish, or an asset was removed.")

    notes = Path(args.notes or Path.home() / f"notes-{version}.md").expanduser()
    if not notes.is_file():
        raise SystemExit(f"The notes file {notes} does not exist (write it, or name one with --notes).")
    folder = Path(args.folder or Path.home() / f"release-{version}").expanduser()
    if folder.exists() and any(folder.iterdir()):
        raise SystemExit(f"{folder} is not empty: use a new folder (--folder), so that nothing old is signed.")
    folder.mkdir(parents=True, exist_ok=True)

    print(f"\nDownloading into {folder} ...")
    patterns = [p for n in names if not n.endswith(".json") for p in ("--pattern", n)]
    gh("release", "download", tag, "--dir", str(folder), *patterns, capture=False)

    print()
    sign("sign", "--packages", str(folder), "--notes", str(notes), "--base-url", f"https://github.com/{repo}/releases/download/{tag}")
    files = [folder / "preview.json"] + ([] if preview else [folder / "stable.json"])
    for f in files:
        if not f.is_file():
            raise SystemExit(f"{f.name} was not written.")
        sign("verify", str(f), "--packages", str(folder), "--channel", f.stem)
    if args.no_publish:
        print(f"\nSigned and verified: {', '.join(f.name for f in files)} in {folder}. Nothing was uploaded.")
        return

    print(f"\nUpload to the draft {tag}: {', '.join(f.name for f in files)}; set its notes from {notes.name}.")
    confirm("Upload?", args.yes)
    gh("release", "upload", tag, *map(str, files), "--clobber", capture=False)
    gh("release", "edit", tag, "--notes-file", str(notes), capture=False)

    print(f"\nPublish {tag} ({'as a prerelease' if preview else 'as the latest stable release'}) and put preview.json into the release update-preview.")
    print("Installed copies hear of the new version from this moment on.")
    confirm("Publish?", args.yes)
    gh("release", "edit", tag, "--draft=false", *(["--prerelease"] if preview else []), capture=False)
    if not any(r["tagName"] == "update-preview" for r in json.loads(gh("release", "list", "--json", "tagName", "--limit", "50"))):
        gh("release", "create", "update-preview", "--prerelease", "--title", "Update channel: preview",
           "--notes", "The version file of the preview channel. Replaced at every release.", capture=False)
    gh("release", "upload", "update-preview", str(folder / "preview.json"), "--clobber", capture=False)
    print(f"\nDone: {release['url']}")


if __name__ == "__main__":
    sys.exit(main())
