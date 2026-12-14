from __future__ import annotations

import copy
import logging
import threading
from typing import Any, Callable

from ._state import TrackedDict


def action(fn: Callable | None = None) -> Callable:
    """Mark a method as callable from the dashboard, scripts and other devices: ``@action``.

    An action of one channel has ``channel`` as its first parameter; callers name the channel apart (``lab.laser.pump.set_power(0.05)``,
    ``lab.laser[0].set_power(0.05)``) and the server puts its index there. It is a channel of the list of the class the method is in:
    the device's ``channels``, or a part's (``generator.channels``, see :class:`Part`). Where there is only one channel a caller may leave
    it out, with exactly the required arguments (``lab.laser.set_power(0.05)``): the channel is never an argument."""

    def mark(f: Callable) -> Callable:
        f.__lab_action__ = True
        return f

    return mark(fn) if fn is not None else mark


class Part:
    """A part of a device that is a second thing at once: an oscilloscope's signal generator, the inputs and the outputs of a DAQ device, the
    AOM driver of a laser. A device may follow several profiles (``profiles = [A, B]``) when their channels, if they have any, are the same
    channels; a profile of other channels is a part, mounted on the device under the name of the class attribute it is assigned to::

        class Aom(Part):
            profiles = [FrequencyGenerator]
            state = {"channels": [{"frequency": 80e6, "power": 0.0, "is_on": False}]}

            @action
            def set_on(self, channel: int, is_on: bool):  # lab.seed.aom.set_on(True): a channel of the AOM
                with self.lock:  # the device's lock
                    self.device.send(f"AOM:ON {int(is_on)}")  # what the device opened in connect
                    self.state["channels"][channel]["is_on"] = is_on

            ...  # set_frequency and set_power, as the profile asks


        class SeedLaser(Device):
            profiles = [Laser]
            aom = Aom()
            ...

    Everything of a part is under its name: its state at ``state["aom"]`` (``self.state`` in the part, ``self.aom.state`` in the device),
    its actions as ``aom.set_on`` (the dashboard, MCP and the event log show that name), its units with the prefix. ``channel`` in a part's
    action counts in the part's own ``channels``; ``persist`` lists keys of the part's state to keep over restarts. A part has no
    connect, run or close and no options: the device has those (``self.device.<option>``) and may write the part's state; the part
    reaches the device through ``self.device``. In a script a part works like a device: ``lab.seed.aom.set_on(True)`` (one channel: no
    need to say which), ``lab.seed.aom[0]``, the channel by its name, ``lab.seed.aom.state``. Two outputs of the same kind are one part
    with two channels, not two parts with the same profile."""

    profiles: list = []  # the profiles of this part (one, usually)
    units: dict = {}  # units of the part's own fields, relative to it ({"channels.*.temperature": "K"})
    persist: list = []  # keys of the part's state that are saved and restored after a restart, as Device.persist
    _initial_state: dict = {}  # a subclass's `state = {...}`: the part's initial state, at state[<mount>] of the device

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        initial = cls.__dict__.get("state")
        if isinstance(initial, dict):  # the class attribute is the initial state; on an instance, `state` is the live part of the device's
            cls._initial_state = initial
            cls.state = Part.__dict__["state"]

    # set by the device ----------------------------------------------------------------------
    device: "Device"
    name: str  # the mount: the attribute of the device

    @property
    def state(self) -> dict:
        return self.device.state[self.name]

    @state.setter
    def state(self, value: dict) -> None:
        self.device.state[self.name] = value

    @property
    def lock(self):
        """The device's lock (one for the hardware the device and its parts share)."""
        return self.device.lock

    @property
    def log(self) -> logging.Logger:
        return self.device.log

    def __repr__(self) -> str:
        return f"<part {getattr(self, 'name', '?')} of {getattr(getattr(self, 'device', None), 'id', '?')}>"


def parts(cls: type) -> dict[str, "Part"]:
    """The parts a device class declares, by mount (``aom = Aom()``)."""
    import inspect

    return {name: value for name in dir(cls) if not name.startswith("_") and isinstance(value := inspect.getattr_static(cls, name), Part)}


class Device:
    """Base class of all Python devices.

    Class attributes configure it: annotated without default = required option, with a default =
    optional option. ``state`` is a dict that is published whenever it changes, ``persist`` lists
    the state keys that are saved (``"channels.*.target_position"``: a field of every channel), restored before ``connect()``.
    A value the state cannot send (a datetime, bytes, a key that is not snake_case) fails where it is assigned.
    """

    state: dict = {}
    persist: list = []
    widget: str | None = None  # name of a built-in widget of the client; without one the generated card is used
    profiles: list = []  # the profiles this device conforms to, e.g. [PressureSensor] (laborchestra.profiles)
    units: dict = {}  # units of fields that no profile names: {"channels.*.temperature": "K"}
    channel_names: list | dict = []  # the labels of the channels ("RF out"; an option of every device with `channels` in its state, set in devices.json); the framework puts them and the names made from them into the state, see _channels.name_channels
    inverted_channels: list | dict = []  # positioners: true for a channel whose plus moves the wrong way on the screen (an option set in the device dialog, shown as is_inverted in the state; see _channels.mark_inverted)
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
        for mount, declared in parts(type(self)).items():  # each device has its own parts, their state under their mount
            part = copy.copy(declared)
            part.device, part.name = self, mount
            object.__setattr__(self, mount, part)
            if mount not in self.state:
                self.state[mount] = copy.deepcopy(type(declared)._initial_state)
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
        """Open connections to hardware. Raise to report that the device cannot start; a ``ConnectionError``, ``TimeoutError`` or ``OSError``
        (the instrument is off, the port missing or taken: pyserial's errors are OSErrors) makes it offline instead, and it is retried with
        growing pauses. The same errors in ``run()`` or an action make a running device offline."""

    def run(self) -> None:
        """Long-running loop. Plain functions run in their own thread, coroutines as a task. After a stop it has 1.5 s to end: ``self.running``
        turns False and ``self.sleep`` returns at once (an ``async def run`` is cancelled)."""

    def close(self) -> None:
        """Release hardware. Called only after run() has ended, so it never takes the instrument from a run() that still uses it; a run() that
        does not end within 1.5 s of a stop gets no close() (a warning says so) and the process ends, which releases its ports and handles. The
        process ends 3 s after the stop at the latest, so close() has the rest of that time."""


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
                    ...                          # self.lab["pressure"].state, self.lab["turbo"][0].start()
                    self.sleep(60)
    """

    kind = "service"

