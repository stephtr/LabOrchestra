# /// script
# requires-python = ">=3.11"
# dependencies = ["pyserial"]  # for RS-232 and USB (a virtual COM port); TCP/IP needs nothing
# ///
# title: Physik Instrumente (PI) GCS motion controller
# maker: Physik Instrumente (PI)
# category: motion
"""C-863, C-884, C-663, E-709, E-727, E-754, E-517 and others with GCS 2.0; serial, USB or Ethernet.

Stages on a Physik Instrumente (PI) controller that speaks PI's General Command Set (GCS 2.0): motor controllers such as the C-863
Mercury, C-884 and C-663, and digital piezo controllers such as the E-709, E-727, E-754 and E-517; the older E-516 (GCS 1) as far
as its commands are the same. (The E-515 display module speaks a SCPI dialect instead: driver `physik_instrumente_e515`.)

**Connection.** RS-232, or USB, which the controller shows as a virtual COM port (PI's USB driver on Windows, which comes with PI's
software; Linux uses its own): set `port`. The baud rate is set on the controller (DIP switches or a parameter) and must match
`baudrate`: 115200 is the default of the current controllers; older ones (E-516, C-862) are often set to 9600 or 38400 (check the
controller's manual). `rtscts` switches on hardware handshake for controllers set up for it. TCP/IP: set `host`; PI controllers listen on
port 50000 (`tcp_port`). A command ends with LF and so does every reply line; a reply of several lines ends each line but the last with
a space before the LF (the manual's rule, which this driver follows to know where a reply ends).

**Axes** are the controller's own identifiers ("1", "A", "X", ...), listed by `SAI?`; `axes` picks some of them (empty: all). A channel's
position is in the controller's unit for that axis (`PUN?`: mm, um, nm, deg, rad, mrad, urad), converted to the Positioner profile's
units: micrometres for a linear axis, degrees for a rotation axis. A controller that does not report units gets them from `axis_units`
(`{"A": "um"}`), else micrometres. `position_min`/`position_max` are the travel limits the controller reports (`TMN?`/`TMX?`); a target
outside them is refused before anything moves.

**Modes.** `closed_loop` (servo on, `SVO`): `MOV` to a position, `ONT?` says when it is there, `VEL` sets the velocity (unit per second).
A move switches the servo on when it is off. `voltage` (servo off, `SVA`, in volts): only where `open_loop_volts` is set, since what `SVA`
means depends on the controller: on the E-516 and the analog-amplifier interfaces it is the piezo voltage, on the E-709/E-727/E-754 a
dimensionless control value that corresponds to the position, which no mode of the profile describes. `voltage_min`/`voltage_max` are the
controller's voltage limits (`VMI?`/`VMA?`) where it has them.

**Commands.** After every command the driver asks `ERR?` (the controller keeps only the last error) and passes the controller's message to
the caller; a value it refuses (out of limits, servo off, axis not referenced, ...) is a ValueError. `stop` sends `HLT` (one axis; `STP`,
which stops every axis, where `HLT` is unknown); the error 10 ("controller was stopped by command") that a stop leaves is expected and
cleared. `home` makes the reference move (`home_with`: `FRF` to the reference switch, `FNL`/`FPL` to the negative/positive limit switch)
and waits until `FRF?` says the axis is referenced; a motor stage refuses absolute moves until then. `remote_control` sends `ONL 1`, so that the
controller takes its commands from this interface rather than from its front panel or analog input (controllers without `ONL` ignore it).

The positions are read every `poll_seconds`; a controller that stops answering makes the device offline, and it reconnects by itself.
`simulate = True` runs a fake controller on a local socket that answers GCS for two axes (a motor stage in mm that has to be referenced,
and a piezo stage in um with a sensor and an open-loop voltage), so the same code runs as with hardware.

Written from PI's GCS 2.0 command reference (PZ283E, the E-754 GCS commands manual, release 1.1.0, 2019: syntax, reply format, the
commands above and the error codes) and an EPICS driver note on the E-516; ideas from pylablib's PhysikInstrumente.base (Alexey
Shkarin); no code taken. Untested on hardware."""

import math
import threading
import time

from laborchestra import Device, action
from laborchestra.profiles import Positioner
from laborchestra.testing import FakeScpiServer
from laborchestra.transport import ConnectionLost, Serial, Tcp, Transport, TransportTimeout

# The controller errors of GCS 2.0 that a driver of stages meets (PZ283E, "Controller errors"; the numbers are the same on every GCS controller)
ERRORS = {
    0: "no error", 1: "parameter syntax error", 2: "unknown command", 3: "command length out of limits or command buffer overrun",
    5: "unallowable move attempted on an unreferenced axis, or move attempted with servo off", 7: "position out of limits",
    8: "velocity out of limits", 10: "controller was stopped by command", 15: "invalid axis identifier", 17: "parameter out of range",
    23: "illegal axis", 24: "incorrect number of parameters", 25: "invalid floating point number", 26: "parameter missing",
    31: "axis has no reference sensor", 32: "axis has no limit switch", 34: "command not allowed for the selected stage",
    45: "referencing failed", 49: "move to limit switch failed", 50: "attempt to reference an axis with referencing disabled",
    51: "the axis is controlled by a joystick", 54: "unknown parameter", 60: "protected parameter: command level (CCL) too low",
    63: "initialization still in progress", 66: "voltage out of limits", 72: "motion commands are not allowed while the analog target is active",
    73: "motion commands are not allowed while the wave generator is active", 79: "open-loop commands (SVA, SVR) are not allowed when servo is on",
    84: "motor is off", 88: "move without referenced stage", 89: "command not allowed in the current motion mode",
    200: "no stage connected to the axis", 215: "the connection between controller and stage may be broken",
    216: "the stage has driven into a limit switch", 302: "voltage out of limits", 303: "open-loop motion attempted when servo is on",
    500: "the emergency stop is still set", 503: "collision sensor activated", 505: "a sensor signal is not valid",
    506: "the servo loop was unstable and was switched off",
}
# the value or the command does not suit the axis: the caller's mistake, the stage is fine (a ValueError)
REFUSED = {1, 2, 5, 7, 8, 15, 17, 23, 24, 25, 26, 31, 32, 34, 50, 51, 54, 60, 66, 72, 73, 79, 84, 88, 89, 302, 303}
UNSUPPORTED = {2, 15, 23, 34, 54}  # a query answered with one of these: the controller, or this axis, does not have it
STOPPED = 10
HINTS = {5: " (reference the axis with home first, or switch the servo on)"}

# the controller's unit (PUN?) -> (type of the channel, factor from the controller's value to the profile's um or deg)
UNITS = {"nm": ("linear", 1e-3), "um": ("linear", 1.0), "mm": ("linear", 1e3), "m": ("linear", 1e6),
         "deg": ("rotation", 1.0), "rad": ("rotation", 180 / math.pi), "mrad": ("rotation", 180 / math.pi / 1e3),
         "urad": ("rotation", 180 / math.pi / 1e6)}
ALIASES = {"micron": "um", "microns": "um", "mum": "um", "°": "deg", "degree": "deg", "degrees": "deg"}
HOMING = ("FRF", "FNL", "FPL")


class GcsError(RuntimeError):
    """The controller reported an error that is not the caller's mistake (a failed reference move, a broken stage, ...)."""

    def __init__(self, code: int, command: str):
        self.code = code
        super().__init__(message(code, command))


class GcsRefused(ValueError):
    """The controller refused a command or a value (out of limits, servo off, not referenced, unknown command, ...)."""

    def __init__(self, code: int, command: str):
        self.code = code
        super().__init__(message(code, command))


def message(code: int, command: str) -> str:
    return f"The controller answered '{command}' with error {code}: {ERRORS.get(code, 'see the error codes in its GCS manual')}{HINTS.get(code, '')}"


def gcs_error(code: int, command: str) -> Exception:
    return GcsRefused(code, command) if code in REFUSED else GcsError(code, command)


def format_number(value: float) -> str:
    """A number as GCS takes it: plain decimal notation, no exponent, trailing zeros dropped (10.0 -> "10")."""
    text = f"{float(value):.10f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def reply_value(line: str, axis: str | None = None) -> str:
    """The value of one reply line: `<axis>=<value>` (GCS 2.0), or the bare value (the E-516 leaves the axis out)."""
    line = line.strip()
    if "=" not in line:
        return line
    key, _, value = line.partition("=")
    if axis is not None and key.strip().upper() != str(axis).upper():
        raise ValueError(f"A reply for axis {key.strip()} came where one for axis {axis} was expected: {line!r}")
    return value.strip()


def convert_unit(text: str, axis: str) -> tuple[str, float]:
    """(type of the channel, factor to um or deg) of a unit as the controller writes it ("mm", "µm", "MICRON", "deg", "mrad", ...)."""
    unit = text.strip().lower().replace("µ", "u").replace("μ", "u")
    unit = ALIASES.get(unit, unit)
    if unit not in UNITS:
        raise ValueError(f"Axis {axis} is in '{text}', which this driver cannot convert to um or deg: set axis_units, e.g. {{\"{axis}\": \"mm\"}}")
    return UNITS[unit]


def clean(value: float) -> float:
    """Without the noise of the conversion (5000.000000001 -> 5000.0)."""
    return float(f"{value:.12g}")


class _Gcs:
    """GCS over a transport: commands followed by ERR?, queries with replies of one or more lines, and probes of what a controller has."""

    def __init__(self, transport: Transport, probe_timeout: float):
        self.t, self.probe_timeout = transport, probe_timeout
        self.missing: set[str] = set()  # commands the controller does not know (error 2), not asked again

    def _lines(self, timeout: float | None) -> list[str]:
        lines = []
        while True:
            line = self.t.read(timeout)
            lines.append(line.strip())
            if not line.endswith(" "):  # every line of a reply but the last ends with a space
                return lines

    def error(self) -> int:
        """The last error, which ERR? also clears (0: none)."""
        reply = self.t.query("ERR?")
        try:
            return int(reply.strip())
        except ValueError:
            raise ValueError(f"ERR? answered {reply!r}, which is not an error number") from None

    def send(self, command: str, allow: tuple[int, ...] = ()) -> int:
        """A command (they have no reply), then ERR?: an error is raised unless it is in `allow`."""
        with self.t.lock:
            self.t.write(command)
            code = self.error()
        if code and code not in allow:
            raise gcs_error(code, command)
        return code

    def ask(self, command: str, timeout: float | None = None) -> list[str]:
        """The lines of the reply to a query. A query the controller refuses has no reply: then ERR? says why."""
        with self.t.lock:
            self.t.write(command)
            try:
                return self._lines(timeout)
            except TransportTimeout:
                self.t.flush_input(0.1)  # a reply that was only late
                code = self.error()  # no answer to this either: the controller is gone (TransportTimeout)
        if code:
            raise gcs_error(code, command)
        raise TransportTimeout(f"No answer to '{command}' within {self.t.timeout if timeout is None else timeout:g} s")

    def ask_axis(self, command: str, axis: str, timeout: float | None = None) -> str:
        return reply_value(self.ask(f"{command} {axis}", timeout)[0], axis)

    def probe(self, command: str, axis: str | None = None) -> str | None:
        """A query that not every controller or axis has: its value, or None when the controller says it does not have it."""
        if command in self.missing:
            return None
        try:
            if axis is None:
                return " ".join(self.ask(command, self.probe_timeout))
            return self.ask_axis(command, axis, self.probe_timeout)
        except (GcsError, GcsRefused) as e:
            if e.code not in UNSUPPORTED:
                raise
            if e.code == 2:
                self.missing.add(command)
            return None


class _Axis:
    """What is known about one axis of the controller."""

    def __init__(self, name: str, kind: str, factor: float):
        self.name, self.kind, self.factor = name, kind, factor
        self.has_ont = self.has_vel = self.has_vol = False
        self.limits: tuple[float, float] | None = None  # in the profile's unit
        self.volts: tuple[float, float] | None = None

    def to_state(self, value: str | float) -> float:
        return clean(float(value) * self.factor)

    def to_controller(self, value: float) -> str:
        return format_number(value / self.factor)


class _FakeAxis:
    def __init__(self, unit: str, low: float, high: float, velocity: float, max_velocity: float, start: float, referenced: bool,
                 stage: str, volts: tuple[float, float] | None = None):
        self.unit, self.low, self.high, self.velocity, self.max_velocity = unit, low, high, velocity, max_velocity
        self.referenced, self.needs_reference, self.stage, self.volts = referenced, not referenced, stage, volts
        self.servo, self.voltage, self.referencing = False, 0.0, False
        self.target = start
        self.motion = (0.0, start, start, 1.0)  # (start time, from, to, velocity)
        if volts:
            self.voltage = volts[0] + (start - low) / (high - low) * (volts[1] - volts[0])

    def where(self) -> float:
        t0, a, b, velocity = self.motion
        travelled = (time.monotonic() - t0) * velocity
        here = b if travelled >= abs(b - a) else a + travelled * (1 if b > a else -1)
        if here == b and self.referencing:
            self.referencing, self.referenced = False, True
        return here

    def moving(self) -> bool:
        return self.where() != self.motion[2]

    def go(self, target: float) -> None:
        self.motion = (time.monotonic(), self.where(), target, self.velocity)
        self.target = target

    def halt(self) -> None:
        here = self.where()
        self.motion = (time.monotonic(), here, here, 1.0)
        self.target, self.referencing = here, False


class _FakeController:
    """A simulated GCS 2.0 controller on a local socket, with two axes: "1" a motor stage in mm that has to be referenced (FRF) before it
    moves, "2" a piezo stage in um with a sensor (referenced from the start) whose open-loop value is the voltage (-20 to 120 V). Moves
    take time at the axis' velocity; STP and HLT stop them and set error 10; only the last error is kept, and ERR? clears it."""

    def __init__(self):
        self.axes = {"1": _FakeAxis("mm", 0.0, 25.0, 10.0, 50.0, 3.2, False, "M-111.1DG (simulated)"),
                     "2": _FakeAxis("µm", 0.0, 100.0, 2000.0, 1e5, 20.0, True, "P-621.1CD (simulated)", volts=(-20.0, 120.0))}
        self.error = 0
        self.online = False
        self.server = FakeScpiServer(self.handle, idn="(c)2026 Physik Instrumente (PI) GmbH & Co. KG, GCS controller (simulated), 0, 1.0")

    def _fail(self, code: int) -> None:
        self.error = code

    def handle(self, command: str):
        words = command.split()
        name, args = words[0].upper(), words[1:]
        if name == "ERR?":
            code, self.error = self.error, 0
            return str(code)
        if name == "SAI?":
            return " \n".join(self.axes).encode("latin-1")
        if name == "ONL":
            if args not in (["1"], ["0"]):
                return self._fail(24)
            self.online = args == ["1"]
            return None
        if name in ("STP", "HLT"):
            names = args or list(self.axes)
            if any(a not in self.axes for a in names) or (args and name == "STP"):
                return self._fail(15 if name == "HLT" else 24)
            for a in names:
                self.axes[a].halt()
            return self._fail(STOPPED)
        if name.endswith("?"):
            names = args or list(self.axes)
            if any(a not in self.axes for a in names):
                return self._fail(15)
            values = [self._query(name, self.axes[a]) for a in names]
            if any(isinstance(v, int) for v in values):  # an error code: no reply
                return self._fail(next(v for v in values if isinstance(v, int)))
            return " \n".join(f"{a}={v}" for a, v in zip(names, values)).encode("latin-1")
        if name in ("FRF", "FNL", "FPL"):
            names = args or list(self.axes)
            if any(a not in self.axes for a in names):
                return self._fail(15)
            for a in names:
                axis = self.axes[a]
                if not axis.servo:
                    return self._fail(5)
                axis.go({"FRF": (axis.low + axis.high) / 2, "FNL": axis.low, "FPL": axis.high}[name])
                axis.referencing, axis.referenced = True, False
            return None
        if name in ("MOV", "MVR", "SVO", "VEL", "SVA"):
            if not args or len(args) % 2:
                return self._fail(24)
            pairs = list(zip(args[::2], args[1::2]))
            if any(a not in self.axes for a, _ in pairs):
                return self._fail(15)
            try:
                pairs = [(self.axes[a], float(v)) for a, v in pairs]
            except ValueError:
                return self._fail(25)
            for axis, value in pairs:  # a line is carried out as a whole or not at all
                code = self._check(name, axis, value)
                if code:
                    return self._fail(code)
            for axis, value in pairs:
                self._set(name, axis, value)
            return None
        return self._fail(2)

    def _query(self, name: str, axis: _FakeAxis):
        here = axis.where()
        if name == "POS?":
            return f"{here:.6f}"
        if name == "MOV?":
            return f"{axis.target:.6f}"
        if name == "ONT?":
            return "1" if axis.servo and not axis.moving() else "0"
        if name in ("SVO?", "FRF?"):
            return "1" if (axis.servo if name == "SVO?" else axis.referenced) else "0"
        if name in ("VEL?", "TMN?", "TMX?"):
            return f"{ {'VEL?': axis.velocity, 'TMN?': axis.low, 'TMX?': axis.high}[name]:.6f}"
        if name == "PUN?":
            return axis.unit
        if name == "CST?":
            return axis.stage
        if name in ("SVA?", "VOL?", "VMI?", "VMA?"):
            if not axis.volts:
                return 34
            return f"{ {'SVA?': axis.voltage, 'VOL?': axis.voltage, 'VMI?': axis.volts[0], 'VMA?': axis.volts[1]}[name]:.4f}"
        return 2

    def _check(self, name: str, axis: _FakeAxis, value: float) -> int:
        if name in ("MOV", "MVR"):
            target = value + (axis.target if name == "MVR" else 0)
            if not axis.servo or (axis.needs_reference and not axis.referenced):
                return 5
            if not axis.low <= target <= axis.high:
                return 7
        if name == "VEL" and not 0 < value <= axis.max_velocity:
            return 8
        if name == "SVA":
            if not axis.volts:
                return 34
            if axis.servo:
                return 79
            if not axis.volts[0] <= value <= axis.volts[1]:
                return 17
        return 0

    def _set(self, name: str, axis: _FakeAxis, value: float) -> None:
        if name in ("MOV", "MVR"):
            axis.go(value + (axis.target if name == "MVR" else 0))
        elif name == "VEL":
            axis.velocity = value
        elif name == "SVO":
            axis.servo = bool(value)
            axis.halt()  # the target becomes where the axis is, in either direction
            if axis.volts and not axis.servo:  # open loop goes on from the voltage that holds the axis where it is
                axis.voltage = axis.volts[0] + (axis.where() - axis.low) / (axis.high - axis.low) * (axis.volts[1] - axis.volts[0])
        elif name == "SVA":  # open loop: the piezo goes where the voltage puts it, at once
            axis.voltage = value
            position = axis.low + (value - axis.volts[0]) / (axis.volts[1] - axis.volts[0]) * (axis.high - axis.low)
            axis.motion = (time.monotonic(), position, position, 1.0)
            axis.target = position


class PhysikInstrumenteGcs(Device):
    """Stages on a PI controller that speaks GCS. Positions are micrometres (linear) or degrees (rotation); volts in the voltage mode."""

    profiles = [Positioner]
    units = {"channels.*.voltage_min": "V", "channels.*.voltage_max": "V"}

    port: str = ""  # RS-232 or USB (a virtual COM port), e.g. "COM3"; not needed for TCP/IP or when simulating
    option_choices = {"port": "serial_ports"}  # the dialog for adding the device offers the serial ports
    baudrate: int = 115200  # as set on the controller (older controllers are often at 9600 or 38400)
    rtscts: bool = False  # hardware handshake, for a controller set up for it
    host: str = ""  # TCP/IP: the controller's address (instead of `port`)
    tcp_port: int = 50000  # PI controllers listen on 50000
    axes: list = []  # the axes to use, by their identifiers ("1", "A", "X"); empty: all the controller lists (SAI?)
    axis_units: dict = {}  # the unit of an axis whose controller does not report it (PUN?), e.g. {"A": "um", "C": "urad"}; also overrides it
    open_loop_volts: bool = False  # the controller's open-loop value (SVA) is the piezo voltage (E-516, analog-amplifier interfaces): offer the voltage mode
    remote_control: bool = True  # switch the controller to remote control (ONL 1); False: its front panel or analog input stays in charge
    home_with: str = "FRF"  # the reference move of home: FRF (reference switch), FNL or FPL (negative or positive limit switch)
    simulate = False  # no hardware: a fake controller with a motor stage (axis 1, mm) and a piezo stage (axis 2, um)
    poll_seconds = 1.0  # how often the positions are read
    timeout_s = 2.0  # for a reply
    probe_timeout_s = 0.5  # for a query at the start that the controller may not have
    move_timeout_s = 120.0  # a move or reference move that lasts longer is halted and fails
    settle_s = 0.05  # after an open-loop value, or a move on an axis without ONT?, before the position is read
    use_on_target = True  # a move waits for ONT?; False: for settle_s (the E-516 is said to report on target only with velocity control, VCO, on)

    state = {"simulated": False, "identity": None, "channels": []}

    # --- connection ------------------------------------------------------------------------------
    def connect(self):
        if str(self.home_with).upper() not in HOMING:
            raise ValueError(f"'home_with' is one of {', '.join(HOMING)}, not {self.home_with!r}")
        line = dict(timeout=self.timeout_s, termination="\n", read_termination="\n", encoding="latin-1")  # latin-1: "µm" arrives as one byte
        if self.simulate:
            if getattr(self, "_fake", None) is None:
                self._fake = _FakeController()
            transport = Tcp(self._fake.server.host, self._fake.server.port, **line)
        elif self.host:
            transport = Tcp(self.host, self.tcp_port, **line)
        elif self.port:
            transport = Serial(self.port, self.baudrate, rtscts=self.rtscts, **line)
        else:
            raise ValueError("Set the option 'port' (RS-232 or USB, e.g. COM3) or 'host' (TCP/IP), or 'simulate' to run without hardware")
        self.state["simulated"] = self.simulate
        self._transport = transport.open()
        gcs = self._gcs = _Gcs(self._transport, self.probe_timeout_s)
        self._transport.flush_input(0.1)  # what an earlier session left unread
        identity = " ".join(gcs.ask("*IDN?")).strip()
        gcs.error()  # an error left from before (10 after a stop) would otherwise be blamed on the first command
        names = [str(a).strip() for a in self.axes] if self.axes else self._list_axes(identity)
        if not names:
            raise ValueError("The controller lists no axes (SAI?)")
        if self.remote_control:
            self._go_online(len(names))
        self._axes: list[_Axis] = []
        channels = []
        for name in names:
            axis, channel = self._describe(name)
            self._axes.append(axis)
            channels.append(channel)
        self._locks = [threading.Lock() for _ in names]  # one action of a channel at a time; channels move at the same time
        self._stops = [threading.Event() for _ in names]
        self.state["identity"] = identity
        self.state["channels"] = channels
        for i in range(len(names)):
            self._refresh(i)
        self.log.info("%s: axes %s", identity, ", ".join(f"{a.name} ({c['controller_unit']})" for a, c in zip(self._axes, channels)))

    def _list_axes(self, identity: str) -> list[str]:
        lines = [line for line in self._gcs.ask("SAI?") if line]
        if len(lines) == 1 and " " in lines[0]:
            return lines[0].split()
        if len(lines) == 1 and len(lines[0]) > 1 and "E-516" in identity.upper():
            return list(lines[0])  # the E-516 answers all its axes in one word ("ABC"), as pylablib reads it
        return lines

    def _go_online(self, count: int) -> None:
        try:
            self._gcs.send("ONL 1")
        except (GcsError, GcsRefused) as e:
            if e.code == 2:
                return  # no ONL: the controller always takes commands from its interface
            if e.code not in (1, 15, 24, 26):
                raise
            # GCS 2.0 interface modules (E-517) take ONL per channel; numbering the channels from 1 is a guess, untested
            self._gcs.send("ONL " + " ".join(f"{i} 1" for i in range(1, count + 1)))

    def _describe(self, name: str) -> tuple[_Axis, dict]:
        gcs = self._gcs
        unit = self.axis_units.get(name) or gcs.probe("PUN?", name)
        if unit is None:
            self.log.warning("Axis %s does not report its unit (PUN?): taken as micrometres. If it is another, set axis_units", name)
            unit = "um"
        kind, factor = convert_unit(unit, name)
        axis = _Axis(name, kind, factor)
        low, high = gcs.probe("TMN?", name), gcs.probe("TMX?", name)
        if low is None or high is None:
            low, high = gcs.probe("NLM?", name), gcs.probe("PLM?", name)  # the E-516's soft limits
        if low is not None and high is not None:
            axis.limits = (axis.to_state(low), axis.to_state(high))
        axis.has_ont = self.use_on_target and gcs.probe("ONT?", name) is not None
        velocity = gcs.probe("VEL?", name)
        axis.has_vel = velocity is not None
        servo = gcs.probe("SVO?", name)
        referenced = gcs.probe("FRF?", name)
        stage = gcs.probe("CST?", name)
        modes = ["closed_loop"]
        if self.open_loop_volts and gcs.probe("SVA?", name) is not None:
            modes.append("voltage")
            axis.has_vol = gcs.probe("VOL?", name) is not None
            vmin, vmax = gcs.probe("VMI?", name), gcs.probe("VMA?", name)
            if vmin is not None and vmax is not None:
                axis.volts = (float(vmin), float(vmax))
        is_servo_on = servo is None or servo.strip() == "1"  # a controller without SVO? is always in closed loop
        channel = {"type": kind, "unit": "deg" if kind == "rotation" else "um", "mode": "voltage" if not is_servo_on and "voltage" in modes else "closed_loop",
                   "modes": modes, "target_position": None, "actual_position": None, "is_moving": False, "status": "ok", "axis": name,
                   "controller_unit": unit, "stage": stage, "is_servo_on": is_servo_on}
        if axis.limits:
            channel["position_min"], channel["position_max"] = axis.limits
        if axis.volts:
            channel["voltage_min"], channel["voltage_max"] = axis.volts
        if referenced is not None:
            channel["is_referenced"] = referenced.strip() == "1"
        if axis.has_vel:
            channel["velocity"] = axis.to_state(velocity)
        if channel["mode"] == "voltage":
            channel["unit"] = "V"
            channel.pop("velocity", None)
        return axis, channel

    def close(self):
        if getattr(self, "_transport", None):
            self._transport.close()
        fake = getattr(self, "_fake", None)
        if fake and not self.running:
            fake.server.stop()
            self._fake = None

    # --- reading ---------------------------------------------------------------------------------
    def _channel(self, channel: int) -> tuple[dict, _Axis]:
        if not isinstance(channel, int) or isinstance(channel, bool) or not 0 <= channel < len(self._axes):
            raise ValueError(f"There is no channel {channel!r} (0 to {len(self._axes) - 1})")
        return self.state["channels"][channel], self._axes[channel]

    def _actual(self, state: dict, axis: _Axis) -> float:
        if state["mode"] == "voltage":
            return float(self._gcs.ask_axis("VOL?" if axis.has_vol else "SVA?", axis.name))
        return axis.to_state(self._gcs.ask_axis("POS?", axis.name))

    def _refresh(self, i: int) -> None:
        """Target and actual position of a channel, as the controller has them."""
        state, axis = self.state["channels"][i], self._axes[i]
        with self._transport.lock:
            if state["mode"] == "voltage":
                state["target_position"] = float(self._gcs.ask_axis("SVA?", axis.name))
            else:
                state["target_position"] = axis.to_state(self._gcs.ask_axis("MOV?", axis.name))
            state["actual_position"] = self._actual(state, axis)

    def _on_target(self, state: dict, axis: _Axis) -> bool | None:
        if state["mode"] != "closed_loop" or not axis.has_ont:
            return None
        return self._gcs.ask_axis("ONT?", axis.name) == "1"

    @action
    def update_positions(self):
        """Reads where every channel is (and whether it is moving); a channel busy with an action is left out: the action reports it."""
        for i, (state, axis) in enumerate(zip(self.state["channels"], self._axes)):
            if not self._locks[i].acquire(blocking=False):
                continue
            try:
                with self._transport.lock:
                    state["actual_position"] = self._actual(state, axis)
                    on_target = self._on_target(state, axis)
                state["is_moving"] = on_target is False and state["is_servo_on"]
                if state["status"] != "ok":
                    self.log.info("Channel %d (axis %s) answers again", i, axis.name)
                state["status"] = "ok"
            except (ConnectionLost, TransportTimeout):
                raise  # the controller is gone: offline, and connect again
            except (GcsError, GcsRefused, ValueError) as e:
                if state["status"] == "ok":  # once, not at every poll
                    self.log.warning("Channel %d (axis %s): could not read the position: %s", i, axis.name, e)
                state["status"] = f"error: {e}"
            finally:
                self._locks[i].release()

    def run(self):
        while self.running:
            self.update_positions()
            if self.sleep(self.poll_seconds):
                break

    # --- moving ----------------------------------------------------------------------------------
    def _servo(self, i: int, on: bool) -> None:
        state, axis = self.state["channels"][i], self._axes[i]
        if state["is_servo_on"] == on:
            return
        self._gcs.send(f"SVO {axis.name} {1 if on else 0}")
        state["is_servo_on"] = self._gcs.probe("SVO?", axis.name) in (None, "1")
        if state["is_servo_on"] != on:
            raise RuntimeError(f"Channel {i} (axis {axis.name}): the controller did not switch the servo {'on' if on else 'off'}")
        self.log.info("Channel %d (axis %s): servo %s", i, axis.name, "on" if on else "off")

    def _stopped(self, i: int, what: str) -> InterruptedError:
        state = self.state["channels"][i]
        self._refresh(i)  # after a stop the controller's target is where the axis is
        state["target_position"] = state["actual_position"]
        return InterruptedError(f"The {what} of channel {i} was stopped")

    def _wait(self, i: int, what: str, done) -> None:
        """Waits until `done()` (asked under the transport's lock, which also reads the position) says the axis is there."""
        state, axis = self.state["channels"][i], self._axes[i]
        end = time.monotonic() + self.move_timeout_s
        while True:
            with self._transport.lock:
                arrived = done()
                state["actual_position"] = self._actual(state, axis)
            if self._stops[i].is_set():
                raise self._stopped(i, what)
            if arrived:
                return
            if time.monotonic() > end:
                self._gcs.send(f"HLT {axis.name}", allow=(STOPPED,))
                raise RuntimeError(f"The {what} of channel {i} did not end within {self.move_timeout_s:g} s; it was halted")
            if not self.running:
                raise RuntimeError("The device is shutting down")
            time.sleep(0.02)

    def _go(self, i: int, position: float) -> None:
        state, axis = self.state["channels"][i], self._axes[i]
        unit = state["unit"]
        if state["mode"] == "voltage":
            if axis.volts and not axis.volts[0] <= position <= axis.volts[1]:
                raise ValueError(f"Channel {i} (axis {axis.name}) takes {axis.volts[0]:g} to {axis.volts[1]:g} V, not {position:g}")
            command = f"SVA {axis.name} {format_number(position)}"
        else:
            if axis.limits and not axis.limits[0] <= position <= axis.limits[1]:
                raise ValueError(f"Channel {i} (axis {axis.name}) moves from {axis.limits[0]:g} to {axis.limits[1]:g} {unit}, not to {position:g}")
            self._servo(i, True)  # MOV needs the servo
            command = f"MOV {axis.name} {axis.to_controller(position)}"
        self._stops[i].clear()
        state["is_moving"] = True
        try:
            self._gcs.send(command)
            state["target_position"] = position
            if state["mode"] == "voltage" or not axis.has_ont:
                if self._stops[i].wait(self.settle_s):
                    raise self._stopped(i, "move")
                state["actual_position"] = self._actual(state, axis)
            else:
                self._wait(i, "move", lambda: self._on_target(state, axis))
            state["status"] = "ok"
        except (InterruptedError, ConnectionLost, TransportTimeout, ValueError):
            raise  # stopped, the controller is gone (offline), or a refusal (the stage is fine)
        except Exception as e:
            state["status"] = f"error: {e}"
            raise
        finally:
            state["is_moving"] = False

    @action
    def set_position(self, channel: int, position: float):
        """Moves a channel to a position (um, deg, or V in the voltage mode) and returns when it is there (the controller says it is on target)."""
        self._channel(channel)
        with self._locks[channel]:
            self._go(channel, float(position))

    @action
    def move_by(self, channel: int, distance: float):
        """Moves a channel by a distance from its target, as GCS's MVR does, and returns when it is there. The target is read from the
        controller first (so a move made elsewhere counts) and the new one checked against the limits before anything moves."""
        state, axis = self._channel(channel)
        with self._locks[channel]:
            self._refresh(channel)
            self._go(channel, state["target_position"] + float(distance))

    @action
    def stop(self, channel: int | None = None):
        """Stops a channel (HLT, smoothly) or all (STP) and returns when the move has ended; the interrupted call fails with InterruptedError
        and the state says where the axis stopped. (A controller without HLT stops every axis.)"""
        channels = list(range(len(self._axes))) if channel is None else [channel]
        for i in channels:
            self._channel(i)
        for i in channels:
            self._stops[i].set()
        if channel is None:
            self._gcs.send("STP", allow=(STOPPED,))
        else:
            try:
                self._gcs.send(f"HLT {self._axes[channel].name}", allow=(STOPPED,))
            except GcsRefused as e:
                if e.code != 2:
                    raise
                self.log.warning("The controller has no HLT: STP stopped every axis")
                self._gcs.send("STP", allow=(STOPPED,))
        for i in channels:
            if self._locks[i].acquire(timeout=self.move_timeout_s):  # the move has ended and the state says where the axis is
                self._locks[i].release()

    @action
    def home(self, channel: int):
        """Makes the reference move of a channel (`home_with`: FRF to the reference switch, FNL/FPL to a limit switch) and returns when the
        controller says the axis is referenced; then absolute moves are allowed."""
        state, axis = self._channel(channel)
        command = f"{str(self.home_with).upper()} {axis.name}"
        with self._locks[channel]:
            if state["mode"] != "closed_loop":
                raise ValueError(f"Channel {channel} is in the {state['mode']} mode: a reference move needs closed_loop (set_mode)")
            self._servo(channel, True)
            self._stops[channel].clear()
            state["is_moving"] = True
            try:
                self._gcs.send(command)
                state["is_referenced"] = False

                def referenced():
                    done = self._gcs.ask_axis("FRF?", axis.name) == "1"
                    code = self._gcs.error()  # a failed reference move shows up here, not as a reply
                    if code == STOPPED:
                        self._stops[channel].set()
                    elif code:
                        raise gcs_error(code, command)
                    return done

                self._wait(channel, "reference move", referenced)
                self._refresh(channel)
                state["is_referenced"] = True
                state["status"] = "ok"
            except (InterruptedError, ConnectionLost, TransportTimeout, ValueError):
                raise
            except Exception as e:
                state["status"] = f"error: {e}"
                raise
            finally:
                state["is_moving"] = False

    @action
    def set_mode(self, channel: int, mode: str):
        """closed_loop (servo on: positions in um or deg) or voltage (servo off: the piezo voltage in V), one of the channel's modes."""
        state, axis = self._channel(channel)
        if mode not in state["modes"]:
            raise ValueError(f"Channel {channel} (axis {axis.name}) has the modes {', '.join(state['modes'])}, not {mode!r}")
        with self._locks[channel]:
            self._servo(channel, mode == "closed_loop")
            state["mode"] = mode
            if mode == "voltage":
                state["unit"] = "V"
                state.pop("velocity", None)
            else:
                state["unit"] = "deg" if axis.kind == "rotation" else "um"
                if axis.has_vel:
                    state["velocity"] = axis.to_state(self._gcs.ask_axis("VEL?", axis.name))
            self._refresh(channel)

    @action
    def set_velocity(self, channel: int, velocity: float):
        """The velocity of closed-loop moves in um/s (deg/s for a rotation axis); the controller may refuse what its stage cannot do."""
        state, axis = self._channel(channel)
        if not axis.has_vel or state["mode"] != "closed_loop":
            raise ValueError(f"Channel {channel} (axis {axis.name}) has no velocity to set" + ("" if axis.has_vel else " (no VEL? on this controller)")
                             + ("" if state["mode"] == "closed_loop" else " in the voltage mode"))
        if not velocity > 0:
            raise ValueError(f"The velocity is more than 0, not {velocity:g}")
        with self._locks[channel]:
            self._gcs.send(f"VEL {axis.name} {axis.to_controller(velocity)}")
            state["velocity"] = axis.to_state(self._gcs.ask_axis("VEL?", axis.name))

    @action
    def simulate_connection_loss(self, seconds: float = 3.0):
        """Only when simulating: the fake controller drops the connection and refuses new ones for a while (to see how the dashboard copes)."""
        if not self.simulate:
            raise ValueError("Only available with simulate = True")
        self._fake.server.refuse_for(seconds)
        self._fake.server.drop()
