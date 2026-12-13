import json


class LabOrchestraError(Exception):
    """Base class of the package's own errors (timeouts are ``TimeoutError``, wrong arguments ``ValueError`` or ``KeyError``)."""


class AuthError(LabOrchestraError):
    """The server rejected the token."""


class ServerConnectionLost(LabOrchestraError):
    """The connection to the LabOrchestra server was lost while a call was pending. (A lost instrument is
    ``laborchestra.transport.ConnectionLost``.)"""


class SchemaError(LabOrchestraError):
    """A device does not follow the conventions (names, types)."""


class RemoteError(LabOrchestraError):
    """An error that happened on the other side of a call.

    ``type`` and ``traceback`` come from the remote exception, if the other side sent them. An action that the device itself
    refused or that failed in its driver has the driver's exception name (``ValueError``, ``TimeoutError``, ``InterruptedError``
    for a stopped move, ...). The server's own types:

    - ``ValueError``: an argument or a value is not acceptable (also a device or procedure that refuses it).
    - ``TypeError``: the arguments do not fit the action (their number, or a channel that is missing or not wanted).
    - ``LookupError`` / ``KeyError``: there is no such device, action, channel, run or token.
    - ``PermissionError``: the caller may not do this (a procedure using a device it did not declare, something that works
      only on the server's own computer).
    - ``DeviceNotReady``: the device is starting, stopped, in error or offline (the message says which).
    - ``DeviceNotResponding``: the device's worker did not answer the call.
    - ``ReservationError``: a device the procedure declares is reserved by another run.
    - ``RecordingError``: a recording cannot be started, stopped or saved now (one is going on, none is, the folder is fixed).
    - ``OSError``: a file of the workspace or the data folder could not be written.
    - ``InstallError``, ``RuntimeError``, ``PatchError``: setting up an AI client, an editor session, and a worker's state.
    """

    def __init__(self, message: str, type: str | None = None, traceback: str | None = None):
        super().__init__(message)
        self.message = message
        self.type = type
        self.traceback = traceback

    @classmethod
    def parse(cls, text: str) -> "RemoteError":
        start = text.find("{")
        if start >= 0:
            try:
                data = json.loads(text[start:])
                return cls(str(data.get("message", text)), data.get("type"), data.get("traceback"))
            except (ValueError, AttributeError):
                pass
        return cls(text)

    def __str__(self) -> str:
        return f"{self.type}: {self.message}" if self.type else self.message
