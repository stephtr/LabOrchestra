"""LabOrchestra: one control layer for all instruments of an experiment."""

from .device import Device, Part, Service, action
from .errors import (
    AuthError, DeviceNotReady, DeviceNotResponding, LabOrchestraError, RecordingError, RemoteError, ReservationError, RunFailed, SchemaError,
    ServerConnectionLost, UnknownDevice,
)
from .lab import AsyncLab, Lab, connect, connect_async
from .procedures import procedure
from .recording import Recording, load_recording
from .stream import Frame

__version__ = "0.2.0"  # PEP 440; the server and the release say 0.2.0, the same version
from ._hub import PROTOCOL  # noqa: E402
__all__ = [
    "Device",
    "Part",
    "Service",
    "action",
    "procedure",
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
