"""Builds started by the tests must not leave MSBuild nodes behind: on Windows such a node keeps the plugin DLLs of the server's build folder locked,
and the next test's build then fails with "the file is locked by .NET Host"."""

import os

os.environ.setdefault("MSBUILDDISABLENODEREUSE", "1")
os.environ.setdefault("DOTNET_CLI_USE_MSBUILD_SERVER", "0")
os.environ.setdefault("UseSharedCompilation", "false")
