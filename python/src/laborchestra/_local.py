"""Finds the LabOrchestra server on this computer, for what is started by hand on it (``laborchestra dev``): its address and its passphrase
from the settings file that the server reads, so that nothing has to be copied into a command or a launch configuration."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from .errors import LabOrchestraError

DEFAULT_URL = "http://127.0.0.1:5095"


def settings_file() -> Path:
    """Where the server keeps config.json (the tray app writes it there): ``LABORCHESTRA_CONFIG_FILE``, else next to its data folder."""
    if named := os.environ.get("LABORCHESTRA_CONFIG_FILE"):
        return Path(named)
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "LabOrchestra" / "config.json"


def find_server(url: str | None = None, token: str | None = None) -> tuple[str, str]:
    """(address, passphrase or token): what is given, else the environment, else the settings of the server on this computer."""
    url = url or os.environ.get("LABORCHESTRA_URL")
    token = token or os.environ.get("LABORCHESTRA_TOKEN")
    if url and token:
        return url.rstrip("/"), token
    file = settings_file()
    settings: dict = {}
    try:
        if file.exists():
            loaded = json.loads(file.read_text(encoding="utf-8"))
            settings = loaded if isinstance(loaded, dict) else {}
    except (OSError, ValueError) as e:
        raise LabOrchestraError(f"{file} cannot be read: {e}") from None
    if not url:
        first = str(settings.get("urls") or DEFAULT_URL).split(";")[0].strip()
        for any_address in ("//*", "//+", "//0.0.0.0", "//[::]"):
            first = first.replace(any_address, "//127.0.0.1")
        url = first
    if not token:
        token = str(settings["passphrase"]).strip() if settings.get("passphrase") else None
    if not token:
        data = Path(str(settings["data_dir"])) if settings.get("data_dir") else file.parent
        if not data.is_absolute():
            data = file.parent / data  # relative to the settings file, as the server reads it
        passphrase = data / "passphrase"
        try:
            token = passphrase.read_text(encoding="utf-8").strip() if passphrase.exists() else None
        except OSError:
            token = None
    if not token:
        raise LabOrchestraError(
            f"No passphrase found for the server at {url}: give --token (or LABORCHESTRA_TOKEN), or --url and --token for another server. "
            f"The settings were looked for in {file} (LABORCHESTRA_CONFIG_FILE names another file)."
        )
    return url.rstrip("/"), token
