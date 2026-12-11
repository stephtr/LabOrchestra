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

    ``type`` and ``traceback`` come from the remote exception, if the other side sent them.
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
