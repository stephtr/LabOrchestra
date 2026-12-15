import json


class LabOrchestraError(Exception):
    """Base class of the package's own errors (timeouts are ``TimeoutError``, wrong arguments ``ValueError`` or ``KeyError``)."""


class UnknownDevice(LabOrchestraError, LookupError):
    """There is no device of that id (``lab.<id>``): the message lists the devices."""


class RunFailed(LabOrchestraError):
    """A procedure run did not finish (``wait_for_run``): it failed, crashed or was aborted. ``run`` is the run (``outcome``, ``error``, ``reason``)."""

    def __init__(self, run: dict):
        self.run = run
        error = run.get("error") or {}
        why = f"{error.get('type')}: {error.get('message')}" if error else run.get("reason") or "no reason given"
        super().__init__(f"The run {run.get('id')} of {run.get('procedure')} {run.get('status')}: {why}")


class AuthError(LabOrchestraError):
    """The server rejected the token."""


class ServerConnectionLost(LabOrchestraError):
    """The connection to the LabOrchestra server was lost while a call was pending, or there was none for a while. (A lost instrument is
    ``laborchestra.transport.ConnectionLost``.) For an action, ``device`` and ``action`` name it, and ``sent`` says whether it had reached
    the server (then it may have run on the device)."""

    device: str | None = None
    action: str | None = None
    sent: bool | None = None


class SchemaError(LabOrchestraError):
    """A device does not follow the conventions (names, types)."""


class RemoteError(LabOrchestraError):
    """An error that happened on the other side of a call.

    ``type`` and ``traceback`` come from the remote exception, if the other side sent them. An action that the device itself
    refused or that failed in its driver has the driver's exception name (``ValueError``, ``TimeoutError``, ``InterruptedError``
    for a stopped move, ...; a C# device's errors have the same Python names). A ``RemoteError`` is also the built-in exception
    of that name, so ``except ValueError:`` or ``except TimeoutError:`` catches a device's error as it catches a local one
    (``ValueError``, ``TypeError``, ``KeyError``, ``IndexError``, ``LookupError``, ``PermissionError``, ``TimeoutError``,
    ``InterruptedError``, ``ConnectionError``, ``FileNotFoundError``, ``OSError``, ``RuntimeError``, ``NotImplementedError``).
    The server's own types:

    - ``ValueError``: an argument or a value is not acceptable (also a device or procedure that refuses it).
    - ``TypeError``: the arguments do not fit the action (their number or type, or a channel that is missing or not wanted).
    - ``LookupError`` / ``KeyError``: there is no such device, action, channel, run or token.
    - ``PermissionError``: the caller may not do this (a procedure using a device it did not declare, something that works
      only on the server's own computer).
    - :class:`DeviceNotReady`: the device is starting, stopped, in error or offline (the message says which).
    - :class:`DeviceNotResponding`: the device's worker did not answer the call (also a ``TimeoutError``).
    - :class:`ReservationError`: a device the procedure declares is reserved by another run.
    - :class:`RecordingError`: a recording cannot be started, stopped or saved now (one is going on, none is, the folder is fixed).
    - ``OSError``: a file of the workspace or the data folder could not be written.
    - ``DeviceFileError``: a device file could not be loaded to describe it (the message has the reason).
    - ``RuntimeError``: a fault of the server (its log has the details), and setting up an AI client or an editor session.

    An error of a device's action also says which: ``device`` and ``action`` (None for other calls), and its traceback (the device's
    side) is added to the exception's notes, so that it is printed with the script's own.
    """

    device: str | None = None
    action: str | None = None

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
                kind = data.get("type")
                return _class_of(kind)(str(data.get("message", text)), kind, data.get("traceback"))
            except (ValueError, AttributeError):
                pass
        return cls(text)

    def __str__(self) -> str:
        return f"{self.type}: {self.message}" if self.type else self.message

    def __reduce__(self):
        return (_rebuild, (self.message, self.type, self.traceback))


class DeviceNotReady(RemoteError):
    """The device is starting, stopped, in error or offline: the message says which and why."""


class DeviceNotResponding(RemoteError, TimeoutError):
    """The device's worker did not answer the call in time."""


class ReservationError(RemoteError):
    """A device the procedure declares is reserved by another run (the message names it)."""


class RecordingError(RemoteError):
    """A recording cannot be started, stopped or saved now (one is going on, none is, the folder is fixed)."""


_OWN = {c.__name__: c for c in (DeviceNotReady, DeviceNotResponding, ReservationError, RecordingError)}
# the built-in exceptions a remote error may also be: what devices and the server raise most
_BUILTIN = {c.__name__: c for c in (ValueError, TypeError, KeyError, IndexError, LookupError, PermissionError, TimeoutError,
                                    InterruptedError, ConnectionError, FileNotFoundError, OSError, RuntimeError, NotImplementedError)}
_classes: dict[str, type] = {}


def _class_of(kind: str | None) -> type[RemoteError]:
    """``RemoteError`` for a type without a class of its own; ``DeviceNotReady`` and the like; or a subclass that is also the built-in exception
    (``RemoteValueError``: a ``RemoteError`` and a ``ValueError``)."""
    if kind in _OWN:
        return _OWN[kind]
    if kind not in _BUILTIN:
        return RemoteError
    if kind not in _classes:
        _classes[kind] = type(f"Remote{kind}", (RemoteError, _BUILTIN[kind]), {"__module__": __name__, "__doc__": f"A {kind} from the other side of a call."})
    return _classes[kind]


def _rebuild(message: str, kind: str | None, traceback: str | None) -> RemoteError:
    return _class_of(kind)(message, kind, traceback)
