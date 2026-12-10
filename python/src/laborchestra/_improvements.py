"""Suggested improvements of a device file: what a newer LabOrchestra offers that the file does not use yet.

Each check looks at a device class as it was loaded and returns why the improvement applies to it (or None). Its text, what to change and how,
is the note ``docs/ai/improvements/<id>.md`` that comes with the server; a test makes sure that every check has a note and every note a check.
The worker sends what applies with the schema, and the server lists it in the workspace (``.laborchestra/improvements.md``) for a coding agent
to work through. Nothing here changes a file. A file that should stay as it is says so with a comment: ``# laborchestra: skip <id>``.
"""

from __future__ import annotations

import inspect
import re
from typing import Any, Callable

_SKIP = re.compile(r"^[ \t]*#\s*laborchestra:\s*skip\s+([A-Za-z0-9_, \-]+)", re.M)  # a comment line of its own
_PORT_NAMES = ("port", "serial_port", "com_port")


def _serial_port_choices(cls: type, options: list[dict]) -> str | None:
    typed = [o["name"] for o in options if o["name"] in _PORT_NAMES and o["type"] == "str" and "choices" not in o]
    if not typed:
        return None
    names = ", ".join(f"`{n}`" for n in typed)
    return f"the option {names} is typed by hand; the dialog for adding the device could offer the serial ports of the computer"


CHECKS: dict[str, Callable[[type, list[dict]], str | None]] = {
    "serial-port-choices": _serial_port_choices,
}


def skipped(cls: type) -> set[str]:
    """The checks the file of the class switched off (``# laborchestra: skip a, b``)."""
    try:
        source = inspect.getsourcefile(cls)
        text = open(source, encoding="utf-8").read() if source else ""
    except (OSError, TypeError):
        return set()
    found: set[str] = set()
    for match in _SKIP.finditer(text):
        found.update(part.strip() for part in match.group(1).split(",") if part.strip())
    return found


def find(cls: type, options: list[dict]) -> list[dict[str, Any]]:
    """The improvements that apply to a device class: ``[{"id", "reason"}]``. A check that fails is left out (it must never stop a device)."""
    skip = skipped(cls)
    found = []
    for id_, check in CHECKS.items():
        if id_ in skip:
            continue
        try:
            reason = check(cls, options)
        except Exception:  # noqa: BLE001 - a suggestion is not worth a failing device
            continue
        if reason:
            found.append({"id": id_, "reason": reason})
    return found
