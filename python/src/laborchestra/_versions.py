"""Whether this package is older than the server it talks to.

The server and the package share their version (the release bundles the package). Device environments the server builds get its own
copy, but a ``pip install`` in a notebook, a remote worker or the AI bridge stays at whatever was installed, and a lab forgets to update
it. Within one protocol everything still works, only newer things are missing, so it is a warning (once per process), not an error,
and only when PyPI has the server's version (otherwise there is nothing to update to).
"""

from __future__ import annotations

import logging
import re

log = logging.getLogger("laborchestra")

_warned = False
# a pre-release comes before its release: 0.1.0a2 < 0.1.0b1 < 0.1.0rc1 < 0.1.0
_PRE = {"a": 0, "alpha": 0, "b": 1, "beta": 1, "rc": 2, "preview": 2}
_VERSION = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:[-.]?(alpha|beta|preview|rc|a|b)\.?(\d+)?)?", re.IGNORECASE)


def parse(text: str) -> tuple[int, int, int, int, int] | None:
    """``0.1.3``, ``0.1.0a2`` (PEP 440) or ``0.1.0-alpha.2`` (the server's form) as a tuple that sorts as the versions do; None for
    anything else (a development build), which is never compared."""
    match = _VERSION.match(text.strip())
    if not match:
        return None
    major, minor, patch, pre, number = match.groups()
    rank = _PRE[pre.lower()] if pre else 3
    return int(major), int(minor), int(patch), rank, int(number or 0)


def pep440(text: str) -> str:
    """The server's version as pip writes it (``0.1.0-alpha.2`` -> ``0.1.0a2``)."""
    match = _VERSION.match(text.strip())
    if not match:
        return text
    major, minor, patch, pre, number = match.groups()
    short = {"alpha": "a", "beta": "b", "preview": "rc"}.get((pre or "").lower(), (pre or "").lower())
    return f"{major}.{minor}.{patch}" + (f"{short}{number or 0}" if pre else "")


def outdated_message(server: str | None, package: str | None = None) -> str | None:
    """The warning when ``package`` (this one by default) is older than ``server``, else None."""
    if not server:
        return None
    if package is None:
        from . import __version__ as package  # here: the package sets its version after importing its modules
    mine, theirs = parse(package), parse(server)
    if mine is None or theirs is None or mine >= theirs:
        return None
    wanted = pep440(server)
    return (f"This laborchestra package is {package}, the server is {server}: things the server has may be missing here. "
            f'Update it: pip install -U "laborchestra=={wanted}" (or uvx --from "laborchestra=={wanted}" ...)')


def on_pypi(version: str, timeout: float = 5) -> bool:
    """Whether PyPI has this version of the package. Nothing about the lab is sent: the request names only the version."""
    import urllib.error
    import urllib.request

    request = urllib.request.Request(f"https://pypi.org/pypi/laborchestra/{version}/json", headers={"User-Agent": "laborchestra-version-check"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False  # not published (404), or no network: then the advice could not be followed anyway


def warn_if_outdated(server: str | None, published=on_pypi) -> None:
    """Warns once per process when this package is older than ``server`` and PyPI has the server's version (a server whose package
    exists only in its own release, not yet uploaded, gives no advice that could not be followed). The check runs in a thread, so that
    connecting does not wait for PyPI."""
    global _warned
    message = outdated_message(server)
    if not message or _warned:
        return
    _warned = True

    def check() -> None:
        if published(pep440(server)):
            log.warning(message)
        else:
            log.debug("The server is %s, this package older, but PyPI has no %s: no update to advise", server, pep440(server))

    import threading

    threading.Thread(target=check, name="laborchestra-version-check", daemon=True).start()
