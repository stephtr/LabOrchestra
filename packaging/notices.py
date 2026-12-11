"""THIRD-PARTY-NOTICES.txt of a release: the license of every piece of other people's code the release ships.

MIT, BSD and Apache allow redistribution only together with the copyright line and the license text, so the release carries them in one
file. Collected at packaging time, so that it follows the lockfiles:

- the web client: the npm packages of its production dependencies (``pnpm licenses list --prod``) and the parts of build tools that end
  up in the output (the Tailwind compiler the server runs, Vite's small runtime helpers);
- the server, its plugins, the tray app and the launcher: every NuGet package with files that are shipped (``project.assets.json`` of each
  project after the publish), its license file or, for a package that only names its license (most do), the standard text of that license
  (``license-texts/``) under the package's copyright line;
- the .NET runtime of the self-contained publish (its pack has LICENSE and THIRD-PARTY-NOTICES);
- what ``package.py`` put into ``licenses/`` before (uv, esbuild, pffft, the PicoScope API files): folded in, the separate files removed.

A package without a license text that can be found is an error, never a silent gap.

    python packaging/notices.py --out <file> [--release <release folder>] [--rid <rid>]

writes the file on its own (without ``--release``: the parts that need a publish, the runtime and the folded files, are left out).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEXTS = Path(__file__).resolve().parent / "license-texts"
CLIENT = ROOT / "client"
# .NET projects whose output goes into a release
PROJECTS = [ROOT / "server" / "LabOrchestra.Server", ROOT / "desktop" / "LabOrchestra.Tray", ROOT / "desktop" / "LabOrchestra.Launcher",
            *sorted(p.parent for p in (ROOT / "server" / "Plugins").glob("*/*.csproj"))]
# build tools of the client whose code is in the output (see client/gen-shims.mjs and Vite's preload helper)
BUNDLED_DEV = ["tailwindcss", "vite"]
# npm packages with types only: nothing of them is in the output
TYPES_ONLY = re.compile(r"^(@types/.*|csstype)$")
LICENSE_FILE = re.compile(r"^(licen[cs]e|copying|notice|third-party-notices)", re.I)
RULE, THIN = "=" * 80, "-" * 80


class Entry:
    def __init__(self, name: str, version: str, license: str, url: str, text: str, origin: str):
        self.name, self.version, self.license, self.url, self.text, self.origin = name, version, license, url, text.strip(), origin

    def render(self, same_as: str = "") -> str:
        head = f"{self.name} {self.version}".strip() + (f" ({self.license})" if self.license else "")
        lines = [RULE, head]
        if self.url:
            lines.append(self.url)
        lines += [THIN, f"The same text as for {same_as} above." if same_as else self.text, ""]
        return "\n".join(lines)


def standard_text(expression: str, copyright: str, what: str) -> str:
    """The text of an SPDX expression (``MIT``, ``MIT OR Apache-2.0``, ``A AND B``) under the copyright line."""
    expression = expression.strip().strip("()")
    if " OR " in expression:  # the choice is ours: the first one we have the text of
        for choice in expression.split(" OR "):
            if (TEXTS / f"{choice.strip()}.txt").exists():
                return standard_text(choice, copyright, what)
    parts = [p.strip() for p in expression.split(" AND ")]
    missing = [p for p in parts if not (TEXTS / f"{p}.txt").exists()]
    if missing:
        raise SystemExit(f"{what}: no text for the license {', '.join(missing)} (add it to packaging/license-texts/)")
    body = "\n\n".join((TEXTS / f"{p}.txt").read_text(encoding="utf-8") for p in parts)
    return (f"{copyright.strip()}\n\n" if copyright.strip() else "") + body


def files_text(files: list[Path]) -> str:
    return "\n\n".join(f.read_text(encoding="utf-8", errors="replace").strip() for f in files)


# --- npm -------------------------------------------------------------------------------------------------------------------------------------

def _pnpm(*args: str) -> dict:
    pnpm = shutil.which("pnpm")
    if not pnpm:
        raise SystemExit("pnpm is needed for the notices of the client's packages")
    out = subprocess.run([pnpm, "licenses", "list", "--json", *args], cwd=CLIENT, capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def npm_entries() -> list[Entry]:
    found: dict[tuple[str, str], Entry] = {}

    def add(license: str, package: dict) -> None:
        name = package["name"]
        if TYPES_ONLY.match(name):
            return
        for version, path in zip(package["versions"], package["paths"]):
            folder = Path(path)
            files = sorted(f for f in folder.iterdir() if f.is_file() and LICENSE_FILE.match(f.name))
            author = package.get("author") or ""
            text = files_text(files) if files else standard_text(license, f"Copyright (c) {author}" if author else "", f"npm {name}")
            if name == "vite":  # its file goes on with the licenses of what Vite itself bundles; only its own runtime helpers reach our output
                text = text.split("# Licenses of bundled dependencies")[0]
            found[(name, version)] = Entry(name, version, license, package.get("homepage") or "", text, "npm")

    for license, packages in _pnpm("--prod").items():
        for package in packages:
            add(license, package)
    everything = _pnpm()
    for license, packages in everything.items():
        for package in packages:
            if package["name"] in BUNDLED_DEV:
                add(license, package)
    missing = [n for n in BUNDLED_DEV if not any(k[0] == n for k in found)]
    if missing:
        raise SystemExit(f"not in client/node_modules: {', '.join(missing)} (pnpm install)")
    return sorted(found.values(), key=lambda e: (e.name.lower(), e.version))


# --- NuGet -----------------------------------------------------------------------------------------------------------------------------------

def nuget_root() -> Path:
    if os.environ.get("NUGET_PACKAGES"):
        return Path(os.environ["NUGET_PACKAGES"])
    out = subprocess.run(["dotnet", "nuget", "locals", "global-packages", "--list"], capture_output=True, text=True).stdout
    match = re.search(r"global-packages:\s*(.+)", out)
    return Path(match.group(1).strip()) if match else Path.home() / ".nuget" / "packages"


def shipped_packages(rid: str | None) -> dict[str, str]:
    """name -> version of every package with runtime or native files in one of the projects."""
    packages: dict[str, str] = {}
    for project in PROJECTS:
        if project.name == "LabOrchestra.Launcher" and rid and rid.startswith("osx"):
            continue  # not part of the macOS release (the bundle is the fixed place), so it was never restored there
        assets = project / "obj" / "project.assets.json"
        if not assets.exists():
            raise SystemExit(f"{assets} is missing: restore or build {project.name} first")
        data = json.loads(assets.read_text(encoding="utf-8"))
        targets = data["targets"]
        key = next((k for k in targets if rid and k.endswith("/" + rid)), next(iter(targets)))
        for library, info in targets[key].items():
            if info.get("type") != "package":
                continue
            files = [a for part in ("runtime", "native", "runtimeTargets") for a in info.get(part, {}) if not a.endswith("_._")]
            if files:
                name, version = library.split("/", 1)
                packages[name] = version
    return packages


def nuspec(folder: Path) -> dict[str, str]:
    spec = next(folder.glob("*.nuspec"))
    root = ET.parse(spec).getroot()
    ns = root.tag.split("}")[0] + "}" if root.tag.startswith("{") else ""
    meta = root.find(f"{ns}metadata")
    get = lambda tag: (meta.findtext(f"{ns}{tag}") or "").strip()
    license = meta.find(f"{ns}license")
    return {"copyright": get("copyright"), "url": get("projectUrl"), "authors": get("authors"),
            "license": (license.text or "").strip() if license is not None else "", "license_type": license.get("type", "") if license is not None else "",
            "license_url": get("licenseUrl")}


def nuget_entries(rid: str | None) -> list[Entry]:
    root = nuget_root()
    entries = []
    for name, version in sorted(shipped_packages(rid).items(), key=lambda kv: kv[0].lower()):
        folder = root / name.lower() / version.lower()
        if not folder.exists():
            raise SystemExit(f"NuGet package {name} {version} is not in {root}")
        spec = nuspec(folder)
        files = sorted(f for f in folder.iterdir() if f.is_file() and LICENSE_FILE.match(f.name))
        files += sorted(f for f in (folder / "notices").glob("*") if f.is_file())
        if spec["license_type"] == "file" and (folder / spec["license"]).exists() and folder / spec["license"] not in files:
            files.insert(0, folder / spec["license"])
        license = spec["license"] if spec["license_type"] == "expression" else ""
        copyright = spec["copyright"] or (f"Copyright (c) {spec['authors']}" if spec["authors"] else "")
        if files:
            text = (copyright + "\n\n" if copyright and license else "") + files_text(files)
        elif license:
            text = standard_text(license, copyright, f"NuGet {name}")
        else:
            raise SystemExit(f"NuGet {name} {version}: no license file and no license expression (licenseUrl {spec['license_url'] or 'none'})")
        entries.append(Entry(name, version, license, spec["url"], text, "nuget"))
    return entries


# --- the .NET runtime ------------------------------------------------------------------------------------------------------------------------

def runtime_entries(release: Path, rid: str) -> list[Entry]:
    config = release / "LabOrchestra.Server.runtimeconfig.json"
    frameworks = json.loads(config.read_text(encoding="utf-8"))["runtimeOptions"].get("includedFrameworks", [])
    if not frameworks:
        raise SystemExit(f"{config} names no included frameworks: is the server published self-contained?")
    dotnet = Path(shutil.which("dotnet") or "dotnet").resolve().parent
    entries = []
    for framework in frameworks:
        name, version = framework["name"], framework["version"]
        pack = f"{name}.Runtime.{rid}"
        places = [nuget_root() / pack.lower() / version, dotnet / "packs" / pack / version]
        folder = next((p for p in places if p.exists()), None)
        if folder is None:
            raise SystemExit(f"the runtime pack {pack} {version} was not found (looked in {', '.join(map(str, places))})")
        files = sorted(f for f in folder.iterdir() if f.is_file() and LICENSE_FILE.match(f.name))
        url = "https://github.com/dotnet/aspnetcore" if "AspNetCore" in name else "https://github.com/dotnet/runtime"
        entries.append(Entry(f"{name} (.NET runtime)", version, "MIT", url, files_text(files), "runtime"))
    return entries


# --- files package.py put there --------------------------------------------------------------------------------------------------------------

FOLDED = [  # (file name pattern in licenses/, name, url)
    (r"^uv-", "uv", "https://github.com/astral-sh/uv"),
    (r"^esbuild-", "esbuild", "https://github.com/evanw/esbuild"),
    (r"^pffft-", "pffft", "https://bitbucket.org/jpommier/pffft"),
    (r"^picoscope-api-", "PicoSDK C# wrappers (Pico Technology)", "https://github.com/picotech/picosdk-c-sharp-examples"),
]


def folded_entries(licenses: Path, tools: dict[str, str]) -> list[Entry]:
    entries, used = [], set()
    for pattern, name, url in FOLDED:
        files = sorted(f for f in licenses.iterdir() if re.match(pattern, f.name))
        if not files:
            raise SystemExit(f"licenses/ has no file for {name}")
        used.update(files)
        entries.append(Entry(name, tools.get(name, ""), "", url, files_text(files), "bundled"))
    rest = [f.name for f in licenses.iterdir() if f not in used and f.name != "THIRD-PARTY-NOTICES.txt"]
    if rest:
        raise SystemExit(f"licenses/ has files notices.py does not know: {', '.join(rest)} (add them to FOLDED)")
    for f in used:
        f.unlink()
    return entries


def render(sections: list[tuple[str, list[Entry]]]) -> str:
    head = ("LabOrchestra includes software written by others. Their licenses ask that the copyright notices and license texts go along\n"
            "with it; they follow, grouped by where the code is used. LabOrchestra's own license is in LICENSE (GPL-3.0) and LICENSING.md\n"
            "of its source: https://github.com/stephtr/LabOrchestra\n")
    out = [head, "Contents:"]
    for title, entries in sections:
        if entries:
            out.append(f"\n  {title}")
            out += [f"    {e.name} {e.version}".rstrip() + (f" ({e.license})" if e.license else "") for e in entries]
    first: dict[str, str] = {}  # text -> the entry that printed it (the native packages of Skia and HarfBuzz carry the same 138 KB)
    for title, entries in sections:
        if not entries:
            continue
        out += ["", RULE, f"{title.upper()} ({len(entries)})", RULE, ""]
        for e in entries:
            same = first.get(e.text, "") if len(e.text) > 2000 else ""
            first.setdefault(e.text, f"{e.name} {e.version}".strip())
            out.append(e.render(same))
    return "\n".join(out).rstrip() + "\n"


def collect(rid: str | None, release: Path | None = None, tools: dict[str, str] | None = None) -> str:
    sections = [("Tools that come with it", folded_entries(release / "licenses", tools or {}) if release else []),
                (".NET runtime", runtime_entries(release, rid) if release and rid else []),
                ("Server, plugins and tray app (NuGet packages)", nuget_entries(rid)),
                ("Web client (npm packages)", npm_entries())]
    return render(sections)


def write(release: Path, rid: str, tools: dict[str, str]) -> Path:
    """Called by package.py once the release folder has everything."""
    target = release / "licenses" / "THIRD-PARTY-NOTICES.txt"
    target.write_text(collect(rid, release, tools), encoding="utf-8")
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", required=True)
    parser.add_argument("--release", help="a release folder (adds the runtime and the files of licenses/; they are removed from there)")
    parser.add_argument("--rid")
    args = parser.parse_args()
    release = Path(args.release) if args.release else None
    Path(args.out).write_text(collect(args.rid, release), encoding="utf-8")


if __name__ == "__main__":
    main()
