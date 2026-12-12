# /// script
# requires-python = ">=3.11"
# dependencies = ["pyserial"]
# ///
# title: Trinamic TMCM stepper motor controller
# maker: Trinamic
# category: motion
"""TMCM-1110, 3110, 6110 and other TMCL modules; USB or serial.

Stepper motors on a Trinamic TMCM module with the TMCL firmware: the TMCM-1110 (one axis), TMCM-3110 (three) and TMCM-6110
(six), and other TMCM modules that speak TMCL with the same axis parameters. The driver speaks TMCL itself: a command is nine
bytes (module address, command, type, motor, a 32-bit value with its most significant byte first, and a checksum that is the sum
of the eight bytes before it), and so is the reply (host address, module address, status, command, value, checksum). Status 100
is "ok"; 1 is a wrong checksum, 2 an unknown command, 3 a wrong type, 4 a value the module does not take (a refusal).

**Connection:** the module's USB port is a virtual COM port (no driver needed on Linux and macOS; on Windows the one Trinamic
installs with its TMCL-IDE, if the system does not find one), or an RS-232/RS-485 adapter. Set `port`, `baudrate` (9600 unless it
was changed on the module) and `address` (the module's serial address, 1 unless changed).

**Positions** are microsteps, as the module counts them (unit "steps", the Positioner profile's step mode), counted from where the
module was switched on or last referenced. With an axis' `scale` they are micrometres (`type` "linear", `scale` = microsteps per
mm) or degrees (`type` "rotation", `scale` = microsteps per degree); the scale depends on the stage, the motor and the module's
microstep resolution (axis parameter 140), so it is the user's to give. Velocities are in the unit of the positions per second; the
module counts speed in its own units (0 to 2047, scaled by the pulse divisor, axis parameter 154), which the driver converts.

* `set_position` and `move_by` (to the target plus a distance, so the target never drifts) return when the motor has arrived; moves
  of different axes run at the same time. A motor stopped by a limit switch before its target makes the call fail and says which.
* `stop` (`MST`) ends a move; the interrupted call fails with InterruptedError and the state says where the motor stopped.
* `home` runs the module's reference search (`RFS`) with the reference search mode stored in the module (axis parameter 193,
  set it once with the TMCL-IDE); `is_referenced` is true after it, false after every (re)start of the device, since the driver
  cannot know whether somebody referenced the motor before.
* The positions are read every `poll_seconds`; a module that does not answer makes the device offline, and it reconnects by itself.
* `simulate = True` puts a fake module behind the driver that answers TMCL byte for byte (moves take time), so the same encoding,
  decoding and checks run as with the hardware.

Written from Trinamic's TMCL documentation as their own Python library (PyTrinamic) implements it (command and axis parameter
numbers, status codes, frame layout), with ideas from pylablib's `Trinamic.base` (Alexey Shkarin) for what works on a TMCM-1110;
no code taken. Untested on hardware."""

import struct
import threading
import time

from laborchestra import Device, action
from laborchestra.profiles import Positioner
from laborchestra.transport import ConnectionLost, Serial, Transport, TransportTimeout

# TMCL commands
ROR, ROL, MST, MVP, SAP, GAP, RFS, VERSION = 1, 2, 3, 4, 5, 6, 13, 136
NAMES = {ROR: "ROR", ROL: "ROL", MST: "MST", MVP: "MVP", SAP: "SAP", GAP: "GAP", RFS: "RFS", VERSION: "GetVersion"}
# axis parameters
TARGET, ACTUAL, ACTUAL_SPEED, MAX_SPEED, TARGET_REACHED, RIGHT_LIMIT, LEFT_LIMIT, MICROSTEPS, PULSE_DIVISOR = 0, 1, 3, 4, 8, 10, 11, 140, 154
STATUS = {100: "ok", 101: "command loaded", 1: "wrong checksum", 2: "invalid command", 3: "wrong type", 4: "invalid value",
          5: "EEPROM locked", 6: "command not available"}
REFUSED = {3, 4}  # the module does not take this type or value: a ValueError for the caller
CLOCK = 16e6  # the TMC429's clock: microsteps per second = speed * CLOCK / (2**pulse_divisor * 2048 * 32) (as pylablib and the x110 manuals)
INT32 = (-(1 << 31), (1 << 31) - 1)
KINDS = ("linear", "rotation")


class TmclError(RuntimeError):
    """The module answered with an error status, or a reply could not be read."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def encode(address: int, command: int, type_: int, motor: int, value: int) -> bytes:
    """A TMCL command: address, command, type, motor/bank, the value (32 bits, most significant byte first), the checksum (the sum
    of the eight bytes before it, modulo 256)."""
    body = struct.pack(">BBBBi", address & 0xFF, command, type_, motor, int(value))
    return body + bytes([sum(body) & 0xFF])


def decode(frame: bytes) -> tuple[int, int, int, int, int]:
    """(reply address, module address, status, command, value) of a 9-byte reply; a wrong checksum is a TmclError."""
    if len(frame) != 9:
        raise TmclError(f"A TMCL reply has 9 bytes, not {len(frame)}: {frame.hex(' ')}")
    if sum(frame[:8]) & 0xFF != frame[8]:
        raise TmclError(f"The reply's checksum is wrong: {frame.hex(' ')}", 1)
    return struct.unpack(">BBBBi", frame[:8])


class Stopped(InterruptedError):
    """A move that `stop` ended."""


class _Axis:
    """One channel: the motor number on the module and the conversion between microsteps and the unit of the state."""

    def __init__(self, motor: int, kind: str, scale: float):
        self.motor, self.kind, self.scale = motor, kind, scale
        self.microsteps = 1  # per full step (parameter 140), for the state
        self.pulse_divisor = 3

    @property
    def unit(self) -> str:
        return "steps" if not self.scale else ("um" if self.kind == "linear" else "deg")

    def to_unit(self, steps: float) -> float:
        if not self.scale:
            return float(steps)
        return round(steps / self.scale * (1000.0 if self.kind == "linear" else 1.0), 6)

    def to_steps(self, value: float) -> float:
        """Microsteps (not rounded) for a value in the unit of the state."""
        return value / (1000.0 if self.kind == "linear" else 1.0) * self.scale if self.scale else value

    def speed_factor(self) -> float:
        """Microsteps per second for one unit of the module's speed."""
        return CLOCK / (2 ** self.pulse_divisor * 2048 * 32)


class _FakeModule(Transport):
    """A TMCM module that is not there, for `simulate`: it answers TMCL as the firmware does (the checksum checked, the status codes,
    the axis parameters the driver uses), and motors move at their speed, so a move takes time and can be stopped."""

    def __init__(self, address: int, motors: int, model: str = "6110", **kw):
        super().__init__(**kw)
        self.address, self.model = address, model
        self.motors = [{"n": n, "from": 0.0, "to": 0.0, "t0": 0.0, "rate": 1.0, "speed": 1000, "microsteps": 6, "pulse_divisor": 3,
                        "homing": False, "held": None} for n in range(motors)]
        self.limits: dict[int, tuple[float, float]] = {}  # motor -> (left, right) limit switch positions (for tests)
        self.lost = False  # the port is gone (for tests)
        self.received: list[bytes] = []
        self._in, self._out, self._mutex = b"", b"", threading.Lock()

    def _open(self):
        if self.lost:
            raise ConnectionLost("Cannot open the simulated port: it is gone")

    def _close(self): pass

    def _where(self, m: dict) -> float:
        if m["held"] is not None:  # stopped by a limit switch: the target stays where it was
            return m["held"]
        travelled = (time.monotonic() - m["t0"]) * m["rate"]
        distance = abs(m["to"] - m["from"])
        here = m["to"] if travelled >= distance else m["from"] + travelled * (1 if m["to"] > m["from"] else -1)
        left, right = self.limits.get(m["n"], (float("-inf"), float("inf")))
        if not left <= here <= right:
            m["held"] = here = min(max(here, left), right)
        return here

    def _moving(self, m: dict) -> bool:
        return m["held"] is None and self._where(m) != m["to"]

    def _go(self, m: dict, target: float) -> None:
        rate = m["speed"] * CLOCK / (2 ** m["pulse_divisor"] * 2048 * 32)
        m.update({"from": self._where(m), "to": float(target), "t0": time.monotonic(), "rate": max(rate, 1.0), "held": None})

    def _answer(self, command: int, status: int, value: int = 0) -> None:
        body = struct.pack(">BBBBi", 2, self.address, status, command, value)  # 2: the host address, the module's default
        self._out += body + bytes([sum(body) & 0xFF])

    def _send(self, data: bytes) -> None:
        if self.lost:
            raise OSError("the simulated port is gone")
        with self._mutex:
            self._in += data
            while len(self._in) >= 9:
                frame, self._in = self._in[:9], self._in[9:]
                self.received.append(frame)
                self._handle(frame)

    def _handle(self, frame: bytes) -> None:
        address, command, type_, motor, value = struct.unpack(">BBBBi", frame[:8])
        if address != self.address:
            return  # another module's
        if sum(frame[:8]) & 0xFF != frame[8]:
            return self._answer(command, 1)
        if command == VERSION:
            if type_ == 0:  # the version as text: the host address and eight characters, no checksum
                self._out += bytes([2]) + f"{self.model}V147".encode()[:8]
                return
            return self._answer(command, 100, (int(self.model) << 16) | 0x0147)
        if command not in (MST, MVP, SAP, GAP, RFS, ROR, ROL):
            return self._answer(command, 2)
        if motor >= len(self.motors):
            return self._answer(command, 4)
        m = self.motors[motor]
        if command == MVP:
            if type_ not in (0, 1):
                return self._answer(command, 3)
            self._go(m, value if type_ == 0 else m["to"] + value)  # REL from the target (not used by the driver)
            m["homing"] = False
            return self._answer(command, 100, value)
        if command == MST:
            here = round(self._where(m))
            m.update({"from": here, "to": here, "homing": False, "held": None})
            return self._answer(command, 100)
        if command == RFS:
            if type_ == 0:
                self._go(m, 0)
                m["homing"] = True
                return self._answer(command, 100)
            if type_ == 1:
                here = round(self._where(m))
                m.update({"from": here, "to": here, "homing": False, "held": None})
                return self._answer(command, 100)
            if type_ == 2:
                return self._answer(command, 100, 1 if m["homing"] and self._moving(m) else 0)
            return self._answer(command, 3)
        if command in (ROR, ROL):
            m["speed"] = value or m["speed"]
            self._go(m, INT32[1] if command == ROR else INT32[0])
            return self._answer(command, 100)
        if command == GAP:
            here, moving = self._where(m), self._moving(m)
            left, right = self.limits.get(motor, (float("-inf"), float("inf")))
            values = {TARGET: round(m["to"]), ACTUAL: round(here), ACTUAL_SPEED: m["speed"] if moving else 0, MAX_SPEED: m["speed"],
                      TARGET_REACHED: int(not moving and round(here) == round(m["to"])), MICROSTEPS: m["microsteps"],
                      PULSE_DIVISOR: m["pulse_divisor"], RIGHT_LIMIT: int(m["held"] is not None and m["held"] >= right),
                      LEFT_LIMIT: int(m["held"] is not None and m["held"] <= left)}
            if type_ not in values:
                return self._answer(command, 3)
            return self._answer(command, 100, values[type_])
        if command == SAP:
            if type_ == MAX_SPEED:
                if not 0 <= value <= 2047:
                    return self._answer(command, 4)
                m["speed"] = value
            elif type_ == ACTUAL:
                m.update({"from": float(value), "to": float(value), "t0": time.monotonic(), "held": None})
            elif type_ == MICROSTEPS:
                if not 0 <= value <= 8:
                    return self._answer(command, 4)
                m["microsteps"] = value
            else:
                return self._answer(command, 3)
            return self._answer(command, 100, value)

    def _recv_some(self, timeout: float) -> bytes:
        end = time.monotonic() + timeout
        while True:
            if self.lost:
                raise OSError("the simulated port is gone")
            with self._mutex:
                if self._out:
                    data, self._out = self._out, b""
                    return data
            if time.monotonic() >= end:
                return b""
            time.sleep(0.002)


class TrinamicTmcm(Device):
    """Stepper motors on a Trinamic TMCM module (TMCL). Positions are microsteps, or micrometres / degrees with an axis' `scale`."""

    profiles = [Positioner]

    port: str = ""  # e.g. "COM5" or "/dev/ttyACM0"; not needed when simulating
    option_choices = {"port": "serial_ports"}  # the dialog for adding the device offers the serial ports
    baudrate = 9600  # the module's (global parameter 65); 9600 unless changed
    address = 1  # the module's serial address (global parameter 66); 1 unless changed
    # one entry per channel: {"axis": the motor number on the module (0, 1, ...), "type": "linear" or "rotation", "scale": microsteps
    # per mm (linear) or per degree (rotation); without a scale the positions are microsteps}. Empty: every axis of the module, in steps
    axes: list = []
    simulate = False  # no hardware: a fake TMCM-6110 that answers TMCL
    poll_seconds = 1.0  # how often the positions are read
    timeout_s = 1.0  # for a reply
    move_timeout_s = 600.0  # a move or a reference search that takes longer is stopped and fails
    min_interval_s = 0.01  # pause between two commands (pylablib waits 10 ms after each write on a TMCM-1110)

    state = {"simulated": False, "model": None, "firmware": None, "channels": []}

    # --- connection ---------------------------------------------------------------------------------
    def connect(self):
        if not 0 <= int(self.address) <= 255:
            raise ValueError(f"'address' is the module's address, 0 to 255, not {self.address}")
        line = dict(timeout=self.timeout_s, termination="", read_termination="", min_interval=self.min_interval_s)
        if self.simulate:
            if getattr(self, "_fake", None) is None:  # kept across a reconnect, as a module keeps its positions
                self._fake = _FakeModule(int(self.address), max([1 + int(a.get("axis", i)) for i, a in enumerate(self.axes) if isinstance(a, dict)] + [6]), **line)
            transport = self._fake
        else:
            if not self.port:
                raise ValueError("Set the option 'port' (e.g. COM5), or 'simulate' to run without hardware")
            transport = Serial(self.port, int(self.baudrate), **line)
        self._link = transport.open()
        self._late = False  # a reply may still come after a timeout: read away before the next command
        self.state["simulated"] = self.simulate
        model, firmware = self._version()
        self.state["model"] = f"TMCM-{model}" if model else None
        self.state["firmware"] = firmware
        count = int(model[0]) if model and model[:1] in ("1", "3", "6") else self._count_axes()  # TMCM-1xxx: one axis, 3xxx: three, 6xxx: six
        self._axes = self._parse_axes(count)
        channels = []
        for axis in self._axes:
            axis.microsteps = 2 ** self._ask(GAP, MICROSTEPS, axis.motor)
            axis.pulse_divisor = self._ask(GAP, PULSE_DIVISOR, axis.motor)
            position = axis.to_unit(self._ask(GAP, ACTUAL, axis.motor))
            channel = {"type": axis.kind, "unit": axis.unit, "target_position": position, "actual_position": position, "is_moving": False,
                       "status": "ok", "velocity": axis.to_unit(self._ask(GAP, MAX_SPEED, axis.motor) * axis.speed_factor()),
                       "is_referenced": False, "axis": axis.motor, "microsteps": axis.microsteps}
            if not axis.scale:
                channel.update(mode="step", modes=["step"])
            channels.append(channel)
        self.state["channels"] = channels
        self._locks = [threading.Lock() for _ in self._axes]  # one access of a channel at a time; channels move at the same time
        self._stops = [threading.Event() for _ in self._axes]
        self.log.info("%s (firmware %s) at address %d: %d axes, channels on %s", self.state["model"] or "TMCM module", firmware, self.address,
                      count, ", ".join(str(a.motor) for a in self._axes))

    def _parse_axes(self, count: int) -> list[_Axis]:
        entries = self.axes or [{"axis": i} for i in range(count)]
        axes = []
        for i, entry in enumerate(entries):
            if not isinstance(entry, dict) or set(entry) - {"axis", "type", "scale"}:
                raise ValueError(f"An entry of 'axes' is {{\"axis\": 0, \"type\": \"linear\" or \"rotation\", \"scale\": microsteps per mm or degree}}, not {entry}")
            motor, kind, scale = entry.get("axis", i), entry.get("type", "linear"), entry.get("scale") or 0
            if not isinstance(motor, int) or not 0 <= motor < count:
                raise ValueError(f"The module has axes 0 to {count - 1}, not {motor!r}")
            if kind not in KINDS:
                raise ValueError(f"An axis' type is \"linear\" or \"rotation\", not {kind!r}")
            if not isinstance(scale, (int, float)) or scale < 0:
                raise ValueError(f"An axis' scale is microsteps per mm or per degree, a positive number (or left out for steps), not {scale!r}")
            axes.append(_Axis(motor, kind, float(scale)))
        if len({a.motor for a in axes}) != len(axes):
            raise ValueError(f"Two entries of 'axes' name the same axis: {[a.motor for a in axes]}")
        return axes

    def close(self):
        link = getattr(self, "_link", None)
        if link is not None and link is not getattr(self, "_fake", None):
            link.close()

    # --- TMCL ----------------------------------------------------------------------------------------
    def _exchange(self, frame: bytes, size: int, what: str) -> bytes:
        t = self._link
        with t.lock:
            if self._late:
                self._late = False
                t.flush_input(wait=0.2)
            t.write_raw(frame)
            try:
                return t.read_bytes(size)
            except TransportTimeout:
                self._late = True
                raise TransportTimeout(f"No answer from the module at address {self.address} to {what} within {self.timeout_s:g} s") from None

    def _ask(self, command: int, type_: int, motor: int, value: int = 0) -> int:
        """Sends a command and returns the value of its reply; a status other than ok raises (a refusal is a ValueError)."""
        what = f"{NAMES.get(command, command)} {type_}, motor {motor}"
        frame = self._exchange(encode(self.address, command, type_, motor, value), 9, what)
        try:
            _, module, status, echoed, result = decode(frame)
        except TmclError:
            self._late = True  # out of step: read away whatever else comes
            raise
        if module != self.address or echoed != command:
            self._late = True
            raise TmclError(f"The reply to {what} came from address {module} for command {echoed}: the line is out of step")
        if status not in (100, 101):
            message = f"The module refused {what} (value {value}): status {status}, {STATUS.get(status, 'unknown')}"
            if status in REFUSED:
                raise ValueError(message)
            raise TmclError(message, status)
        return result

    def _version(self) -> tuple[str | None, str | None]:
        """The module's type and firmware from its version text ("6110V147": a TMCM-6110 with firmware 1.47)."""
        frame = self._exchange(encode(self.address, VERSION, 0, 0, 0), 9, "GetVersion")
        text = frame[1:].decode("ascii", "replace")
        model, _, version = text.partition("V")
        if not model.isdigit():
            self.log.warning("The module's version text %r is not of the form 1110V147", text)
            return None, text
        return model, f"{version[:-2]}.{version[-2:]}" if len(version) > 2 else version

    def _count_axes(self) -> int:
        """For a module whose type does not tell: the motors that answer (the module refuses a motor it does not have)."""
        count = 0
        while count < 6:
            try:
                self._ask(GAP, ACTUAL, count)
            except ValueError:
                break
            count += 1
        if count == 0:
            raise TmclError("The module answers but has no motor that answers")
        return count

    # --- moves ---------------------------------------------------------------------------------------
    def _channel(self, channel: int) -> tuple[dict, _Axis]:
        if not isinstance(channel, int) or isinstance(channel, bool) or not 0 <= channel < len(self._axes):
            raise ValueError(f"There is no channel {channel!r} (0 to {len(self._axes) - 1})")
        return self.state["channels"][channel], self._axes[channel]

    def _steps(self, channel: int, value: float) -> int:
        state, axis = self._channel(channel)
        steps = axis.to_steps(value)
        if not axis.scale and steps != int(steps):
            raise ValueError(f"Channel {channel} moves in whole microsteps, not {value}")
        steps = round(steps)
        if not INT32[0] <= steps <= INT32[1]:
            raise ValueError(f"Channel {channel}: {value:g} {axis.unit} is {steps} microsteps, beyond the module's range of 32 bits")
        return steps

    def _travel(self, channel: int, target: int, start, what: str) -> None:
        """Starts a move (`start()` sends it) and waits until the motor is at rest; a stop ends it with Stopped."""
        state, axis = self._channel(channel)
        with self._locks[channel]:  # a second move of the same channel waits for the first
            stop = self._stops[channel]
            stop.clear()
            state["is_moving"] = True
            try:
                start()
                self._wait(channel, target, stop, what)
                state["status"] = "ok"
            except InterruptedError:
                state["target_position"] = state["actual_position"]
                raise
            except (ConnectionLost, TransportTimeout, ValueError):
                raise  # the port is gone or the module silent (offline), or a refusal (the axis is fine)
            except TmclError as e:
                state["status"] = f"error: {e}"
                raise
            finally:
                state["is_moving"] = False

    def _wait(self, channel: int, target: int | None, stop: threading.Event, what: str) -> None:
        state, axis = self._channel(channel)
        end, still_since, stop_sent = time.monotonic() + self.move_timeout_s, None, False
        while True:
            if stop.is_set() and not stop_sent:  # also when the stop came before the move was sent
                self._ask(MST, 0, axis.motor)
                stop_sent = True
            position = self._ask(GAP, ACTUAL, axis.motor)
            speed = self._ask(GAP, ACTUAL_SPEED, axis.motor)
            state["actual_position"] = axis.to_unit(position)
            if stop_sent:
                if speed == 0:
                    raise Stopped(f"The {what} of channel {channel} was stopped")
            elif speed == 0:
                if target is None or position == target or self._ask(GAP, TARGET_REACHED, axis.motor):
                    return
                still_since = still_since or time.monotonic()
                if time.monotonic() - still_since > 0.3:  # at rest, not at its target: a limit switch (or the motor stalled)
                    state["target_position"] = state["actual_position"]
                    switches = [name for name, number in (("left", LEFT_LIMIT), ("right", RIGHT_LIMIT)) if self._ask(GAP, number, axis.motor)]
                    where = f"at the {' and '.join(switches)} limit switch" if switches else "without reaching its target (no limit switch is active)"
                    raise RuntimeError(f"Channel {channel} stopped {where}, at {state['actual_position']:g} {axis.unit}")
            else:
                still_since = None
            if time.monotonic() > end:
                self._ask(MST, 0, axis.motor)
                raise TimeoutError(f"The {what} of channel {channel} did not end within {self.move_timeout_s:g} s; stopped")
            time.sleep(0.02)

    @action
    def set_position(self, channel: int, position: float):
        """Moves a channel to a position (in its unit) and returns when the motor has arrived."""
        state, axis = self._channel(channel)
        steps = self._steps(channel, position)
        state["target_position"] = position
        self._travel(channel, steps, lambda: self._ask(MVP, 0, axis.motor, steps), "move")

    @action
    def move_by(self, channel: int, distance: float):
        """Moves a channel by a distance from its target (negative: backwards) and returns when it has arrived. It moves to the target plus
        the distance, so that repeated small moves do not drift."""
        state, _ = self._channel(channel)
        self.set_position(channel, state["target_position"] + distance)

    @action
    def stop(self, channel: int | None = None):
        """Stops the move of a channel (or of all) and returns when the motor is at rest; the interrupted move fails with InterruptedError,
        and the channel's target is where it stopped."""
        channels = list(range(len(self._axes))) if channel is None else [channel]
        for i in channels:
            self._channel(i)
        for i in channels:
            self._stops[i].set()
            self._ask(MST, 0, self._axes[i].motor)
        for i in channels:
            if self._locks[i].acquire(timeout=self.move_timeout_s):  # the move has ended and the state says where it is
                self._locks[i].release()

    @action
    def home(self, channel: int):
        """Runs the module's reference search on a channel (the mode stored in the module, axis parameter 193) and returns when it is done;
        `is_referenced` is then true."""
        state, axis = self._channel(channel)
        speed = self._ask(GAP, MAX_SPEED, axis.motor)
        try:
            with self._locks[channel]:
                stop = self._stops[channel]
                stop.clear()
                state["is_moving"] = True
                try:
                    self._ask(RFS, 0, axis.motor)
                    end = time.monotonic() + self.move_timeout_s
                    while self._ask(RFS, 2, axis.motor):  # not 0: the search goes on
                        state["actual_position"] = axis.to_unit(self._ask(GAP, ACTUAL, axis.motor))
                        if stop.is_set() or time.monotonic() > end:
                            self._ask(RFS, 1, axis.motor)
                            self._ask(MST, 0, axis.motor)
                            while self._ask(GAP, ACTUAL_SPEED, axis.motor):
                                time.sleep(0.02)
                            state["actual_position"] = state["target_position"] = axis.to_unit(self._ask(GAP, ACTUAL, axis.motor))
                            if stop.is_set():
                                raise Stopped(f"The reference search of channel {channel} was stopped")
                            raise TimeoutError(f"The reference search of channel {channel} did not end within {self.move_timeout_s:g} s; stopped")
                        time.sleep(0.05)
                    state["actual_position"] = state["target_position"] = axis.to_unit(self._ask(GAP, ACTUAL, axis.motor))
                    state["is_referenced"] = True
                    state["status"] = "ok"
                finally:
                    state["is_moving"] = False
        finally:
            # pylablib found on a TMCM-1110 that the search changes the velocity settings and sets them back afterwards: so does this driver
            self._ask(SAP, MAX_SPEED, axis.motor, speed)

    @action
    def set_velocity(self, channel: int, velocity: float):
        """The speed of the channel's moves, in its unit per second. The module takes 1 to 2047 of its own speed units; the value set is
        the nearest it has."""
        state, axis = self._channel(channel)
        factor = axis.speed_factor()
        internal = round(axis.to_steps(velocity) / factor)
        if not 1 <= internal <= 2047:
            low, high = axis.to_unit(factor), axis.to_unit(2047 * factor)
            raise ValueError(f"Channel {channel}'s velocity is {low:g} to {high:g} {axis.unit}/s (with the pulse divisor {axis.pulse_divisor}), not {velocity:g}")
        with self._locks[channel]:
            self._ask(SAP, MAX_SPEED, axis.motor, internal)
            state["velocity"] = axis.to_unit(self._ask(GAP, MAX_SPEED, axis.motor) * factor)

    # --- background ----------------------------------------------------------------------------------
    @action
    def update_positions(self):
        """Reads the positions of all channels that are not moving (a moving channel's move reads its own)."""
        for i, (state, axis) in enumerate(zip(self.state["channels"], self._axes)):
            if not self._locks[i].acquire(blocking=False):
                continue
            try:
                state["actual_position"] = axis.to_unit(self._ask(GAP, ACTUAL, axis.motor))
                state["is_moving"] = bool(self._ask(GAP, ACTUAL_SPEED, axis.motor))
                if state["status"] != "ok":
                    self.log.info("Channel %d answers again", i)
                state["status"] = "ok"
            except (TmclError, ValueError) as e:  # the module answered, but not with a position: this channel's problem
                if state["status"] == "ok":  # said once, not at every poll
                    self.log.warning("Channel %d: could not read the position: %s", i, e)
                state["status"] = f"error: {e}"
            finally:
                self._locks[i].release()

    def run(self):
        while self.running:
            self.update_positions()  # a lost port or a silent module raises here: the device goes offline and reconnects
            if self.sleep(self.poll_seconds):
                break
