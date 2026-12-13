from __future__ import annotations

import copy
import logging
import threading
from typing import Any, Callable

from ._state import TrackedDict


def action(fn: Callable | None = None, *, channels: str | None = None) -> Callable:
    """Mark a method as callable from the dashboard, scripts and other devices: ``@action``.

    An action of one channel has ``channel`` as its first parameter; callers name the channel apart (``lab.laser.pump.set_power(0.05)``)
    and the server puts its index there. On a device with several channel lists (``inputs.channels`` and ``outputs.channels``) an action
    that no profile claims says which list it addresses: ``@action(channels="outputs")`` (``"channels"`` for the top-level list)."""

    def mark(f: Callable) -> Callable:
        f.__lab_action__ = True
        if channels is not None:
            f.__lab_channels__ = channels
        return f

    return mark(fn) if fn is not None else mark


class Device:
    """Base class of all Python devices.

    Class attributes configure it: annotated without default = required option, with a default =
    optional option. ``state`` is a dict that is published whenever it changes, ``persist`` lists
    the state keys that are saved.
    """

    state: dict = {}
    persist: list = []
    widget: str | None = None  # name of a built-in widget of the client; without one the generated card is used
    profiles: list = []  # the profiles this device conforms to, e.g. [PressureSensor] (laborchestra.profiles)
    units: dict = {}  # units of fields that no profile names: {"channels.*.temperature": "K"}
    channel_names: list | dict = []  # the labels of the channels ("RF out"; an option of every device with `channels` in its state, set in devices.json); the framework puts them and the names made from them into the state, see _channels.name_channels
    kind: str = "device"  # "service" for a Service: the same thing, shown as a background task (see below)

    # set by the worker -----------------------------------------------------------------------
    id: str
    log: logging.Logger
    lock: threading.RLock  # for hardware that must not be used by two threads at once (actions run in parallel)

    def _setup(self, device_id: str, config: dict, lab_factory: Callable[[], Any] | None = None) -> None:
        object.__setattr__(self, "_state_hook", None)
        object.__setattr__(self, "_connection_hook", None)
        object.__setattr__(self, "_offline_reason", None)
        self.id = device_id
        self.log = logging.getLogger(f"lab.{device_id}")
        self._stop = threading.Event()
        self.lock = threading.RLock()
        self._lab = None
        self._lab_factory = lab_factory
        for name, value in config.items():
            setattr(self, name, value)
        self.state = copy.deepcopy(type(self).state)
        object.__setattr__(self, "_setup_done", True)

    # names the framework sets on every device and relies on: a driver that assigns one of them breaks the device in a way that is hard to find
    # (it used to show up as a crash in the shutdown, hiding the real error)
    _RESERVED = frozenset({"_stop", "_lab", "_lab_factory", "id", "lock"})

    def __setattr__(self, name: str, value: Any) -> None:
        if name in self._RESERVED and self.__dict__.get("_setup_done"):
            raise AttributeError(
                f"'{name}' is used by LabOrchestra itself and cannot be assigned in a driver. Choose another name; names that start with an underscore "
                f"may be taken by the framework, so give your own a word of your driver (_serial_port, _stop_flags)"
            )
        if name == "state":
            value = TrackedDict(self._state_changed, value)
            object.__setattr__(self, name, value)
            self._state_changed()
        else:
            object.__setattr__(self, name, value)

    def _state_changed(self) -> None:
        hook = getattr(self, "_state_hook", None)
        if hook:
            hook()

    # for use in the device -------------------------------------------------------------------
    @property
    def running(self) -> bool:
        """False once the device is asked to stop. Use it as ``while self.running:``."""
        return not self._stop.is_set()

    def sleep(self, seconds: float) -> bool:
        """Sleep, but wake up early when the device is asked to stop. Returns True if stopping."""
        return self._stop.wait(seconds)

    @property
    def lab(self):
        """Access to all devices of the lab: ``self.lab["pressure"].state``."""
        if self._lab is None:
            if self._lab_factory is None:
                raise RuntimeError("This device is not connected to a lab")
            object.__setattr__(self, "_lab", self._lab_factory())
        return self._lab

    def offline(self, reason: str) -> None:
        """Say that the instrument cannot be reached (cable, power, network). The device stays alive: it is shown as offline with the reason,
        actions are refused with it, and the state keeps its last values. Call :meth:`online` when it is back. Raising ``ConnectionError`` or
        ``TimeoutError`` in ``run()`` does this for you and reconnects with backoff (``close()``, then ``connect()``, then ``run()`` again)."""
        object.__setattr__(self, "_offline_reason", str(reason) or "offline")
        self._connection_changed()

    def online(self) -> None:
        """The instrument answers again (after :meth:`offline`)."""
        if self.__dict__.get("_offline_reason") is not None:
            object.__setattr__(self, "_offline_reason", None)
            self._connection_changed()

    @property
    def is_offline(self) -> bool:
        """True between :meth:`offline` and :meth:`online` (the instrument cannot be reached)."""
        return self.__dict__.get("_offline_reason") is not None

    def _connection_changed(self) -> None:
        hook = self.__dict__.get("_connection_hook")
        if hook:
            hook()

    # hooks to override -----------------------------------------------------------------------
    def connect(self) -> None:
        """Open connections to hardware. Raise to report that the device cannot start; a ``ConnectionError`` or ``TimeoutError`` (the
        instrument is off) makes it offline instead, and it is retried with growing pauses."""

    def run(self) -> None:
        """Long-running loop. Plain functions run in their own thread, coroutines as a task."""

    def close(self) -> None:
        """Release hardware after run() ended."""


class Service(Device):
    """A background task: it runs all the time, watches or does things, and is no instrument.

    A service **is** a device (the same lifecycle, restart with backoff, logs, state, settings, options with secrets, and it can read and call
    other devices), and the interface treats it as what it is for the people who use it: it has its own section on the Devices page, is kept
    off the dashboards, and restarts by itself when its file changes (there is no hardware to touch)::

        class PressureUploader(Service):
            device: str = "pressure"           # options, as in any device
            api_key: str                       # (a secret is given by reference in devices.json)

            def run(self):
                while self.running:
                    ...                          # self.lab["pressure"].state, self.lab["turbo"].start(0)
                    self.sleep(60)
    """

    kind = "service"

