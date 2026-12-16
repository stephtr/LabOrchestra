"""Lists an option is picked from, declared on the option itself: the dialog for adding a device offers them in a drop-down.

``port: SerialPort = ""`` (the serial ports of the computer), ``camera: DeviceRef[Camera]`` (the devices with a profile), or for a lookup of the
driver's own ``serial: Annotated[str, Choices("find_units")] = ""``. The value the device gets is a plain ``str`` in every case.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, TypeVar

_PROFILE_NAME = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)*$")


@dataclass(frozen=True)
class Choices:
    """The list an option is picked from: ``serial: Annotated[str, Choices("find_units")] = ""``.

    ``source`` is a list LabOrchestra makes (``"serial_ports"``, ``"ip_addresses"``, ``"devices"``, ``"devices:<profile>"``; ``SerialPort``,
    ``IpAddress`` and ``DeviceRef`` are ready-made names for them), or the name of a ``@staticmethod`` of the device class that returns the choices: strings,
    ``(value, label)`` pairs or dicts with ``value`` and ``label``. Such a lookup runs in the device's own environment when the dialog asks, so it
    can use the vendor's library (the connected units). A list of LabOrchestra's own needs no code of the driver to run.

    ``source`` may also be the list itself, in the same shapes: ``family: Annotated[str, Choices([("auto", "From *IDN?"), *FAMILIES])] = "auto"``.
    It is offered with its labels, and any other value is refused before the driver sees it, as with a ``Literal[...]``; use it where the values
    are in a table already or need labels.

    For a lookup used by several options, name it once: ``PicoUnit = Annotated[str, Choices("find_units")]``, then ``serial: PicoUnit = ""``.
    """

    source: str | tuple[tuple[str, str], ...]

    def __post_init__(self) -> None:
        if not isinstance(self.source, str):
            object.__setattr__(self, "source", tuple(normalize(self.source)))


def normalize(items: Any) -> list[tuple[str, str]]:
    """Choices as ``(value, label)`` pairs of text, from strings, pairs or dicts with ``value`` and ``label``."""
    pairs = []
    for item in items:
        if isinstance(item, dict):
            value, label = item["value"], item.get("label", item["value"])
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            value, label = item
        else:
            value = label = item
        pairs.append((str(value), str(label)))
    return pairs


#: An option holding a serial port (``"COM3"``, ``"/dev/ttyUSB0"``): the dialog offers the serial ports of the server's computer.
#: ``port: SerialPort = ""``; the driver gets the text as typed.
SerialPort = Annotated[str, Choices("serial_ports")]

#: An option holding the network address of an instrument (``"192.168.50.20"``): the dialog offers the instruments that LabOrchestra's DHCP server for
#: instruments gives an address to, by their names, and the address can be typed as well. ``host: IpAddress = ""``; the driver gets the text as typed.
IpAddress = Annotated[str, Choices("ip_addresses")]


def is_kind(source: Any) -> bool:
    """Whether ``source`` names a list LabOrchestra makes (not a lookup of the driver)."""
    return isinstance(source, str) and (source in ("serial_ports", "ip_addresses", "devices") or (source.startswith("devices:") and bool(_PROFILE_NAME.match(source[8:]))))


if TYPE_CHECKING:  # for an editor, DeviceRef[Camera] is a str (the id); a profile that is not one is refused
    from typing_extensions import TypeAliasType

    from .profiles import Profile

    _P = TypeVar("_P", bound=Profile)
    DeviceRef = TypeAliasType("DeviceRef", str, type_params=(_P,))
else:

    class DeviceRef:
        """An option holding the id of another device of this server: ``camera: DeviceRef[Camera]`` (from ``laborchestra.profiles``) offers the
        devices with that profile, a plain ``DeviceRef`` every device. A profile of the lab's own (a subclass of ``Profile``) works the same
        way. The driver gets the id as a ``str``."""

        def __class_getitem__(cls, profile: Any) -> Any:
            from .profiles import Profile

            if not (isinstance(profile, type) and issubclass(profile, Profile) and isinstance(getattr(profile, "name", None), str)):
                raise TypeError(f"DeviceRef[...] takes a profile class (DeviceRef[Camera], from laborchestra.profiles), not {profile!r}")
            return Annotated[str, Choices(f"devices:{profile.name}")]
