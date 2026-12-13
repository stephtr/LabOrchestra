"""One version for everything that is released together."""

import re

import laborchestra
from packaging.version import Version
from helpers import ROOT


def test_the_server_and_the_python_package_have_the_same_version():
    server = re.search(r"<Version>([^<]+)</Version>", (ROOT / "server" / "Directory.Build.props").read_text()).group(1)
    project = re.search(r'^version = "([^"]+)"', (ROOT / "python" / "pyproject.toml").read_text(), re.M).group(1)
    # the same version in two spellings: the server's is semantic versioning (0.1.0-alpha.1 is 0.1.0a1; a release without a suffix is the same in both), Python's is PEP 440 (0.1.0a1)
    assert Version(server) == Version(project) == Version(laborchestra.__version__)
    assert str(Version(server)) == project == laborchestra.__version__  # and Python's is the normal form of it, as a package index writes it
    # the lock file records the package's own version: a stale one is rewritten by every `uv run` (run `uv lock` in python/ after a version change)
    lock = re.search(r'\[\[package\]\]\nname = "laborchestra"\nversion = "([^"]+)"', (ROOT / "python" / "uv.lock").read_text()).group(1)
    assert lock == project, f"python/uv.lock says laborchestra {lock}, pyproject.toml {project}: run `uv lock` in python/"
