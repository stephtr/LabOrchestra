# /// script
# requires-python = ">=3.11"
# dependencies = ["pyserial"]
# ///
# title: Standa 8SMC4 / 8SMC5 stepper motor controller
# maker: Standa
# category: motion
"""One axis per controller; USB, without libximc.

One stage on a Standa 8SMC4-USB or 8SMC5-USB controller (one axis per controller: for an XY stage add two devices, each with its
own port). The driver speaks Standa's XIMC protocol itself; Standa's libximc is not needed. A command is four ASCII letters
(`gpos`, `move`, ...), followed for commands with data by the data (little endian, with reserved bytes) and a CRC-16 of the data
(the Modbus CRC: polynomial 0xA001 reflected, start 0xFFFF; sent low byte first). A reply repeats the four letters, then data and
CRC; a refusal is `errc` (unknown command), `errd` (the CRC did not match) or `errv` (a value out of range, which the controller
replaced by one it takes). After an error or a timeout the driver puts the line back in step as the protocol says: it sends zero
bytes until the controller answers with one.

**Connection:** the controller is a virtual COM port (USB CDC: no driver on Linux and macOS; on Windows 10 and later none either,
older Windows need Standa's .inf from XILab). 115200 baud, 8 data bits, no parity, 2 stop bits, as the protocol requires. Set
`port`. XILab or another program must not have the port open at the same time.

**Positions** are full steps of the motor as a float: the controller counts full steps and a microstep part (`Position`,
`uPosition`; 1/256 step at most), and 12.5 is half a step past 12. They do not change when the microstep mode is changed, and
are what Standa's stage data sheets give (e.g. "full step 2.5 um"). The unit is "steps" (the Positioner profile's step mode). With
`scale` (full steps per mm for `stage_type` "linear", per degree for "rotation") they are micrometres or degrees. A DC motor
(the controller drives those too) counts whole steps of its encoder or its motor.

* `set_position` and `move_by` (to the target plus a distance, so the target never drifts) return when the move has ended, as the
  controller says (`gets`: the move command is no longer running). A move that ended with an error (a limit switch, an alarm)
  fails and says why.
* `stop` (`sstp`, a soft stop with the deceleration set) ends a move; the interrupted call fails with InterruptedError and the
  state says where the stage stopped.
* `home` runs the controller's homing (`home`) with the settings stored in it (set them with XILab); `is_referenced` comes from
  the controller (its "homed" flag). `set_zero` (`zero`) makes the present place 0 (nothing moves).
* `set_velocity` sets the speed of moves (`gmov`/`smov`, the other move settings kept), in the unit of the positions per second.
* Every `poll_seconds` the status is read; a controller that has gone (the cable) makes the device offline, and it reconnects by
  itself. An alarm, overheating or a power problem is the channel's status.
* `simulate = True` puts a fake controller behind the driver that answers the protocol byte for byte (CRC, error replies, the
  resynchronisation; moves take time), so the same code runs as with the hardware.

Written from Standa's "Communication protocol specification" of the 8SMC4/8SMC5-USB (doc.xisupport.com, commands, byte layouts,
flags, the CRC and its example), with ideas from pylablib's `Standa.base` (Alexey Shkarin) for what works on a controller; no code
taken. Untested on hardware."""

import struct
import threading
import time

from laborchestra import Device, action
from laborchestra.profiles import Positioner
from laborchestra.transport import ConnectionLost, Serial, Transport, TransportTimeout

# Lengths of whole messages (command or answer, with the four letters and the CRC); every other one is four bytes, the letters only.
REQUEST = {"move": 18, "movr": 18, "smov": 30, "spos": 26}
ANSWER = {"gets": 54, "gpos": 26, "gmov": 30, "geng": 34, "gent": 14, "geti": 36, "gser": 10}
ERRORS = {"errc": "unknown command", "errd": "the controller's CRC check failed", "errv": "a value out of range (the controller used one it takes)"}
STATUS_FORMAT = "<BBBBBihqihhhhhhIIB"  # gets: MoveSts MvCmdSts PWRSts EncSts WindSts CurPosition uCurPosition EncPosition CurSpeed uCurSpeed Ipwr Upwr Iusb Uusb CurT Flags GPIOFlags CmdBufFreeSpace
MOVE_FORMAT = "<IBHHIBB"  # gmov/smov: Speed uSpeed Accel Decel AntiplaySpeed uAntiplaySpeed MoveFlags
ENGINE_FORMAT = "<HHIBHhBH"  # geng: NomVoltage NomCurrent NomSpeed uNomSpeed EngineFlags Antiplay MicrostepMode StepsPerRev
MVCMD_RUNNING, MVCMD_ERROR = 0x80, 0x40
STATE_IS_HOMED = 0x20
FAULTS = {0x40: "alarm", 0x80: "position control error (CTP)", 0x100: "power stage overheated", 0x200: "controller overheated",
          0x400: "power supply voltage too high", 0x800: "power supply current too high", 0x10000: "power supply voltage too low",
          0x20000: "H-bridge fault", 0x100000: "winding resistance mismatch", 0x200000: "encoder fault", 0x800000: "motor does not respond",
          0x1000000: "alarm from the external input"}
RIGHT_EDGE, LEFT_EDGE = 0x1, 0x2  # GPIOFlags: at the limit switch
ENGINE_STEPPER = 3
MAX_SPEED = 100000  # steps per second, the protocol's limit of Speed
INT32 = (-(1 << 31), (1 << 31) - 1)


class XimcError(RuntimeError):
    """The controller refused a command, or its answer could not be read."""


def crc16(data: bytes) -> int:
    """The CRC of a message's data: CRC-16 with the reflected polynomial 0xA001, starting at 0xFFFF (as Modbus)."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def encode(command: str, data: bytes = b"") -> bytes:
    """A command: its four letters, and for one with data the data and its CRC (low byte first)."""
    if len(command) != 4:
        raise ValueError(f"A command has four letters, not {command!r}")
    return command.encode("ascii") + (data + struct.pack("<H", crc16(data)) if data else b"")


def pack(fmt: str, size: int, *values) -> bytes:
    """Data of `size` bytes: the values, then reserved bytes (zero)."""
    data = struct.pack(fmt, *values)
    return data + bytes(size - len(data))


def split_steps(counts: int, microsteps: int) -> tuple[int, int]:
    """Microsteps -> (full steps, microstep part), both with the sign of the whole (as pylablib does on a controller)."""
    sign = -1 if counts < 0 else 1
    steps, micro = divmod(abs(counts), microsteps)
    return sign * steps, sign * micro


class Stopped(InterruptedError):
    """A move that `stop` ended."""


class _FakeController(Transport):
    """An 8SMC5-USB that is not there, for `simulate`: it takes the bytes of the protocol (zero bytes answered with a zero, the CRC
    checked, `errc`/`errd`/`errv`), and a stepper motor (1/256 microsteps, 200 steps per revolution) moves at the speed set, so a
    move takes time and can be stopped. Its home switch is at -1000 steps; homing does not reset the count."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.counts = 0.0  # microsteps
        self.speed, self.u_speed, self.accel, self.decel = 2000, 0, 1000, 1000
        self.microstep_mode, self.steps_per_rev = 9, 200
        self.home_at = -1000 * 256
        self._move = None  # (start time, from, to, microsteps per second, command code)
        self.last_command, self.error, self.homed = 0, False, False
        self.lost = False  # the cable is pulled (for tests)
        self.corrupt_next = False  # the next answer arrives with a wrong CRC (for tests)
        self.received: list[bytes] = []
        self._in, self._out, self._mutex = b"", b"", threading.Lock()

    @property
    def micro(self) -> int:
        return 1 << (self.microstep_mode - 1)

    def _open(self):
        if self.lost:
            raise ConnectionLost("Cannot open the simulated port: it is gone")

    def _close(self): pass

    def _where(self) -> float:
        if self._move is None:
            return self.counts
        t0, start, target, rate, _ = self._move
        travelled = (time.monotonic() - t0) * rate
        if travelled >= abs(target - start):
            self.counts, self._move = target, None
            if self.last_command == 6:
                self.homed = True
            return target
        return start + travelled * (1 if target > start else -1)

    def _go(self, target: float, code: int) -> None:
        here = self._where()
        self._move = (time.monotonic(), here, float(target), (self.speed * self.micro + self.u_speed) or 1, code)
        self.last_command, self.error = code, False

    def _halt(self, code: int) -> None:
        self.counts, self._move = round(self._where()), None
        self.last_command = code

    def _reply(self, command: str, data: bytes = b"") -> None:
        if data and self.corrupt_next:
            self.corrupt_next = False
            self._out += command.encode() + data + struct.pack("<H", crc16(data) ^ 0x5555)
            return
        self._out += encode(command, data)

    def _send(self, data: bytes) -> None:
        if self.lost:
            raise OSError("the simulated port is gone")
        with self._mutex:
            self._in += data
            while self._in:
                if self._in[0] == 0:  # a zero byte where a command would start: the answer to a resynchronisation
                    self._in = self._in[1:]
                    self._out += b"\x00"
                    continue
                if len(self._in) < 4:
                    return
                command = self._in[:4].decode("ascii", "replace")
                size = REQUEST.get(command, 4)
                if len(self._in) < size:
                    return
                message, self._in = self._in[:size], self._in[size:]
                self.received.append(message)
                body = message[4:-2]
                if size > 4 and struct.unpack("<H", message[-2:])[0] != crc16(body):
                    self._out += b"errd"
                    continue
                self._handle(command, body)

    def _handle(self, command: str, body: bytes) -> None:
        here = self._where()
        micro = self.micro
        if command in ("move", "movr"):
            steps, part = struct.unpack("<ih", body[:6])
            counts = steps * micro + part
            self._go(counts if command == "move" else here + counts, 1 if command == "move" else 2)
            return self._reply(command)
        if command in ("stop", "sstp"):
            self._halt(5 if command == "stop" else 8)
            return self._reply(command)
        if command == "home":
            self._go(self.home_at, 6)
            self.homed = False
            return self._reply(command)
        if command == "zero":
            self._halt(self.last_command)
            self.counts = 0.0
            return self._reply(command)
        if command == "gpos":
            steps, part = split_steps(round(here), micro)
            return self._reply(command, pack("<ihq", 20, steps, part, 0))
        if command == "gets":
            moving = self._move is not None
            steps, part = split_steps(round(here), micro)
            speed = self._move[3] if moving else 0
            flags = 0x10 | (STATE_IS_HOMED if self.homed else 0)
            command_state = self.last_command | (MVCMD_RUNNING if moving else 0) | (MVCMD_ERROR if self.error else 0)
            return self._reply(command, pack(STATUS_FORMAT, 48, int(moving), command_state, 3, 0, 0x33, steps, part, 0, int(speed // micro), int(speed % micro),
                                             500, 1200, 0, 500, 300, flags, 0, 4))
        if command == "gmov":
            return self._reply(command, pack(MOVE_FORMAT, 24, self.speed, self.u_speed, self.accel, self.decel, 0, 0, 0))
        if command == "smov":
            speed, u_speed, accel, decel = struct.unpack("<IBHH", body[:9])
            if speed > MAX_SPEED or not accel or not decel:
                self.speed = min(speed, MAX_SPEED)
                self._out += b"errv"
                return
            self.speed, self.u_speed, self.accel, self.decel = speed, u_speed, accel, decel
            return self._reply(command)
        if command == "geng":
            return self._reply(command, pack(ENGINE_FORMAT, 28, 500, 600, 1000, 0, 0, 0, self.microstep_mode, self.steps_per_rev))
        if command == "gent":
            return self._reply(command, pack("<BB", 8, ENGINE_STEPPER, 2))
        if command == "geti":
            return self._reply(command, pack("<4s2s8sBBH", 30, b"XIMC", b"S5", b"8SMC5-US", 2, 3, 1))
        if command == "gser":
            return self._reply(command, struct.pack("<I", 12345))
        self._out += b"errc"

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


class Standa8smc(Device):
    """A stage on a Standa 8SMC4/8SMC5-USB controller. Positions are full steps (a float), or micrometres / degrees with `scale`."""

    profiles = [Positioner]

    port: str = ""  # e.g. "COM4" or "/dev/ttyACM0"; not needed when simulating
    option_choices = {"port": "serial_ports"}  # the dialog for adding the device offers the serial ports
    stage_type = "linear"  # "linear" or "rotation"
    scale = 0.0  # full steps per mm (linear) or per degree (rotation), from the stage's data sheet; 0: positions in steps
    simulate = False  # no hardware: a fake controller that answers the protocol
    poll_seconds = 0.5  # how often the status is read
    timeout_s = 1.0  # for an answer
    move_timeout_s = 600.0  # a move or homing that takes longer is stopped and fails

    state = {"simulated": False, "model": None, "serial_number": None, "microsteps": None, "steps_per_revolution": None, "channels": []}

    # --- connection ---------------------------------------------------------------------------------
    def connect(self):
        if self.stage_type not in ("linear", "rotation"):
            raise ValueError(f"'stage_type' is \"linear\" or \"rotation\", not {self.stage_type!r}")
        if not isinstance(self.scale, (int, float)) or self.scale < 0:
            raise ValueError(f"'scale' is full steps per mm or per degree, a positive number (0 for steps), not {self.scale!r}")
        line = dict(timeout=self.timeout_s, termination="", read_termination="")
        if self.simulate:
            if getattr(self, "_fake", None) is None:  # kept across a reconnect, as a controller keeps its position
                self._fake = _FakeController(**line)
            transport = self._fake
        else:
            if not self.port:
                raise ValueError("Set the option 'port' (e.g. COM4), or 'simulate' to run without hardware")
            transport = Serial(self.port, 115200, bytesize=8, parity="N", stopbits=2, **line)
        self._link = transport.open()
        self._late = False  # out of step (a timeout, an error answer): resynchronise before the next command
        self._resync()  # whatever an earlier session left half sent
        self.state["simulated"] = self.simulate
        manufacturer, _, product, major, minor, release = struct.unpack("<4s2s8sBBH", self._ask("geti")[:18])
        self.state["model"] = product.rstrip(b"\x00").decode("ascii", "replace") or None
        self.state["serial_number"] = struct.unpack("<I", self._ask("gser")[:4])[0]
        engine = self._ask("gent")[0]
        settings = struct.unpack(ENGINE_FORMAT, self._ask("geng")[:struct.calcsize(ENGINE_FORMAT)])
        mode, self.state["steps_per_revolution"] = settings[6], settings[7]
        self._micro = (1 << (mode - 1)) if engine == ENGINE_STEPPER and mode > 0 else 1  # microsteps per step; a DC motor has none
        self.state["microsteps"] = self._micro
        self._channel_lock = threading.Lock()  # one move at a time
        self._stopping = threading.Event()
        position = self._to_unit(self._status()["counts"])
        channel = {"type": self.stage_type, "unit": self._unit, "target_position": position, "actual_position": position, "is_moving": False,
                   "status": "ok", "velocity": self._read_velocity(), "is_referenced": False}
        if not self.scale:
            channel.update(mode="step", modes=["step"])
        self.state["channels"] = [channel]
        self._apply_status(self._status())
        self.log.info("%s, serial number %s, hardware %d.%d.%d, %d microsteps per step", self.state["model"], self.state["serial_number"], major, minor, release, self._micro)

    def close(self):
        link = getattr(self, "_link", None)
        if link is not None and link is not getattr(self, "_fake", None):
            link.close()

    # --- the protocol ---------------------------------------------------------------------------------
    def _resync(self) -> None:
        """Puts the line back in step: zero bytes until the controller answers one (the protocol's procedure: 64 zeros, read up to the
        first zero, at most four times), then whatever else it sent is dropped."""
        t = self._link
        with t.lock:
            for _ in range(4):
                t.write_raw(bytes(64))
                end = time.monotonic() + self.timeout_s
                while time.monotonic() < end:
                    try:
                        if t.read_bytes(1, max(end - time.monotonic(), 0.001)) == b"\x00":
                            t.flush_input(wait=0.05)
                            self._late = False
                            return
                    except TransportTimeout:
                        break
            raise ConnectionLost("The controller does not answer, not even to a resynchronisation")

    def _ask(self, command: str, data: bytes = b"") -> bytes:
        """Sends a command and returns the data of its answer (b"" for an answer of the letters alone)."""
        t = self._link
        with t.lock:
            if self._late:
                self._resync()
            t.write_raw(encode(command, data))
            try:
                head = t.read_bytes(4)
                for _ in range(250):  # zeros of a resynchronisation that came late
                    if head[0] != 0:
                        break
                    head = head[1:] + t.read_bytes(1)
                code = head.decode("ascii", "replace")
                if code == "errv":
                    raise ValueError(f"The controller answered '{command}' with errv: {ERRORS['errv']}")
                if code in ERRORS:
                    self._late = True
                    raise XimcError(f"The controller answered '{command}' with {code}: {ERRORS[code]}")
                if code != command:
                    self._late = True
                    raise XimcError(f"The answer to '{command}' was '{code}': the line is out of step")
                size = ANSWER.get(command, 4) - 4
                if not size:
                    return b""
                rest = t.read_bytes(size)
            except TransportTimeout:
                self._late = True
                raise TransportTimeout(f"No answer from the controller to '{command}' within {self.timeout_s:g} s") from None
            body, crc = rest[:-2], struct.unpack("<H", rest[-2:])[0]
            if crc != crc16(body):
                self._late = True
                raise XimcError(f"The answer to '{command}' has a wrong CRC (0x{crc:04X}, computed 0x{crc16(body):04X})")
            return body

    # --- conversions -----------------------------------------------------------------------------------
    @property
    def _unit(self) -> str:
        return "steps" if not self.scale else ("um" if self.stage_type == "linear" else "deg")

    def _to_unit(self, counts: float) -> float:
        steps = counts / self._micro
        if not self.scale:
            return round(steps, 6)
        return round(steps / self.scale * (1000.0 if self.stage_type == "linear" else 1.0), 6)

    def _to_counts(self, value: float) -> int:
        steps = value / (1000.0 if self.stage_type == "linear" else 1.0) * self.scale if self.scale else value
        counts = round(steps * self._micro)
        if not INT32[0] <= counts // self._micro <= INT32[1]:
            raise ValueError(f"{value:g} {self._unit} is beyond the controller's range of 32-bit steps")
        return counts

    def _status(self) -> dict:
        s = struct.unpack(STATUS_FORMAT, self._ask("gets")[:struct.calcsize(STATUS_FORMAT)])
        return {"moving": s[0] & 1, "command": s[1], "counts": s[5] * self._micro + s[6], "flags": s[15], "gpio": s[16]}

    def _apply_status(self, status: dict) -> None:
        channel = self.state["channels"][0]
        channel["actual_position"] = self._to_unit(status["counts"])
        channel["is_referenced"] = bool(status["flags"] & STATE_IS_HOMED)
        faults = [text for bit, text in FAULTS.items() if status["flags"] & bit]
        new = f"error: {', '.join(faults)}" if faults else "ok"
        if new != channel["status"]:
            if faults:
                self.log.warning("The controller reports %s", ", ".join(faults))
            else:
                self.log.info("The stage is ok again")
        channel["status"] = new

    def _read_velocity(self) -> float:
        speed, u_speed = struct.unpack("<IB", self._ask("gmov")[:5])
        return self._to_unit(speed * self._micro + u_speed)

    # --- moves ---------------------------------------------------------------------------------------
    def _check_channel(self, channel: int) -> dict:
        if channel != 0 or isinstance(channel, bool):
            raise ValueError(f"There is no channel {channel!r}: a controller has one stage, channel 0")
        return self.state["channels"][0]

    def _travel(self, command: str, data: bytes, what: str) -> None:
        """Sends a move (or homing) and waits until the controller says it has ended."""
        channel = self.state["channels"][0]
        with self._channel_lock:  # a second move waits for the first
            self._stopping.clear()
            channel["is_moving"] = True
            try:
                self._ask(command, data)
                end, stop_sent = time.monotonic() + self.move_timeout_s, False
                while True:
                    if self._stopping.is_set() and not stop_sent:  # also when the stop came before the move was sent
                        self._ask("sstp")
                        stop_sent = True
                    status = self._status()
                    self._apply_status(status)
                    if not status["command"] & MVCMD_RUNNING:
                        break
                    if time.monotonic() > end:
                        self._ask("sstp")
                        raise TimeoutError(f"The {what} did not end within {self.move_timeout_s:g} s; stopped")
                    time.sleep(0.02)
                if stop_sent:
                    raise Stopped(f"The {what} was stopped")
                if status["command"] & MVCMD_ERROR:
                    edges = [name for bit, name in ((LEFT_EDGE, "left"), (RIGHT_EDGE, "right")) if status["gpio"] & bit]
                    why = f"at the {' and '.join(edges)} limit switch" if edges else (channel["status"] if channel["status"] != "ok" else "with an error")
                    raise RuntimeError(f"The {what} ended {why}, at {channel['actual_position']:g} {self._unit}")
            except XimcError as e:  # the answers could not be read: where the stage is, is not known for sure
                channel["status"] = f"error: {e}"
                raise
            except (InterruptedError, RuntimeError, TimeoutError):
                channel["target_position"] = channel["actual_position"]
                raise
            finally:
                channel["is_moving"] = False

    @action
    def set_position(self, channel: int, position: float):
        """Moves to a position (in the channel's unit) and returns when the move has ended. Positions are rounded to a microstep."""
        state = self._check_channel(channel)
        counts = self._to_counts(position)
        state["target_position"] = position
        self._travel("move", pack("<ih", 12, *split_steps(counts, self._micro)), "move")

    @action
    def move_by(self, channel: int, distance: float):
        """Moves by a distance from the target (negative: backwards) and returns when the move has ended. It moves to the target plus the
        distance, so that repeated small moves do not drift."""
        state = self._check_channel(channel)
        self.set_position(channel, state["target_position"] + distance)

    @action
    def stop(self, channel: int | None = None):
        """Stops a move (a soft stop, with the deceleration set) and returns when the stage is at rest; the interrupted move fails with
        InterruptedError, and the target is where it stopped."""
        if channel is not None:
            self._check_channel(channel)
        self._stopping.set()
        self._ask("sstp")
        if self._channel_lock.acquire(timeout=self.move_timeout_s):  # the move has ended and the state says where
            self._channel_lock.release()

    @action
    def home(self, channel: int):
        """Runs the controller's homing (its stored settings) and returns when it has ended; `is_referenced` then says whether it found home."""
        state = self._check_channel(channel)
        self._travel("home", b"", "homing")
        state["target_position"] = state["actual_position"]

    @action
    def set_zero(self, channel: int):
        """From now on the present place is position 0 (nothing moves)."""
        state = self._check_channel(channel)
        with self._channel_lock:
            self._ask("zero")
            self._apply_status(self._status())
            state["target_position"] = state["actual_position"]

    @action
    def set_velocity(self, channel: int, velocity: float):
        """The speed of moves, in the channel's unit per second (the controller takes up to 100000 steps per second)."""
        state = self._check_channel(channel)
        counts = abs(self._to_counts(velocity))
        if not 0 < counts <= MAX_SPEED * self._micro:
            raise ValueError(f"The velocity is above 0 and at most {self._to_unit(MAX_SPEED * self._micro):g} {self._unit}/s (100000 steps/s), not {velocity:g}")
        with self._channel_lock:
            current = struct.unpack(MOVE_FORMAT, self._ask("gmov")[:struct.calcsize(MOVE_FORMAT)])
            self._ask("smov", pack(MOVE_FORMAT, 24, counts // self._micro, counts % self._micro, *current[2:]))
            state["velocity"] = self._read_velocity()

    # --- background ----------------------------------------------------------------------------------
    @action
    def update_status(self):
        """Reads the position and the controller's flags (a move in progress reads its own)."""
        if not self._channel_lock.acquire(blocking=False):
            return
        channel = self.state["channels"][0]
        try:
            status = self._status()
            self._apply_status(status)
            channel["is_moving"] = bool(status["command"] & MVCMD_RUNNING)
        except XimcError as e:  # an answer that could not be read (the line is put back in step before the next one)
            if channel["status"] == "ok":  # said once, not at every poll
                self.log.warning("Could not read the controller's status: %s", e)
            channel["status"] = f"error: {e}"
        finally:
            self._channel_lock.release()

    def run(self):
        while self.running:
            self.update_status()  # a lost port or a silent controller raises here: the device goes offline and reconnects
            if self.sleep(self.poll_seconds):
                break
