"""LabOrchestra: one control layer for all instruments of an experiment."""

from typing import TYPE_CHECKING

from ._choices import Choices, DeviceRef, IpAddress, SerialPort
from .device import Device, Part, Service, action
from .errors import (
    AuthError, DeviceNotReady, DeviceNotResponding, LabOrchestraError, RecordingError, RemoteError, ReservationError, RunFailed, SchemaError,
    ServerConnectionLost, UnknownDevice,
)
from .lab import AsyncLab, Lab, connect, connect_async
from .procedures import procedure

if TYPE_CHECKING:  # the lab's devices from the workspace's typings/laborchestra_lab.pyi, which an editor prefers to the plain class
    from laborchestra_lab import ProcedureLab
else:
    from .procedures import Run as ProcedureLab
from .recording import Recording, load_recording
from .stream import Frame

__version__ = "0.2.0"  # PEP 440; the server and the release say 0.2.0, the same version
from ._hub import PROTOCOL  # noqa: E402
__all__ = [
    "Device",
    "Part",
    "Service",
    "action",
    "IpAddress",
    "SerialPort",
    "DeviceRef",
    "Choices",
    "procedure",
    "ProcedureLab",
    "connect",
    "connect_async",
    "Lab",
    "AsyncLab",
    "Recording",
    "Frame",
    "load_recording",
    "LabOrchestraError",
    "RemoteError",
    "AuthError",
    "ServerConnectionLost",
    "SchemaError",
    "DeviceNotReady",
    "DeviceNotResponding",
    "ReservationError",
    "RecordingError",
    "RunFailed",
    "UnknownDevice",
]
