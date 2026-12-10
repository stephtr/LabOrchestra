"""Makes the release folder of LabOrchestra for the platform it runs on, and packs it. Its layout is the one an installed LabOrchestra keeps
(desktop/LabOrchestra.Tray/Core/InstallLayout.cs): on Windows and Linux a launcher next to versions/<version>/, on macOS everything in
LabOrchestra.app.

    python packaging/package.py                 -> dist/LabOrchestra-<version>-<platform>/ and the archive next to it
    python packaging/package.py --skip-client   reuse client/dist

Needs on the build machine: the .NET SDK, Node with pnpm, uv, and a C compiler (for pffft). The result needs none of them: it brings the .NET
runtime, the web client, uv, esbuild and the laborchestra wheel. Native code is built on the platform it is for, so there is no cross-building
(CI runs this once on each).
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server" / "LabOrchestra.Server"
WINDOWS = sys.platform == "win32"
EXE = ".exe" if WINDOWS else ""


def host() -> tuple[str, str, str]:
    """(.NET runtime id, esbuild platform package, name of the native pffft library)."""
    machine = platform.machine().lower()
    arch = {"x86_64": "x64", "amd64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(machine)
    if arch is None:
        raise SystemExit(f"Unsupported processor: {machine}")
    system = {"win32": ("win", "win32", "pffft.dll"), "darwin": ("osx", "darwin", "libpffft.dylib"), "linux": ("linux", "linux", "libpffft.so")}[sys.platform]
    return f"{system[0]}-{arch}", f"{system[1]}-{arch}", system[2]


def run(*command, cwd: Path = ROOT) -> None:
    print("+", " ".join(str(c) for c in command), flush=True)
    program = shutil.which(str(command[0])) or str(command[0])  # pnpm is pnpm.cmd on Windows
    subprocess.run([program, *map(str, command[1:])], cwd=cwd, check=True)


def normal(version: str) -> str:
    """The same version as Python's packaging writes it (0.1.0-alpha.1 -> 0.1.0a1): the server says semantic versioning, Python says PEP 440."""
    match = re.fullmatch(r"(\d+\.\d+\.\d+)(?:-(alpha|beta|rc)\.?(\d+))?", version)
    if not match:
        return version
    core, kind, number = match.groups()
    return core if kind is None else f"{core}{ {'alpha': 'a', 'beta': 'b', 'rc': 'rc'}[kind] }{number}"


def version() -> str:
    """The one version of LabOrchestra; the server's and the Python package's must agree."""
    server = re.search(r"<Version>([^<]+)</Version>", (ROOT / "server" / "Directory.Build.props").read_text()).group(1)
    python = re.search(r'^version = "([^"]+)"', (ROOT / "python" / "pyproject.toml").read_text(), re.M).group(1)
    package = re.search(r'^__version__ = "([^"]+)"', (ROOT / "python" / "src" / "laborchestra" / "__init__.py").read_text(), re.M).group(1)
    if normal(server) != python or python != package:
        raise SystemExit(f"The versions differ: server {server}, python/pyproject.toml {python}, laborchestra.__version__ {package}")
    return server


def protocol() -> int:
    text = next(p for p in SERVER.rglob("*.cs") if "class Protocol" in p.read_text("utf-8-sig")).read_text("utf-8-sig")
    return int(re.search(r"Current\s*=\s*(\d+)", text).group(1))


def layout() -> int:
    text = (ROOT / "desktop" / "LabOrchestra.Tray" / "Core" / "InstallLayout.cs").read_text("utf-8-sig")
    return int(re.search(r"const int Version\s*=\s*(\d+)", text).group(1))


def publish_server(out: Path, rid: str, native: str) -> None:
    run("dotnet", "publish", SERVER, "-c", "Release", "-r", rid, "--self-contained", "true", "-p:DebugType=none", "-p:DebugSymbols=false", "-o", out, "--nologo", "-v", "q")
    # the plugins are built into a folder of their own (see their project files), which publish does not take along
    built = SERVER / "bin" / "Release" / "net11.0" / "plugins"
    shutil.rmtree(built, ignore_errors=True)  # nothing from an earlier build, and pffft built anew
    for project in sorted((ROOT / "server" / "Plugins").glob("*/*.csproj")):
        run("dotnet", "build", project, "-c", "Release", "--nologo", "-v", "q")
    if not (built / native).exists():
        raise SystemExit(f"{native} was not built (is there a C compiler? native/build.sh needs bash and clang or cc). A release without it would silently use the slower FFT.")
    shutil.rmtree(out / "plugins", ignore_errors=True)
    shutil.copytree(built, out / "plugins", ignore=shutil.ignore_patterns("*.pdb", "*.lib", "*.exp"))


def release_folder(out: Path, number: str) -> Path:
    """Where the server and everything it uses lies in the package."""
    if sys.platform == "darwin":
        return out / "LabOrchestra.app" / "Contents" / "Resources" / "server"
    return out / "versions" / number


def add_tray(out: Path, release: Path, rid: str, number: str) -> None:
    """The tray app: one file next to the server (Windows, Linux), on macOS the program of the application bundle (without a Dock icon)."""
    project = ROOT / "desktop" / "LabOrchestra.Tray"
    with tempfile.TemporaryDirectory() as temporary:
        # trimmed (see the project file) and not compressed: the archive is as small either way, and an uncompressed file starts without unpacking
        run("dotnet", "publish", project, "-c", "Release", "-r", rid, "--self-contained", "true", "-p:PublishSingleFile=true",
            "-p:IncludeNativeLibrariesForSelfExtract=true", "-p:DebugType=none", "-p:DebugSymbols=false", "-o", temporary, "--nologo", "-v", "q")
        binary = Path(temporary) / f"LabOrchestra{EXE}"
        if sys.platform != "darwin":
            shutil.copy2(binary, release / binary.name)
            return
        contents = out / "LabOrchestra.app" / "Contents"
        (contents / "MacOS").mkdir(parents=True)
        shutil.copy2(binary, contents / "MacOS" / "LabOrchestra")
        icons = Path(temporary) / "LabOrchestra.iconset"
        icons.mkdir()
        source = project / "Assets" / "server-icon-256.png"  # the server app has its own icon (see Assets/make_server_icon.py)
        for size in (16, 32, 128, 256):
            run("sips", "-z", size, size, source, "--out", icons / f"icon_{size}x{size}.png")
        run("iconutil", "-c", "icns", icons, "-o", contents / "Resources" / "LabOrchestra.icns")
        (contents / "Info.plist").write_bytes(plistlib.dumps({
            "CFBundleName": "LabOrchestra Server", "CFBundleDisplayName": "LabOrchestra Server", "CFBundleIdentifier": "com.laborchestra.tray", "CFBundleExecutable": "LabOrchestra",
            "CFBundlePackageType": "APPL", "CFBundleShortVersionString": number, "CFBundleVersion": number, "CFBundleIconFile": "LabOrchestra",
            "LSUIElement": True,  # lives in the menu bar: no Dock icon
            "NSHighResolutionCapable": True,
        }))


def add_launcher(out: Path, rid: str, number: str) -> None:
    """Windows and Linux: the fixed place that starts the current version. (On macOS the bundle is that place.)"""
    if sys.platform == "darwin":
        return
    with tempfile.TemporaryDirectory() as temporary:
        run("dotnet", "publish", ROOT / "desktop" / "LabOrchestra.Launcher", "-c", "Release", "-r", rid, "-p:DebugType=none", "-p:DebugSymbols=false",
            "-p:StripSymbols=true", "-o", temporary, "--nologo", "-v", "q")
        shutil.copy2(Path(temporary) / f"LabOrchestra{EXE}", out / f"LabOrchestra{EXE}")
    (out / "current.json").write_text(json.dumps({"version": number}) + "\n")


def add_client(out: Path, skip: bool) -> None:
    if not skip:
        run("pnpm", "install", "--frozen-lockfile", cwd=ROOT / "client")
        run("pnpm", "build", cwd=ROOT / "client")
    if not (ROOT / "client" / "dist" / "index.html").exists():
        raise SystemExit("client/dist is missing: build the client (or leave out --skip-client)")
    shutil.copytree(ROOT / "client" / "dist", out / "client")


def add_esbuild(tools: Path, licenses: Path, name: str) -> str:
    """The native esbuild of the version in the client's lockfile (builds the widgets of a workspace)."""
    found = sorted((ROOT / "client" / "node_modules" / ".pnpm").glob(f"@esbuild+{name}@*/node_modules/@esbuild/{name}"))
    if not found:
        raise SystemExit(f"esbuild for {name} is not in client/node_modules (pnpm install)")
    package = found[-1]
    shutil.copy2(package / ("esbuild.exe" if WINDOWS else "bin/esbuild"), tools / f"esbuild{EXE}")
    for text in package.parent.parent.parent.parent.glob("esbuild@*/node_modules/esbuild/LICENSE*"):
        shutil.copy(text, licenses / "esbuild-LICENSE.md")
    return json.loads((package / "package.json").read_text())["version"]


def add_uv(tools: Path, licenses: Path) -> str:
    """The uv of the pinned version from PyPI (it makes the Python environments of devices and procedures)."""
    wanted = json.loads((ROOT / "packaging" / "versions.json").read_text())["uv"]
    with tempfile.TemporaryDirectory() as temporary:
        run("uv", "pip", "install", "--quiet", "--no-deps", "--target", temporary, "--python", sys.executable, f"uv=={wanted}")
        binary = next(p for p in Path(temporary).rglob(f"uv{EXE}") if p.is_file())
        shutil.copy2(binary, tools / f"uv{EXE}")
        for text in Path(temporary).glob("uv-*.dist-info/licenses/*"):
            shutil.copy(text, licenses / f"uv-{text.name}")
    return wanted


def sign_macos(out: Path) -> None:
    """macOS: every program in the bundle, then the bundle itself, once everything is in place. The linker signs the tray app's executable
    alone (ad hoc); the Info.plist and the server come afterwards, so the seal no longer matches and a download that Safari marked as
    quarantined is reported as "damaged". Ad hoc (``-``) makes the bundle consistent (the system then says "unidentified developer", which
    can be opened). A Developer ID (``LABORCHESTRA_SIGN_IDENTITY="Developer ID Application: ..."``) signs it properly (hardened runtime, with
    a timestamp); notarizing is a separate step for the author."""
    if sys.platform != "darwin":
        return
    identity = os.environ.get("LABORCHESTRA_SIGN_IDENTITY", "-")
    options = ["--options", "runtime", "--timestamp"] if identity != "-" else ["--timestamp=none"]
    app = out / "LabOrchestra.app"
    programs = [f for f in sorted(app.rglob("*")) if f.is_file() and not f.is_symlink() and b"Mach-O" in subprocess.run(["file", "-b", f], capture_output=True).stdout]
    for program in programs:
        run("codesign", "--force", "--sign", identity, *options, program)
    run("codesign", "--force", "--sign", identity, *options, app)
    run("codesign", "--verify", "--deep", "--strict", app)


def write_archive(folder: Path) -> Path:
    if sys.platform == "darwin":  # the disk image is the package: first installation and updates (packaging/dmg/)
        sys.path.insert(0, str(ROOT / "packaging" / "dmg"))
        import make_dmg as dmg

        return dmg.build(folder)
    if WINDOWS:
        archive = folder.parent / f"{folder.name}.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
            for file in sorted(folder.rglob("*")):
                z.write(file, Path(folder.name) / file.relative_to(folder))
    else:
        archive = folder.parent / f"{folder.name}.tar.gz"  # keeps which files are programs
        with tarfile.open(archive, "w:gz") as t:
            t.add(folder, arcname=folder.name)
    return archive


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--skip-client", action="store_true", help="use client/dist as it is")
    parser.add_argument("--no-archive", action="store_true")
    parser.add_argument("--out", default=str(ROOT / "dist"))
    args = parser.parse_args()

    rid, node_platform, native = host()
    number = version()
    out = Path(args.out).resolve() / f"LabOrchestra-{number}-{rid}"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    release = release_folder(out, number)
    tools, licenses = release / "tools", release / "licenses"

    publish_server(release, rid, native)
    add_tray(out, release, rid, number)
    add_launcher(out, rid, number)
    add_client(release, args.skip_client)
    tools.mkdir()
    licenses.mkdir()
    used = {"esbuild": add_esbuild(tools, licenses, node_platform), "uv": add_uv(tools, licenses)}
    run("uv", "build", "--quiet", "--wheel", ROOT / "python", "--out-dir", release / "python")
    (release / "python" / ".gitignore").unlink(missing_ok=True)
    shutil.copy(ROOT / "native" / "pffft" / "LICENSE.txt", licenses / "pffft-LICENSE.txt")
    for text in (ROOT / "server" / "Plugins" / "Picoscope" / "Vendor").glob("LICENSE*"):
        shutil.copy(text, licenses / f"picoscope-api-{text.name}")
    # one file with every third-party license of the release (folds the files above into it; see notices.py)
    sys.path.insert(0, str(ROOT / "packaging"))
    import notices

    notices.write(release, rid, used)

    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    # release.json marks the folder as a release: the server then uses only what lies in it (see Install.cs)
    (release / "release.json").write_text(json.dumps({
        "name": "LabOrchestra", "version": number, "protocol": protocol(), "layout": layout(), "platform": rid,
        
        "preflight": 1,  # the server answers "--preflight" (an older one would just start): asked only of versions that say so
        "commit": commit,
        "built": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"), "tools": used,
    }, indent="\t") + "\n")

    sign_macos(out)
    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    print(f"\n{out}  ({size / 1e6:.0f} MB)")
    if not args.no_archive:
        archive = write_archive(out)
        print(f"{archive}  ({archive.stat().st_size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
