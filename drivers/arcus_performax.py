# /// script
# requires-python = ">=3.11"
# dependencies = ["pyserial"]  # for RS-485 only; USB goes through Arcus' PerformaxCom.dll
# ///
# title: Arcus Performax stepper motor controller
# maker: Arcus
# category: motion
"""PMX-4EX, PMX-2EX and DMX-J-SA; RS-485, or USB through PerformaxCom.dll.

Stepper motors on an Arcus Performax controller: the PMX-4EX-SA / Performax-4EX (four axes X, Y, Z, U), the PMX-2EX (X, Y) and the
DMX-J-SA (one integrated motor), set with the option `model` ("4EX", "2EX", "DMX-J-SA").

The controller counts pulses (steps). Without anything else an axis is a channel in the Positioner profile's step mode: positions in
"steps", the controller's 32-bit pulse counter, which `home` and `set_zero` set to 0. With `scale` in an axis' entry (pulses per
micrometre for a linear axis, per degree for a rotation) positions are micrometres or degrees instead; the counter is still what is
read, there is no encoder in this driver. `set_velocity` sets the axis' high speed (pulses per second, or the unit per second with a
scale); the low speed and the acceleration stay as the controller has them.

* `set_position` moves to a position and `move_by` by a distance from the target; both return when the axis has stopped. `stop` ends a
  move (with deceleration; `abrupt_stop` aborts instead); the interrupted call fails with InterruptedError and the state says where the
  axis is. Axes move at the same time.
* An axis that ran into a limit switch stops there: the move fails and says so, and `limit` in the state says which switch is pressed.
  The 4EX and 2EX are told to ignore limit *errors* (`IERR=1`, `ignore_limit_errors`), so a limit stops only its own axis; a latched
  limit error is cleared before the next move (as the DMX-J-SA needs).
* `set_enabled` switches the motor's driver output (`EO`). A switched-off axis would still count pulses without moving, so moves are
  refused while it is off. `enable_on_start` switches all outputs on at the start (as pylablib does).
* `home` runs the controller's homing routine (`home_mode` per axis: "home" input, "limit", "home_slow", "home_index", "index"; the
  direction `home_direction`), after which `is_referenced` is true.

**Connection.** RS-485 (an adapter that shows up as a serial port): `port`, `baudrate` (9600 unless changed on the controller with DB and
STORE), 8 data bits, no parity, one stop bit; every command is `@<address><command>` with CR, `address` being the two digits of the
controller's device number (DN, 4EX00 to 4EX99: default 0). USB: `usb = True` and `usb_index` (0, 1, ... in the order the library lists
the controllers); this needs Arcus' `PerformaxCom.dll` with `SiUSBXp.dll` beside it (Arcus "Drivers and Tools" / Performax USB setup,
Windows only), found on the search path or at `library`. Over USB the commands are the same without the address. The manual says to
power-cycle a controller after switching between USB and RS-485, or it may not answer on RS-485. Ethernet (the 4ET) is not supported.

`simulate = True` replaces the port with a fake controller that answers the same ASCII commands (bytes in, bytes out), with motors that
move at their speed, a home switch at 0 and limit switches.

Written from Arcus' PMX-4EX-SA manual (rev 3.11) and DMX-J-SA manual (rev 1.13); the PMX-2EX commands (MST<axis>, HSPD<axis>, homing
commands per routine) come from pylablib's Arcus.performax (Alexey Shkarin), with ideas from it for the USB library; no code taken.
Untested on hardware."""

import collections
import ctypes
import ctypes.util
import os
import sys
import threading
import time

from laborchestra import Device, action
from laborchestra.profiles import Positioner
from laborchestra.transport import ConnectionLost, Serial, Transport, TransportTimeout

MOVING = 0x7  # accelerating, decelerating or at constant speed (the same three bits on every model, in a different order)


class Model:
    """What differs between the controllers. The 4EX bits are the PMX-4EX-SA manual's table 6.2, the DMX-J-SA bits its table 7.0
    (pylablib has the DMX-J-SA's two limit *error* bits the other way round; the manual is followed here). The 2EX follows pylablib,
    which gives it the 4EX bits; no 2EX manual was at hand."""

    def __init__(self, name, axes, *, status_per_axis=False, speed="HS", speed_range=(1, 6_000_000), bits=None, homes=None, has_ierr=True):
        self.name, self.axes, self.status_per_axis, self.speed = name, axes, status_per_axis, speed
        self.speed_range, self.has_ierr = speed_range, has_ierr
        self.bits = bits or {"alarm": 0x8, "plus": 0x10, "minus": 0x20, "home": 0x40, "plus_error": 0x80, "minus_error": 0x100, "alarm_error": 0x200}
        self.homes = homes
        self.single = len(axes) == 1

    def suffix(self, axis):
        """The axis' letter after a command, or nothing on a one-axis controller (PX is the DMX-J-SA's position, STOP stops its motor)."""
        return "" if self.single else axis


MODELS = {
    # the 4EX homes with H<axis><direction><routine>, the routines numbered 0 to 4 (manual 6.13)
    "4EX": Model("4EX", "XYZU", homes={"home": "H{axis}{direction}0", "limit": "H{axis}{direction}1", "home_index": "H{axis}{direction}2",
                                       "index": "H{axis}{direction}3", "home_slow": "H{axis}{direction}4"}),
    "2EX": Model("2EX", "XY", status_per_axis=True, speed="HSPD",
                 homes={"home": "H{axis}{direction}", "limit": "L{axis}{direction}", "home_index": "HZ{axis}{direction}",
                        "index": "Z{axis}{direction}", "home_slow": "HL{axis}{direction}"}),
    "DMX-J-SA": Model("DMX-J-SA", "X", speed="HSPD", speed_range=(100, 200_000), has_ierr=False,
                      bits={"home": 0x8, "minus": 0x10, "plus": 0x20, "minus_error": 0x40, "plus_error": 0x80},
                      homes={"home": "H{direction}", "limit": "L{direction}", "home_slow": "HL{direction}"}),
}


# --- USB: Arcus' PerformaxCom.dll ----------------------------------------------------------------------------------------------
def load_performax(library: str = ""):
    """PerformaxCom.dll with the argument types of the manual's API (5.1.2). Windows only: Arcus ships no library for other systems."""
    path = library or ctypes.util.find_library("PerformaxCom")
    if not path:
        raise ConnectionLost("Arcus' PerformaxCom.dll was not found: install Arcus' Drivers and Tools (USB, Windows only), set the option 'library' "
                             "to the DLL, or connect over RS-485 with 'port'")
    if sys.platform == "win32" and os.path.isdir(os.path.dirname(path)):  # a folder that is not there: CDLL says what is wrong
        os.add_dll_directory(os.path.dirname(path))  # SiUSBXp.dll, which it needs, lies beside it
    try:
        lib = ctypes.CDLL(path)  # cdecl, as pylablib loads it
    except OSError as e:
        raise ConnectionLost(f"PerformaxCom.dll at {path} could not be loaded ({e}): is SiUSBXp.dll beside it?") from e
    dword, handle, text = ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_char)
    for name, args in {
        "fnPerformaxComGetNumDevices": [ctypes.POINTER(dword)], "fnPerformaxComGetProductString": [dword, text, dword],
        "fnPerformaxComOpen": [dword, ctypes.POINTER(handle)], "fnPerformaxComClose": [handle], "fnPerformaxComSetTimeouts": [dword, dword],
        "fnPerformaxComSendRecv": [handle, text, dword, dword, text], "fnPerformaxComFlush": [handle],
    }.items():
        function = getattr(lib, name)
        function.argtypes, function.restype = args, ctypes.c_int  # BOOL: nonzero is success
    return lib


class _PerformaxUsb(Transport):
    """A controller on USB through PerformaxCom.dll: `fnPerformaxComSendRecv` sends a command and returns its reply in one call (64-byte
    buffers, as the manual asks, both NUL-terminated). The reply is kept with a CR after it, so the transport reads it like a line from
    the serial port. A call that fails means the link is gone (ConnectionLost)."""

    BUFFER = 64

    def __init__(self, index: int = 0, library: str = "", lib=None, **kw):
        super().__init__(termination="", read_termination="\r", **kw)
        self.index, self.library, self._lib, self._handle, self._pending = index, library, lib, None, b""

    def _open(self) -> None:
        lib = self._lib = self._lib or load_performax(self.library)
        count = ctypes.c_uint32(0)
        if not lib.fnPerformaxComGetNumDevices(ctypes.pointer(count)) or self.index >= count.value:
            raise ConnectionLost(f"No Arcus Performax controller with usb_index {self.index} on USB ({count.value} found): is it plugged in and "
                                 "switched on? (After using RS-485 it needs a power cycle.)")
        ms = max(int(self.timeout * 1000), 1)
        lib.fnPerformaxComSetTimeouts(ms, ms)  # the manual: "This must be set for the communication to work"
        handle = ctypes.c_void_p()
        if not lib.fnPerformaxComOpen(self.index, ctypes.pointer(handle)) or not handle.value:
            raise ConnectionLost(f"The Arcus controller with usb_index {self.index} could not be opened (is another program using it?)")
        self._handle, self._pending = handle, b""
        lib.fnPerformaxComFlush(handle)  # the manual recommends it right after opening: an old reply would answer the next command

    def _close(self) -> None:
        handle, self._handle = self._handle, None
        if handle is not None and self._lib is not None:
            self._lib.fnPerformaxComClose(handle)

    def _send(self, data: bytes) -> None:
        if len(data) >= self.BUFFER:
            raise ValueError(f"A command for the controller has at most {self.BUFFER - 1} characters: {data!r}")
        out, reply = ctypes.create_string_buffer(data, self.BUFFER), ctypes.create_string_buffer(self.BUFFER)
        if not self._lib.fnPerformaxComSendRecv(self._handle, out, self.BUFFER, self.BUFFER, reply):
            raise OSError(f"fnPerformaxComSendRecv failed for {data.decode(errors='replace')!r}")
        self._pending += reply.value + b"\r"

    def _recv_some(self, timeout: float) -> bytes:
        data, self._pending = self._pending, b""
        if not data:
            time.sleep(min(timeout, 0.01))
        return data


# --- simulation -----------------------------------------------------------------------------------------------------------------
class _FakeController(Transport):
    """A Performax on a serial bus that is not there: it answers the ASCII commands of its model with `@<address>` in front and CR after,
    as the manual's table 8.0 says. Motors move at their high speed (no ramps); a home switch at 0, limit switches at +/- `travel` pulses.
    `unplugged` makes it silent and the port fail, as a pulled cable does."""

    def __init__(self, model: Model, address: int = 0, travel: int = 1_000_000, **kw):
        super().__init__(**kw)
        self.model, self.address, self.travel = model, address, travel
        n = len(model.axes)
        self.counter_offset = [0.0] * n  # counter = physical position - offset
        self._move = [(0.0, 0.0, 0.0, 1.0)] * n  # (start, from, to, pulses per second), physical positions
        self.speed, self.axis_speed = 1000, [0] * n  # global high speed; 0 per axis: the global one
        self.enabled = [False] * n
        self.errors = [0] * n  # latched limit error bits
        self.homing = [None] * n  # the kind of homing in progress
        self.ierr, self.absolute = 0, True
        self.unplugged = False
        self._out = b""
        self.received = collections.deque(maxlen=200)  # the latest commands, for tests

    def _open(self):
        if self.unplugged:
            raise ConnectionLost("Cannot open the simulated port: unplugged")

    def _close(self):
        pass

    def _where(self, i):
        t0, a, b, speed = self._move[i]
        travelled = (time.monotonic() - t0) * speed
        here = b if travelled >= abs(b - a) else a + travelled * (1 if b > a else -1)
        if not -self.travel < here < self.travel:  # ran into a limit switch: stops at once
            here = max(-self.travel, min(self.travel, here))
            if self._move[i][2] != here:
                plus = here > 0
                if not self.ierr:
                    self.errors[i] |= self.model.bits["plus_error" if plus else "minus_error"]
                self._move[i] = (time.monotonic(), here, here, 1.0)
        if self.homing[i] and here == b:
            if b == 0:  # found the home switch: the counter is 0 here
                self.counter_offset[i] = 0.0
            self.homing[i] = None
        return here

    def _moving(self, i):
        return self._where(i) != self._move[i][2]

    def _status(self, i):
        here, bits = self._where(i), self.model.bits
        value = (0x4 if self._moving(i) else 0) | self.errors[i]
        value |= bits["plus"] if here >= self.travel else 0
        value |= bits["minus"] if here <= -self.travel else 0
        value |= bits["home"] if abs(here) < 0.5 else 0
        return value

    def _speed(self, i):
        return self.axis_speed[i] or self.speed

    def _go(self, i, physical):
        self._move[i] = (time.monotonic(), self._where(i), float(physical), float(self._speed(i)))

    def _send(self, data: bytes) -> None:
        if self.unplugged:
            raise OSError("the device reports readiness to read but returned no data (simulated: unplugged)")
        text = data.decode().rstrip("\r")
        prefix = f"@{self.address:02d}"
        if not text.startswith(prefix):
            return  # another controller's address: nobody answers
        command = text[len(prefix):]
        self.received.append(command)
        self._out += (self.handle(command) + "\r").encode()

    def _recv_some(self, timeout: float) -> bytes:
        if self.unplugged:
            raise OSError("simulated: unplugged")
        data, self._out = self._out, b""
        if not data:
            time.sleep(min(timeout, 0.01))
        return data

    def handle(self, c: str) -> str:
        m, axes = self.model, self.model.axes

        def axis(letter):
            return axes.index(letter) if letter in axes else None

        def index_of(rest):  # the axis a command names: its letter, or nothing on a one-axis controller
            if m.single:
                return 0 if rest in ("", "X") else None
            return axis(rest)

        if c in ("ABS", "INC"):
            self.absolute = c == "ABS"
            return "OK"
        if c == "DN":
            return {"4EX": "4EX", "2EX": "2EX", "DMX-J-SA": "JSA"}[m.name] + f"{self.address:02d}"
        if c == "VER":
            return "V100"
        if c.startswith("IERR="):
            self.ierr = int(c[5:])
            return "OK"
        for stop in ("ABORT", "STOP"):
            if c.startswith(stop):
                rest = c[len(stop):]
                targets = range(len(axes)) if rest == "" else [index_of(rest)]
                if None in targets:
                    return f"?{c}"
                for i in targets:
                    here = self._where(i)
                    if stop == "STOP" and self._moving(i):  # with deceleration: a little further
                        speed = self._move[i][3]
                        direction = 1 if self._move[i][2] > here else -1
                        here = here + direction * min(abs(self._move[i][2] - here), speed * 0.02)
                        self._move[i] = (time.monotonic(), self._where(i), here, speed)
                    else:
                        self._move[i] = (time.monotonic(), here, here, 1.0)
                    self.homing[i] = None
                return "OK"
        if c.startswith("CLR"):
            i = index_of(c[3:])
            if i is None:
                return f"?{c}"
            self.errors[i] = 0
            return "OK"
        if c == "MST" and not m.status_per_axis:
            values = [str(self._status(i)) for i in range(len(axes))]
            if m.single:
                return values[0]
            return ":".join(values + ["0", "0", "0", "36", "0" if self.absolute else "1"])
        if c.startswith("MST") and m.status_per_axis:
            i = axis(c[3:])
            return f"?{c}" if i is None else str(self._status(i))
        if c.startswith("EO"):
            body, _, value = c[2:].partition("=")
            i = 0 if m.single and body == "" else (int(body) - 1 if body.isdigit() and 1 <= int(body) <= len(axes) else None)
            if i is None:
                return f"?{c}"
            if value:
                self.enabled[i] = value == "1"
                return "OK"
            return "1" if self.enabled[i] else "0"
        if c.startswith(m.speed):
            body, _, value = c[len(m.speed):].partition("=")
            per_axis = body != "" and not m.single
            if body != "" and index_of(body) is None:
                return f"?{c}"
            i = index_of(body) if per_axis else None
            if not value:
                return str(self.axis_speed[i] if per_axis else self.speed)
            v = int(value)
            if not (m.speed_range[0] <= v <= m.speed_range[1] or (per_axis and v == 0)):
                return f"?{c}"
            if per_axis:
                self.axis_speed[i] = v
            else:
                self.speed = v
            return "OK"
        if c.startswith("P") and len(c) >= 2 and axis(c[1]) is not None:
            i = axis(c[1])
            if c[2:].startswith("="):
                if self._moving(i):
                    return "?PULSING" if m.name != "DMX-J-SA" else "?Moving"
                self.counter_offset[i] = self._where(i) - int(c[3:])
                return "OK"
            if c[2:]:
                return f"?{c}"
            return str(round(self._where(i) - self.counter_offset[i]))
        homing = [(kind, axis(letter), direction) for kind, pattern in m.homes.items() for letter in axes for direction in "+-"
                  if pattern.format(axis=letter, direction=direction) == c]
        if homing:
            kind, i, direction = homing[0]
            if self._moving(i):
                return "?PULSING"
            if self.errors[i]:
                return "?ERRORED"
            if kind == "limit":  # runs to the limit switch, which becomes 0
                end = self.travel if direction == "+" else -self.travel
                self._go(i, end)
                self.counter_offset[i] = end
            else:  # the home switch is at 0: the counter is 0 there
                self.homing[i] = kind
                self._go(i, 0.0)
            return "OK"
        if c[:1] in axes and len(c) > 1:
            i = axis(c[0])
            try:
                target = int(c[1:])
            except ValueError:
                return f"?{c}"
            if self._moving(i):
                return "?PULSING" if m.name != "DMX-J-SA" else "?Moving"
            if self.errors[i]:
                return "?LIMIT" if m.name != "DMX-J-SA" else "?LimErrored"
            counter = target if self.absolute else round(self._where(i) - self.counter_offset[i]) + target
            if self.enabled[i]:
                self._go(i, counter + self.counter_offset[i])
            else:  # a disabled output: the counter moves, the motor does not
                self.counter_offset[i] -= counter - round(self._where(i) - self.counter_offset[i])
            return "OK"
        return f"?{c}"


# --- the device ---------------------------------------------------------------------------------------------------------------
class ArcusPerformax(Device):
    """Axes of an Arcus Performax controller. Positions are steps (pulses), or micrometres/degrees with a `scale`."""

    profiles = [Positioner]

    model: str = "4EX"  # "4EX" (PMX-4EX-SA, Performax-4EX: axes X, Y, Z, U), "2EX" (X, Y) or "DMX-J-SA" (one motor)
    port: str = ""  # RS-485: the serial port of the adapter, e.g. "COM5"
    option_choices = {"port": "serial_ports"}
    baudrate: int = 9600
    address: int = 0  # RS-485: the two digits of the controller's device number (DN, e.g. 4EX03 -> 3)
    usb: bool = False  # connect over USB through Arcus' PerformaxCom.dll (Windows) instead of RS-485
    usb_index: int = 0  # USB: which controller (0, 1, ...)
    library: str = ""  # USB: path of PerformaxCom.dll; empty: found on the search path
    # one entry per axis, from X on: "type" ("linear" or "rotation"), "scale" (pulses per micrometre or per degree; 0: positions in steps),
    # "home_mode" (home, limit, home_slow, home_index, index), "home_direction" ("+" or "-"). Empty: every axis of the model, linear, in steps.
    axes: list = []
    enable_on_start = True  # switch the motor outputs on at the start
    ignore_limit_errors = True  # 4EX/2EX: a limit stops only its own axis and latches no error (IERR=1)
    abrupt_stop = False  # stop without deceleration (ABORT instead of STOP)
    simulate = False  # no hardware: a fake controller that answers the same commands
    poll_s = 0.5  # how often positions and status are read
    timeout_s = 1.0
    move_timeout_s = 300.0  # a move that takes longer is stopped and fails

    state = {"simulated": False, "model": None, "device_number": None, "firmware": None, "channels": []}

    # --- connection -----------------------------------------------------------------------------------------------------------
    def connect(self):
        m = MODELS.get(str(self.model).upper())
        if m is None:
            raise ValueError(f"'model' is one of {', '.join(MODELS)}, not {self.model!r}")
        self._model = m
        self._axes = self._parse_axes(m)
        line = dict(timeout=self.timeout_s, termination="\r", read_termination="\r")
        if self.simulate:
            if getattr(self, "_fake", None) is None or self._fake.model is not m:
                self._fake = _FakeController(m, self.address, **line)
            link, self._prefix = self._fake, f"@{self.address:02d}"
        elif self.port:
            link, self._prefix = Serial(self.port, self.baudrate, **line), f"@{self.address:02d}"
        elif self.usb:
            link, self._prefix = _PerformaxUsb(self.usb_index, self.library, timeout=self.timeout_s, min_interval=0.01), ""
        else:
            raise ValueError("Set the option 'port' (RS-485, e.g. COM5), 'usb' (USB through Arcus' PerformaxCom.dll, Windows), or 'simulate'")
        self._link = link.open()
        self.state["simulated"] = self.simulate
        self.state["model"] = m.name
        self.state["device_number"] = self._ask("DN")
        try:
            self.state["firmware"] = self._ask("VER")
        except ValueError:  # not every model knows VER
            self.state["firmware"] = None
        self._ask("ABS")  # moves go to positions; the driver works out relative ones itself
        if m.has_ierr:
            self._ask(f"IERR={1 if self.ignore_limit_errors else 0}")
        channels = []
        for i, a in enumerate(self._axes):
            if self.enable_on_start:
                self._ask(self._eo(i) + "=1")
            channel = {"axis": a["letter"], "type": a["type"], "unit": a["unit"], "target_position": None, "actual_position": None,
                       "is_moving": False, "is_enabled": self._ask(self._eo(i)) == "1", "is_referenced": False, "limit": None, "status": "ok"}
            if not a["scale"]:
                channel.update(mode="step", modes=["step"])
            channels.append(channel)
        self.state["channels"] = channels
        self._locks = [threading.Lock() for _ in channels]  # one move per axis at a time; axes move at the same time
        self._stops = [threading.Event() for _ in channels]
        self._failing = [False] * len(channels)
        statuses = self._statuses()
        for i, channel in enumerate(self.state["channels"]):  # the state's own copies (the framework tracks changes in them)
            self._read(i, statuses[i])
            channel["target_position"] = channel["actual_position"]
            channel["velocity"] = self._velocity(i)

    def _parse_axes(self, m):
        entries = list(self.axes) or [{} for _ in m.axes]
        if len(entries) > len(m.axes):
            raise ValueError(f"The {m.name} has {len(m.axes)} axes ({', '.join(m.axes)}), but 'axes' lists {len(entries)}")
        axes = []
        for letter, entry in zip(m.axes, entries):
            if not isinstance(entry, dict):
                raise ValueError(f"Each entry of 'axes' is an object such as {{\"type\": \"linear\", \"scale\": 0}}, not {entry!r}")
            kind, scale = entry.get("type", "linear"), float(entry.get("scale", 0) or 0)
            home, direction = entry.get("home_mode", "home"), entry.get("home_direction", "-")
            if kind not in ("linear", "rotation"):
                raise ValueError(f"Axis {letter}: 'type' is \"linear\" or \"rotation\", not {kind!r}")
            if scale < 0:
                raise ValueError(f"Axis {letter}: 'scale' (pulses per unit) must be positive, or 0 for steps")
            if home not in m.homes:
                raise ValueError(f"Axis {letter}: the {m.name} homes with {', '.join(m.homes)}, not {home!r}")
            if direction not in ("+", "-"):
                raise ValueError(f"Axis {letter}: 'home_direction' is \"+\" or \"-\", not {direction!r}")
            unit = ("deg" if kind == "rotation" else "um") if scale else "steps"
            axes.append({"letter": letter, "type": kind, "scale": scale, "unit": unit, "home": home, "direction": direction})
        return axes

    def close(self):
        link = getattr(self, "_link", None)
        if link is not None:
            link.close()

    # --- talking to the controller ---------------------------------------------------------------------------------------------
    def _ask(self, command: str) -> str:
        """One command and its reply. A reply that starts with "?" is the controller refusing it (manual table 8.1): a ValueError with its words."""
        reply = self._link.query(self._prefix + command).strip()
        if reply.startswith("?"):
            raise ValueError(f"The controller refused {command!r}: {reply}")
        return reply

    def _do(self, command: str) -> None:
        reply = self._ask(command)
        if reply != "OK":
            raise RuntimeError(f"The controller answered {command!r} with {reply!r} instead of OK")

    def _eo(self, i):
        return "EO" if self._model.single else f"EO{i + 1}"

    def _statuses(self, only=None):
        """The status bits of every axis (MST answers for all axes at once, the 2EX per axis)."""
        m = self._model
        if m.status_per_axis:
            return {i: int(self._ask(f"MST{self._axes[i]['letter']}")) for i in (range(len(self._axes)) if only is None else [only])}
        parts = self._ask("MST").split(":")
        return {i: int(parts[i]) for i in range(len(self._axes))}

    def _to_unit(self, i, pulses):
        scale = self._axes[i]["scale"]
        return float(pulses) if not scale else round(pulses / scale, 6)

    def _to_pulses(self, i, value):
        scale = self._axes[i]["scale"]
        if not scale:
            if value != int(value):
                raise ValueError(f"Channel {i} moves in whole steps, not {value}")
            return int(value)
        return round(value * scale)

    def _read(self, i, status):
        """Position, motion and switches of one axis into its channel; returns whether it moves."""
        channel, bits = self.state["channels"][i], self._model.bits
        channel["actual_position"] = self._to_unit(i, int(self._ask(f"P{self._axes[i]['letter']}")))  # PX on the DMX-J-SA too
        channel["is_moving"] = bool(status & MOVING)
        channel["limit"] = "+" if status & bits["plus"] else "-" if status & bits["minus"] else None
        if status & bits.get("alarm_error", 0) or status & bits.get("alarm", 0):
            channel["status"] = "error: the drive's alarm input is on"
        elif channel["status"].startswith("error: the drive's alarm"):
            channel["status"] = "ok"
        return channel["is_moving"]

    def _velocity(self, i):
        m, letter = self._model, self._axes[i]["letter"]
        speed = int(self._ask(m.speed + m.suffix(letter)))
        if not speed and not m.single:  # 0 for the axis: it uses the global speed
            speed = int(self._ask(m.speed))
        scale = self._axes[i]["scale"]
        return float(speed) if not scale else round(speed / scale, 6)

    def _channel(self, channel):
        if not isinstance(channel, int) or isinstance(channel, bool) or not 0 <= channel < len(self.state["channels"]):
            raise ValueError(f"There is no channel {channel!r} (0 to {len(self.state['channels']) - 1})")
        return self.state["channels"][channel]

    # --- moves ----------------------------------------------------------------------------------------------------------------
    def _move(self, i, command, target, what):
        """Send a move (or a homing) and wait until the axis has stopped; the state then says where it is."""
        state, letter, bits = self.state["channels"][i], self._axes[i]["letter"], self._model.bits
        if not state["is_enabled"]:
            raise ValueError(f"Channel {i} (axis {letter}) is switched off: switch it on with set_enabled first")
        with self._locks[i]:
            self._stops[i].clear()
            status = self._statuses(i)[i]
            if status & (bits["plus_error"] | bits["minus_error"]):  # a latched limit error refuses every move: clear it (the move away is what is wanted)
                self._do("CLR" + self._model.suffix(letter))
            self._do(command)
            state["target_position"] = target
            state["is_moving"] = True
            end, finished = time.monotonic() + self.move_timeout_s, False
            try:
                while True:
                    moving = self._read(i, self._statuses(i)[i])
                    if not moving:
                        if self._stops[i].is_set():
                            raise InterruptedError(f"The {what} of channel {i} was stopped")
                        finished = True
                        break
                    if time.monotonic() > end:
                        self._do(("ABORT" if self.abrupt_stop else "STOP") + self._model.suffix(letter))
                        raise TimeoutError(f"Channel {i} did not stop within {self.move_timeout_s:g} s; stopped")
                    if not self.running:
                        raise RuntimeError("The device is shutting down")
                    time.sleep(0.02)
            finally:
                if not finished:  # stopped on the way: the next move_by counts from here
                    try:
                        self._read(i, self._statuses(i)[i])
                    except (ConnectionLost, TransportTimeout):
                        pass  # the error that ended the move says it
                    state["is_moving"] = False
                    state["target_position"] = state["actual_position"]
            if target is not None and state["actual_position"] != target and state["limit"]:
                reached = state["actual_position"]
                state["target_position"] = reached
                raise RuntimeError(f"Channel {i} ran into its {state['limit']} limit switch at {reached:g} {state['unit']}, short of {target:g}")

    @action
    def set_position(self, channel: int, position: float):
        """Moves to a position (steps, or micrometres/degrees with a scale) and returns when the axis has stopped there."""
        self._channel(channel)
        pulses = self._to_pulses(channel, position)
        if not -2**31 <= pulses < 2**31:
            raise ValueError(f"The position counter is 32 bits: {position:g} is beyond it")
        letter = self._axes[channel]["letter"]
        self._move(channel, f"{letter}{pulses}", self._to_unit(channel, pulses), "move")

    @action
    def move_by(self, channel: int, distance: float):
        """Moves by a distance from the target (negative: backwards) and returns when the axis has stopped."""
        state = self._channel(channel)
        target = state["target_position"] if state["target_position"] is not None else state["actual_position"]
        self.set_position(channel, target + distance)

    @action
    def stop(self, channel: int | None = None):
        """Stops one channel or all (with deceleration, unless `abrupt_stop`) and returns when they stand; a move in progress there fails
        with InterruptedError, and its target is where it stopped."""
        channels = list(range(len(self.state["channels"]))) if channel is None else [channel]
        for i in channels:
            self._channel(i)
        word = "ABORT" if self.abrupt_stop else "STOP"
        for i in channels:
            self._stops[i].set()
            self._do(word + self._model.suffix(self._axes[i]["letter"]))
        for i in channels:
            if self._locks[i].acquire(timeout=self.move_timeout_s):  # the move has seen it stop and the state says where
                self._locks[i].release()

    @action
    def home(self, channel: int):
        """Runs the axis' homing routine (`home_mode`, `home_direction`) and returns when it is done; the counter is 0 at the home
        mark (a routine with deceleration stops a little past it, so the position may not be 0)."""
        state = self._channel(channel)
        a = self._axes[channel]
        command = self._model.homes[a["home"]].format(axis=a["letter"], direction=a["direction"])
        self._move(channel, command, None, "homing")
        state["target_position"] = state["actual_position"]
        state["is_referenced"] = True

    @action
    def set_zero(self, channel: int):
        """From now on the position of this channel is 0 where it is (sets the controller's counter; nothing moves)."""
        state = self._channel(channel)
        with self._locks[channel]:
            self._do(f"P{self._axes[channel]['letter']}=0")
            self._read(channel, self._statuses(channel)[channel])
            state["target_position"] = state["actual_position"]

    @action
    def set_velocity(self, channel: int, velocity: float):
        """The axis' high speed: pulses per second (with a scale: micrometres or degrees per second). Applies from the next move."""
        self._channel(channel)
        m, a = self._model, self._axes[channel]
        pulses = round(velocity * a["scale"]) if a["scale"] else velocity
        if pulses != int(pulses) or not m.speed_range[0] <= pulses <= m.speed_range[1]:
            low, high = (v / a["scale"] if a["scale"] else v for v in m.speed_range)
            unit = "pulses" if not a["scale"] else a["unit"]
            raise ValueError(f"The {m.name}'s speed is {low:.12g} to {high:.12g} {unit} per second{' (whole pulses)' if not a['scale'] else ''}, not {velocity:g}")
        self._do(f"{m.speed}{m.suffix(a['letter'])}={int(pulses)}")
        self.state["channels"][channel]["velocity"] = self._velocity(channel)

    @action
    def set_enabled(self, channel: int, is_enabled: bool):
        """Switches the axis' motor output on or off (EO). An axis that is off keeps its counter but holds no torque."""
        state = self._channel(channel)
        self._do(f"{self._eo(channel)}={1 if is_enabled else 0}")
        state["is_enabled"] = self._ask(self._eo(channel)) == "1"

    @action
    def simulate_unplug(self, seconds: float = 3.0):
        """Only when simulating: the fake controller's port fails for a while, as a pulled cable does (to see the device go offline)."""
        if not self.simulate:
            raise ValueError("Only available with simulate = True")
        fake = self._fake
        fake.unplugged = True
        threading.Timer(seconds, lambda: setattr(fake, "unplugged", False)).start()

    # --- background -----------------------------------------------------------------------------------------------------------
    def run(self):
        while self.running:
            if self.sleep(self.poll_s):
                break
            self.update()

    def update(self):
        """Reads position and status of every axis that is not moving (a moving axis is read by its move). A lost port or a silent
        controller raises (the device goes offline and reconnects); a refused read becomes the channel's status, logged once."""
        try:
            shared = None if self._model.status_per_axis else self._statuses()
        except ValueError as e:  # MST refused: every axis says so
            shared = e
        for i, channel in enumerate(self.state["channels"]):
            if not self._locks[i].acquire(blocking=False):
                continue
            try:
                if isinstance(shared, Exception):
                    raise shared
                self._read(i, shared[i] if shared is not None else self._statuses(i)[i])
                if channel["status"].startswith("error: could not read"):
                    channel["status"] = "ok"
                self._failing[i] = False
            except (ConnectionLost, TransportTimeout):
                raise
            except ValueError as e:
                if not self._failing[i]:  # once, not at every poll
                    self.log.warning("Channel %d: could not read the axis: %s", i, e)
                self._failing[i] = True
                channel["status"] = f"error: could not read the axis ({e})"
            finally:
                self._locks[i].release()
