"""packaging/notices.py: the third-party licenses of a release are complete, and a gap is an error."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _notices():
    spec = importlib.util.spec_from_file_location("notices", ROOT / "packaging" / "notices.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


notices = _notices()
needs_builds = pytest.mark.skipif(
    shutil.which("pnpm") is None or not (ROOT / "client" / "node_modules").is_dir()
    or not all((p / "obj" / "project.assets.json").exists() for p in notices.PROJECTS),
    reason="needs client/node_modules and restored .NET projects",
)


@needs_builds
def test_every_shipped_package_is_in_the_notices_with_a_text():
    text = notices.collect(rid=None)
    # the client's dependencies (types aside) and the build tools whose code is in the output
    dependencies = json.loads((ROOT / "client" / "package.json").read_text())["dependencies"]
    for name in [*dependencies, *notices.BUNDLED_DEV]:
        assert re.search(rf"^{re.escape(name)} \d", text, re.M), name
    # every NuGet package the projects name directly and that ships files
    shipped = notices.shipped_packages(None)
    for project in notices.PROJECTS:
        for name in re.findall(r'PackageReference Include="([^"]+)"', next(project.glob("*.csproj")).read_text()):
            if name in shipped:
                assert re.search(rf"^{re.escape(name)} \d", text, re.M), name
    assert "Jint" in shipped and "react" in dependencies
    # no entry without its text
    for block in text.split("\n" + "-" * 80 + "\n")[1:]:
        assert block.strip() and not block.startswith("=" * 80), block[:200]


def test_a_license_without_a_text_is_an_error():
    with pytest.raises(SystemExit, match="no text for the license WTFPL"):
        notices.standard_text("WTFPL", "Copyright (c) someone", "npm example")
    assert notices.standard_text("GPL-2.0 OR MIT", "Copyright (c) A", "x").startswith("Copyright (c) A\n\nPermission is hereby granted")
    both = notices.standard_text("MIT AND BSD-3-Clause", "", "x")
    assert "Permission is hereby granted" in both and "Neither the name of the copyright holder" in both


def test_the_files_of_the_release_are_folded_in_and_an_unknown_one_is_an_error(tmp_path: Path):
    licenses = tmp_path / "licenses"
    licenses.mkdir()
    for name in ["uv-LICENSE-MIT", "esbuild-LICENSE.md", "pffft-LICENSE.txt", "picoscope-api-LICENSE.md"]:
        (licenses / name).write_text(f"text of {name}")
    entries = notices.folded_entries(licenses, {"uv": "0.9.0"})
    assert [e.name for e in entries][:3] == ["uv", "esbuild", "pffft"] and entries[0].version == "0.9.0"
    assert list(licenses.iterdir()) == []  # one file in the end: the folded ones are gone

    for name in ["uv-LICENSE-MIT", "esbuild-LICENSE.md", "pffft-LICENSE.txt", "picoscope-api-LICENSE.md", "mystery-LICENSE"]:
        (licenses / name).write_text("x")
    with pytest.raises(SystemExit, match="mystery-LICENSE"):
        notices.folded_entries(licenses, {})


def test_a_long_text_is_printed_once():
    long = "notice " * 1000
    entries = [notices.Entry("A", "1", "MIT", "", long, "nuget"), notices.Entry("B", "2", "MIT", "", long, "nuget")]
    text = notices.render([("Section", entries)])
    assert text.count(long.strip()) == 1 and "The same text as for A 1 above." in text
