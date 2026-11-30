"""One version for everything that is released together."""

import re

import laborchestra
from helpers import ROOT


def test_the_server_and_the_python_package_have_the_same_version():
    server = re.search(r"<Version>([^<]+)</Version>", (ROOT / "server" / "Directory.Build.props").read_text()).group(1)
    project = re.search(r'^version = "([^"]+)"', (ROOT / "python" / "pyproject.toml").read_text(), re.M).group(1)
    assert server == project == laborchestra.__version__
