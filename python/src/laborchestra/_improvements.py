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

# a comment line of its own, anywhere in the file: "# laborchestra: skip a-b, c-d (why)"; what follows the ids is the reason and is ignored
_SKIP = re.compile(r"^[ \t]*#\s*laborchestra:\s*skip\s+([a-z0-9][a-z0-9\-]*(?:\s*,\s*[a-z0-9][a-z0-9\-]*)*)", re.M)
# a default that is clearly not a serial port: an IP address, or host:port (a serial port is "COM3", "/dev/ttyUSB0", "/dev/tty.usbserial-1420")
_NETWORK = re.compile(r"^\d{1,3}(\.\d{1,3}){3}(:\d+)?$|^[^/\\]+:\d+$")
_PORT_NAMES = ("port", "serial_port", "com_port")


def _serial_port_choices(cls: type, options: list[dict]) -> str | None:
    typed = [o["name"] for o in options if o["name"] in _PORT_NAMES and o["type"] == "str" and "choices" not in o and not _NETWORK.match(str(o["default"] or ""))]
    if not typed:
        return None
    names = ", ".join(f"`{n}`" for n in typed)
    return f"the option {names} is typed by hand; the dialog for adding the device could offer the serial ports of the computer"


def _choices_on_the_option(cls: type, options: list[dict]) -> str | None:
    table = getattr(cls, "option_choices", None)
    if not table:
        return None
    names = ", ".join(f"`{n}`" for n in table)
    return f"the list of {names} is named in `option_choices`; it can be said on the option itself"


CHECKS: dict[str, Callable[[type, list[dict]], str | None]] = {
    "serial-port-choices": _serial_port_choices,
    "choices-on-the-option": _choices_on_the_option,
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
        found.update(part.strip() for part in match.group(1).split(","))
    return found


def find(cls: type, options: list[dict]) -> tuple[list[dict[str, Any]], list[str]]:
    """What applies to a device class, ``[{"id", "reason"}]``, and the ids that would apply but the file skips (shown as kept, so a reviewer
    sees them). A check that fails is left out: a suggestion must never stop a device."""
    skip = skipped(cls)
    found, kept = [], []
    for id_, check in CHECKS.items():
        try:
            reason = check(cls, options)
        except Exception:  # noqa: BLE001 - a suggestion is not worth a failing device
            continue
        if not reason:
            continue
        if id_ in skip:
            kept.append(id_)
        else:
            found.append({"id": id_, "reason": reason})
    return found, kept
