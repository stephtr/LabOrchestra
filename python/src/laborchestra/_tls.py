"""Which certificates a connection to a LabOrchestra server accepts.

The system's own trust, plus the certificate that ``laborchestra trust`` saved for exactly this server (host and port), plus the
file that ``LABORCHESTRA_CA_FILE`` names. The saved file matters because Python does not look into the macOS keychain (or the
browsers' stores), and so that a remote worker needs nothing but the one command.
"""

from __future__ import annotations

import os
import re
import ssl
import sys
from pathlib import Path
from urllib.parse import urlsplit


def trust_dir() -> Path:
    if os.environ.get("LABORCHESTRA_TRUST_DIR"):
        return Path(os.environ["LABORCHESTRA_TRUST_DIR"])
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "laborchestra" / "trusted"


def host_and_port(url: str) -> tuple[str, int]:
    parts = urlsplit(url)
    if not parts.hostname:
        raise ValueError(f"'{url}' is not an address such as https://lab-pc:5443")
    return parts.hostname.lower(), parts.port or 443


def trusted_file(url: str) -> Path:
    host, port = host_and_port(url)
    return trust_dir() / f"{re.sub(r'[^a-z0-9.-]', '_', host)}_{port}.pem"


def context(url: str, ca_file: str | None = None) -> ssl.SSLContext:
    result = ssl.create_default_context(cafile=ca_file or os.environ.get("LABORCHESTRA_CA_FILE") or None)
    saved = trusted_file(url)
    if saved.is_file():
        result.load_verify_locations(cafile=str(saved))
    return result


def not_trusted(reason: str, url: str) -> str:
    host, port = host_and_port(url)
    return (
        f"The server's certificate is not trusted ({reason}). To trust it on this computer: laborchestra trust --url https://{host}:{port} "
        "--fingerprint <the one that the LabOrchestra computer shows>. If you did that before, the server may have a new certificate "
        "(or this is not your server). A lab with its own certificate authority sets LABORCHESTRA_CA_FILE to its certificate file."
    )
