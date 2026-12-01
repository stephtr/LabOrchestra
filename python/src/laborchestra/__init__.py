"""LabOrchestra: one control layer for all instruments of an experiment."""

from .device import Device, Service, action
from .errors import AuthError, ConnectionLost, LabOrchestraError, RemoteError, SchemaError
from .lab import AsyncLab, Lab, connect, connect_async
from .procedures import procedure
from .recording import Recording, load_recording
from .stream import Frame

__version__ = "0.1.0a1"  # PEP 440; the server and the release say 0.1.0-alpha.1, the same version
from ._hub import PROTOCOL  # noqa: E402
__all__ = [
    "Device",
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
    "ConnectionLost",
    "SchemaError",
]
