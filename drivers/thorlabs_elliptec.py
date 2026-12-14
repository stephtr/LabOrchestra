# /// script
# requires-python = ">=3.11"
# dependencies = ["pyserial"]
# ///
# title: Thorlabs Elliptec stages
# maker: Thorlabs
# category: motion
"""Rotation mounts, linear stages, sliders and the iris (ELLx), several on one serial bus.

Thorlabs Elliptec stages (ELLx: rotation mounts and stages, linear stages, sliders, the iris) on one serial bus, each at its
address (0 to F). The driver speaks Thorlabs' ELLx protocol itself: a command is the address, two letters and hexadecimal data; a
reply is the address, two capital letters and data, ending with CR LF.

At the start every stage is asked who it is (`in`): its model, serial number, travel and pulses per unit. A channel's `type`
("rotation", "linear", "slider", "iris") may be left out and is then taken from the model; a type that does not fit the model is
an error that names both. Positions are degrees (rotation), micrometres (linear, and the aperture's diameter of the iris: 1000 to
11500, as the ELL15 counts 1000 per mm from 0) or the slot number, counted from 1 (slider: a channel of type "discrete" in the
Positioner profile).

The bus is slow, times out when it is asked too often, and times out now and then even when it is not. That is why the
positions are read only every `poll_s` (20 s), why there is a pause of `min_interval_s` between two accesses (a move sent too
soon after another can go to 0 instead), and why every access is tried `attempts` times before it counts as failed (absolute moves
and reads are safe to repeat; a relative move is not, and is tried once). A reply that comes after its timeout is thrown away
before the next command. The reply to a move says where the stage is, so after a move the actual position is known without asking
the bus again. A stage that answers with an error status (value out of range, motor error, ...) says so to the caller, and the
status is cleared, as the stage wants.

Channels move at the same time: a move holds the bus only while its command is sent, and the line that reports its end is handed
to it by whoever reads the bus next. `stop` sends `st` to a moving stage; the interrupted call fails with InterruptedError and
the state says where the stage stopped. (Whether every model stops on `st` is not known: one that answers "command not supported"
finishes its move, and `stop` says so.)

Written from Thorlabs' ELLx protocol manual, with what three open-source drivers learned on hardware: `elliptec` (David Roesel), which
this driver used before, `thorlabs-elliptec` (Patrick Tapping) and pylablib's `Thorlabs.elliptec` (Alexey Shkarin); no code of them
is in this file."""

import contextlib
import threading
import time

from laborchestra import Device, action
from laborchestra.profiles import Positioner
from laborchestra.transport import ConnectionLost, Serial, Transport, TransportTimeout

KINDS = ("rotation", "linear", "slider", "iris")
UNIT = {"rotation": "deg", "linear": "um", "slider": "slot", "iris": "um"}  # what the state has (the Positioner profile)
STATE_TYPE = {"rotation": "rotation", "linear": "linear", "slider": "discrete", "iris": "linear"}
# The kind of each model whose kind is known; another model works when the channel says its type.
MODELS = {6: "slider", 9: "slider", 7: "linear", 10: "linear", 17: "linear", 20: "linear", 8: "rotation", 14: "rotation",
          18: "rotation", 21: "rotation", 15: "iris"}
SLOTS = {6: [0, 31], 9: [0, 32, 64, 96]}  # the positions of the slots of these sliders, in pulses; other sliders: their jog step apart
STATUS = {0: "ok", 1: "communication timeout", 2: "mechanical timeout", 3: "command not supported", 4: "value out of range",
          5: "module isolated", 6: "module out of isolation", 7: "initialisation error", 8: "thermal error", 9: "busy",
          10: "sensor error", 11: "motor error", 12: "out of range", 13: "over current"}
IRIS_UM = (1000.0, 11500.0)  # the ELL15's aperture: Ø1.0 to 11.5 mm, 1000 counts per mm (its user guide); it cannot be driven beyond
TRY_AGAIN = {1, 9}  # statuses worth another attempt
REFUSED = {3, 4, 12}  # the value or the command does not suit the stage: a ValueError for the caller


class ElliptecError(RuntimeError):
    """The stage answered with an error status."""

    def __init__(self, address: str, command: str, code: int):
        self.code = code
        super().__init__(f"The stage at address {address} answered '{command}' with status {code}: {STATUS.get(code, 'unknown')}")


def hex32(value: int) -> str:
    """A position or a distance in pulses as the eight hexadecimal digits of a 32-bit two's complement."""
    return f"{int(value) & 0xFFFFFFFF:08X}"


def signed32(text: str) -> int:
    value = int(text, 16)
    return value - (1 << 32) if value >= 1 << 31 else value


def parse_info(data: str) -> dict:
    """The reply to `in` after the address and `IN`: model, serial number, year, firmware, thread and hardware, travel, pulses per unit."""
    if len(data) < 30:
        raise ValueError(f"The stage's information is too short: {data!r}")
    hardware = int(data[16:18], 16)
    return {"model": int(data[0:2], 16), "serial_number": data[2:10], "year": int(data[10:14]), "firmware": int(data[14:16], 16),
            "thread": "imperial" if hardware & 0x80 else "metric", "hardware": hardware & 0x7F, "travel": int(data[18:22], 16),
            "pulses": int(data[22:30], 16)}


class _Move:
    """A move in progress on the bus: the line that ends it, once it came."""

    def __init__(self, command: str):
        self.command, self.reply, self.done = command, ("GS", "00"), threading.Event()
        self.stopped = False  # `st` was sent
        self.cannot_stop = False  # the stage answered `st` with "command not supported" and goes on


class _Bus:
    """The serial bus. A question holds it until its answer came; a move holds it only while its command is sent, so stages move at
    the same time. Whoever reads the bus hands a line that ends a move (its position, or a status) to that move. `retry(what,
    access, attempts)` is the device's way of trying an access again."""

    def __init__(self, transport: Transport, retry):
        self.t, self.retry = transport, retry
        self._late = False  # an access timed out or a move was stopped: a reply may still come
        self._moves: dict[str, _Move] = {}
        self._mutex = threading.Lock()
        self._wanted = 0  # commands waiting for the bus: a waiting move lets them have it first

    @contextlib.contextmanager
    def _hold(self):
        """The bus for a command. A move that waits for its end takes the bus again and again to read it; a lock has no turn order,
        so without this a command (another move, a stop) could wait for the whole move."""
        with self._mutex:
            self._wanted += 1
        try:
            self.t.lock.acquire()
        finally:
            with self._mutex:
                self._wanted -= 1
        try:
            yield
        finally:
            self.t.lock.release()

    def _deliver(self, line: str) -> tuple[str, str, str] | None:
        """(address, code, data) of a line; None for noise and for a line that ended a move (it went to the move)."""
        if len(line) < 3:
            return None
        address, code, payload = line[0].upper(), line[1:3].upper(), line[3:].strip()
        with self._mutex:
            move = self._moves.get(address)
            if move is None or code not in ("PO", "GS") or (code == "GS" and payload.upper() == "09"):  # busy: the move goes on
                return address, code, payload
            if move.stopped and code == "GS" and int(payload or "0", 16) == 3:
                move.cannot_stop = True  # the answer to `st`, not the end of the move
                return None
            del self._moves[address]
        move.reply = (code, payload)
        move.done.set()
        return None

    def _catch_up(self) -> None:
        """After a timeout or a stop a reply may still come: read the bus until it is quiet for 0.3 s (1 s at most), so that the
        reply is not taken for the answer to the next command; a move in progress gets its line."""
        if not self._late:
            return
        self._late = False
        end = time.monotonic() + 1.0
        while time.monotonic() < end:
            try:
                self._deliver(self.t.read(0.3))
            except TransportTimeout:
                return

    def ask(self, address: str, command: str, data: str = "", expect: tuple[str, ...] = (), timeout: float | None = None) -> tuple[str, str]:
        """Sends `<address><command><data>` and returns (code, data) of the reply from that stage whose code is in `expect` or "GS"
        (a status). Lines of other stages and messages a stage sends by itself are read past (or handed to their move)."""
        t = self.t
        wait = t.timeout if timeout is None else timeout
        with self._hold():
            self._catch_up()
            t.write(f"{address}{command}{data}")
            end = time.monotonic() + wait
            try:
                while True:
                    parsed = self._deliver(t.read(max(end - time.monotonic(), 0.001)))
                    if parsed and parsed[0] == address and (parsed[1] == "GS" or parsed[1] in expect):
                        return parsed[1], parsed[2]
            except TransportTimeout:
                self._late = True
                raise TransportTimeout(f"No answer from the stage at address {address} to '{command}' within {wait:g} s") from None

    def move(self, address: str, command: str, data: str, timeout: float, stop: threading.Event) -> _Move:
        """Sends a move and returns when the stage reports its end (or `timeout` passed: TransportTimeout). While it waits it reads
        the bus whenever nobody else does; `stop` set before the command went out is an InterruptedError."""
        t, move = self.t, _Move(command)
        try:
            with self._hold():
                self._catch_up()
                if stop.is_set():
                    raise InterruptedError(f"The move of the stage at address {address} was stopped before it started")
                with self._mutex:
                    self._moves[address] = move
                t.write(f"{address}{command}{data}")
            end = time.monotonic() + timeout
            while not move.done.is_set():
                left = end - time.monotonic()
                if left <= 0:
                    self._late = True
                    raise TransportTimeout(f"The stage at address {address} did not report the end of '{command}' within {timeout:g} s")
                if self._wanted:  # a command waits for the bus: it goes first
                    time.sleep(0.002)
                    continue
                if t.lock.acquire(timeout=min(left, 0.05)):
                    try:
                        if not move.done.is_set():
                            self._deliver(t.read(min(left, 0.05)))
                    except TransportTimeout:
                        pass
                    finally:
                        t.lock.release()
            return move
        finally:
            with self._mutex:
                if self._moves.get(address) is move:
                    del self._moves[address]

    def stop(self, address: str) -> None:
        """Sends `st` to a stage whose move is in progress (nothing else: `st` to a stage at rest would leave a stray reply)."""
        with self._mutex:
            move = self._moves.get(address)
            if move is None:
                return
            move.stopped = True
        with self._hold():
            self.t.write(f"{address}st")
            self._late = True  # a stopped move may still send its end after the answer to `st`

    def check(self, address: str, command: str, code: str, payload: str) -> None:
        """Raises a stage's error status, after clearing it (else the next status would report it again); status 0 is fine."""
        if code != "GS":
            return
        status = int(payload or "0", 16)
        if status == 0:
            return
        try:
            self.ask(address, "gs", expect=("GS",))
        except TransportTimeout:
            pass
        error = ElliptecError(address, command, status)
        if status in REFUSED:
            raise ValueError(str(error)) from error
        raise error


class Stopped(InterruptedError):
    """A move that `stop` ended; `position` is where the stage reported it stopped (None: not reported)."""

    def __init__(self, message: str, position: float | None):
        super().__init__(message)
        self.position = position


class _Stage:
    """One stage: what it is, the conversion between pulses and the unit of the state, and its accesses (each tried again by the
    device's rule, except a relative move)."""

    def __init__(self, bus: _Bus, address: str, kind: str | None, move_timeout: float, label: str):
        self.bus, self.address, self.move_timeout, self.label = bus, address, move_timeout, label
        self.cannot_stop = False  # learnt from the last stop: the stage answered `st` with "command not supported"
        info = parse_info(self._ask("asking who it is", "in", expect=("IN",)))
        self.model, self.serial_number, self.travel, self.pulses = info["model"], info["serial_number"], info["travel"], info["pulses"]
        known = MODELS.get(self.model)
        if kind and known and kind != known:
            raise ValueError(f"The stage at address {address} is an ELL{self.model} ({known}), not {kind}: correct the channel's type, or leave it out")
        if not (kind or known):
            raise ValueError(f"The stage at address {address} is an ELL{self.model}, whose kind is not known: give the channel a type of {', '.join(KINDS)}")
        self.kind = kind or known
        if self.kind == "slider":
            self.slots = SLOTS.get(self.model) or self._slots_from_jog()
        elif self.pulses <= 0:
            raise ValueError(f"The stage at address {address} (ELL{self.model}) reports {self.pulses} pulses per unit")
        try:
            speed = self._ask("reading the speed", "gv", expect=("GV",))
            self.speed = int(speed, 16) if speed is not None else None
        except ValueError:  # "command not supported": older firmware has no speed
            self.speed = None

    def _ask(self, what: str, command: str, data: str = "", expect: tuple[str, ...] = (), timeout: float | None = None, attempts: int | None = None) -> str:
        def access():
            code, payload = self.bus.ask(self.address, command, data, expect, timeout)
            self.bus.check(self.address, command, code, payload)
            return payload if code in expect else None  # None: status 0 instead of the reply asked for
        return self.bus.retry(f"{self.label}: {what}", access, attempts)

    def _slots_from_jog(self) -> list[int]:
        step = signed32(self._ask("reading the jog step", "gj", expect=("GJ",)))
        if step <= 0:
            raise ValueError(f"The slider at address {self.address} (ELL{self.model}) has no jog step to find its slots")
        return [i * step for i in range(max(self.travel // step, 1) + 1)]

    # pulses <-> the unit of the state
    def to_unit(self, pulses: int) -> float:
        if self.kind == "slider":
            return float(min(range(len(self.slots)), key=lambda i: abs(self.slots[i] - pulses)) + 1)
        if self.kind == "rotation":
            return round(pulses * 360.0 / self.pulses, 4)
        return round(pulses * 1000.0 / self.pulses, 2)  # pulses per mm -> micrometres

    def to_pulses(self, value: float, relative: bool = False) -> int:
        if self.kind == "slider":
            if relative:
                raise ValueError("A slider moves to a slot; it has no relative move")
            slot = int(value)
            if not 1 <= slot <= len(self.slots):
                raise ValueError(f"The slider at address {self.address} has slots 1 to {len(self.slots)}, not {slot}")
            return self.slots[slot - 1]
        if self.kind == "rotation":
            return round(value * self.pulses / 360.0)
        if self.kind == "iris" and not relative and not IRIS_UM[0] <= value <= IRIS_UM[1]:
            raise ValueError(f"The iris at address {self.address} opens from {IRIS_UM[0]:g} to {IRIS_UM[1]:g} um (Ø1 to 11.5 mm), not {value:g}")
        return round(value / 1000.0 * self.pulses)

    # accesses
    def _position(self, what: str, command: str, data: str = "", timeout: float | None = None, attempts: int | None = None) -> float:
        payload = self._ask(what, command, data, ("PO",), timeout, attempts)
        return self.to_unit(signed32(payload)) if payload is not None else self.read()  # status 0 instead of a position: ask

    def read(self) -> float:
        return self._position("reading the position", "gp")

    def _travel(self, what: str, command: str, data: str, stop: threading.Event, attempts: int | None = None) -> float:
        def access():
            move = self.bus.move(self.address, command, data, self.move_timeout, stop)
            self.cannot_stop = move.cannot_stop
            code, payload = move.reply
            if move.stopped and not move.cannot_stop:
                raise Stopped(f"{self.label}: the {what} was stopped", self.to_unit(signed32(payload)) if code == "PO" else None)
            self.bus.check(self.address, command, code, payload)
            return self.to_unit(signed32(payload)) if code == "PO" else None
        position = self.bus.retry(f"{self.label}: {what}", access, attempts)
        return position if position is not None else self.read()  # status 0 instead of a position: ask

    def move(self, value: float, stop: threading.Event) -> float:
        return self._travel("move", "ma", hex32(self.to_pulses(value)), stop)

    def move_by(self, distance: float, stop: threading.Event) -> float:
        return self._travel("relative move", "mr", hex32(self.to_pulses(distance, relative=True)), stop, attempts=1)

    def home(self, stop: threading.Event) -> float:
        return self._travel("homing", "ho", "0", stop)  # 0: clockwise, for a rotation stage; the others ignore it

    def stop(self) -> None:
        self.bus.stop(self.address)

    def set_speed(self, percent: int) -> None:
        self._ask("setting the speed", "sv", f"{percent:02X}", expect=("GS",))
        self.speed = percent


class _FakeBus(Transport):
    """Stages on a serial bus that is not there, for `simulate`: they answer the ELLx protocol, take `move_s` for a move (each its
    own, at the same time), stop on `st`, and with `timeouts` every access goes unanswered that many times in a row first, like a
    bus that is having a bad day."""

    MODEL = {"rotation": (14, 360, 143360), "linear": (20, 60, 1024), "slider": (9, 96, 1), "iris": (15, 11, 1000)}

    def __init__(self, stages: dict[str, str], timeouts: int = 0, **kw):
        super().__init__(**kw)
        self.stages = {a: {"kind": k, "position": 11500 if k == "iris" else 0, "speed": 100} for a, k in stages.items()}  # an iris starts open
        self.timeouts, self._left, self._mutex = timeouts, timeouts, threading.Lock()
        self._out: list[tuple[float, bytes, str | None]] = []  # (when, line, the address of the move that it ends)
        self._moving: dict[str, tuple[int, int, float, float]] = {}  # address -> (from, to, start, end)
        self.move_s = 0.05
        self.moves: list[tuple[str, float, float]] = []  # (address, start, end) of every move, so that tests can see two overlap
        self.fail_next: dict[str, int] = {}  # address -> a status that the next move of that stage answers with (for tests)
        self.cannot_stop: set[str] = set()  # addresses that answer `st` with "command not supported" (for tests)

    def _open(self): pass
    def _close(self): pass

    def _reply(self, text: str, delay: float = 0.0, move: str | None = None) -> None:
        with self._mutex:
            self._out.append((time.monotonic() + delay, (text + "\r\n").encode(), move))

    def _where(self, address: str) -> int:
        """Where a stage is, also during a move; a move that has ended is put down."""
        stage, now = self.stages[address], time.monotonic()
        if address in self._moving:
            start, target, t0, t1 = self._moving[address]
            if now < t1:
                return round(start + (target - start) * (now - t0) / (t1 - t0))
            del self._moving[address]
            stage["position"] = target
        return stage["position"]

    def _send(self, data: bytes) -> None:
        text = data.decode()
        address, command, arg = text[0].upper(), text[1:3], text[3:]
        stage = self.stages.get(address)
        if stage is None:
            return  # nobody at that address
        if self._left > 0:
            self._left -= 1
            return  # the bus swallows it
        self._left = self.timeouts
        model, travel, pulses = self.MODEL[stage["kind"]]
        moving = address in self._moving and time.monotonic() < self._moving[address][3]
        if command == "st":
            if address in self.cannot_stop:
                self._reply(f"{address}GS03")
            elif moving:
                stage["position"] = self._where(address)
                del self._moving[address]
                with self._mutex:
                    self._out = [o for o in self._out if o[2] != address]  # the end of the move never comes
                self._reply(f"{address}GS00")
            else:
                self._reply(f"{address}GS00")
        elif moving:
            self._reply(f"{address}GS09")  # busy
        elif command in ("ma", "mr", "ho") and address in self.fail_next:
            self._reply(f"{address}GS{self.fail_next.pop(address):02X}", 0.02)
        elif command == "in":
            self._reply(f"{address}IN{model:02X}1060{ord(address):04X}20231700{travel:04X}{pulses:08X}")
        elif command == "gp":
            self._reply(f"{address}PO{hex32(self._where(address))}")
        elif command in ("ma", "mr", "ho"):
            start = self._where(address)
            target = (11500 if stage["kind"] == "iris" else 0) if command == "ho" else signed32(arg) + (start if command == "mr" else 0)
            if stage["kind"] == "rotation":
                target %= pulses
            now = time.monotonic()
            self._moving[address] = (start, target, now, now + self.move_s)
            self.moves.append((address, now, now + self.move_s))
            self._reply(f"{address}PO{hex32(target)}", self.move_s, move=address)
        elif command == "gv":
            self._reply(f"{address}GV{stage['speed']:02X}")
        elif command == "sv":
            speed = int(arg, 16)
            if 0 < speed <= 100:
                stage["speed"] = speed
            self._reply(f"{address}GS{0 if 0 < speed <= 100 else 4:02X}")
        elif command == "gj":
            self._reply(f"{address}GJ{hex32(32)}")
        elif command == "gs":
            self._reply(f"{address}GS00")
        else:
            self._reply(f"{address}GS03")

    def _recv_some(self, timeout: float) -> bytes:
        end = time.monotonic() + timeout
        while True:
            with self._mutex:
                now = time.monotonic()
                ready = sorted(o for o in self._out if o[0] <= now)
                if ready:
                    self._out = [o for o in self._out if o[0] > now]
                    for o in ready:
                        if o[2] in self._moving:  # the end of a move: the stage is there
                            self.stages[o[2]]["position"] = self._moving.pop(o[2])[1]
                    return b"".join(o[1] for o in ready)
            if time.monotonic() >= end:
                return b""
            time.sleep(0.005)


class ThorlabsElliptec(Device):
    """Elliptec stages on one bus. Positions are degrees (rotation), micrometres (linear, iris) or the slot number (slider)."""

    profiles = [Positioner]
    units = {"channels.*.speed": "%"}

    port: str = ""  # e.g. "COM3"; not needed when simulating
    option_choices = {"port": "serial_ports"}  # the dialog for adding the device offers the serial ports
    channels = [{"address": "0"}]  # one entry per stage: its address (0 to F) and, if you like, its type ("rotation", "linear", "slider", "iris"; else taken from the model)
    simulate = False  # no hardware: stages that answer like the real ones
    poll_s = 20.0  # how often the actual positions are read; the bus times out when it is asked too often
    attempts = 3  # tries per access before it counts as failed
    retry_delay_s = 0.2
    timeout_s = 1.0  # for the answer to a question
    move_timeout_s = 20.0  # for a move or homing to end
    min_interval_s = 0.1  # pause between two accesses
    simulate_timeouts = 0  # with `simulate`: every access times out this many times first (to see how the dashboard copes)

    state = {"simulated": False, "timeouts": 0, "channels": []}  # timeouts: failed attempts since the start, a sign of the bus' health

    def connect(self):
        addresses = []
        for c in self.channels:
            address = str(c.get("address", "")).strip().upper() if isinstance(c, dict) else ""
            if len(address) != 1 or address not in "0123456789ABCDEF":
                raise ValueError(f"A channel needs an address from 0 to F: {c}")
            if c.get("type") not in (None, "", *KINDS):
                raise ValueError(f"A channel's type is one of {', '.join(KINDS)}, or left out: {c}")
            addresses.append(address)
        if len(set(addresses)) != len(addresses):
            raise ValueError(f"Two channels have the same address: {addresses}")
        line = dict(timeout=self.timeout_s, termination="", read_termination="\r\n", skip_empty=True, min_interval=self.min_interval_s)
        if self.simulate:
            transport = _FakeBus({a: c.get("type") or "rotation" for a, c in zip(addresses, self.channels)}, self.simulate_timeouts, **line)
        else:
            if not self.port:
                raise ValueError("Set the option 'port' (e.g. COM3), or 'simulate' to run without hardware")
            transport = Serial(self.port, 9600, **line)
        self._transport = transport.open()
        self.state["simulated"] = self.simulate
        bus = _Bus(self._transport, self._attempt)
        self._stages = [_Stage(bus, a, c.get("type") or None, self.move_timeout_s, f"Channel {i}") for i, (a, c) in enumerate(zip(addresses, self.channels))]
        channels = []
        for i, stage in enumerate(self._stages):
            position = stage.read()
            channels.append({"type": STATE_TYPE[stage.kind], "unit": UNIT[stage.kind], "target_position": position, "actual_position": position,
                             "is_moving": False, "status": "ok", "model": f"ELL{stage.model}", "serial_number": stage.serial_number, "speed": stage.speed})
            self.log.info("Channel %d: ELL%d (%s), serial number %s, at address %s", i, stage.model, stage.kind, stage.serial_number, stage.address)
        self.state["channels"] = channels
        self._locks = [threading.Lock() for _ in self._stages]  # one access of a channel at a time; channels move at the same time
        self._stops = [threading.Event() for _ in self._stages]

    def close(self):
        if getattr(self, "_transport", None):
            self._transport.close()

    def _attempt(self, what, access, attempts: int | None = None):
        """Run one access to the bus, trying again when the bus timed out or the stage was busy."""
        attempts = attempts or self.attempts
        for attempt in range(1, attempts + 1):
            try:
                return access()
            except (TransportTimeout, ElliptecError) as e:
                if isinstance(e, ElliptecError) and e.code not in TRY_AGAIN:
                    raise
                self.state["timeouts"] += 1
                self.log.debug("%s failed (attempt %d of %d): %s", what, attempt, attempts, e)
                if attempt == attempts or self.sleep(self.retry_delay_s):  # the sleep says True when we are stopping
                    raise

    def _channel(self, channel: int) -> tuple[dict, _Stage]:
        if not 0 <= channel < len(self._stages):
            raise ValueError(f"There is no channel {channel} (0 to {len(self._stages) - 1})")
        return self.state["channels"][channel], self._stages[channel]

    def _move(self, channel: int, move) -> None:
        state, stage = self._channel(channel)
        with self._locks[channel]:  # a second move of the same channel waits for the first
            self._stops[channel].clear()
            state["is_moving"] = True
            try:
                state["actual_position"] = move(self._stops[channel])
                state["status"] = "ok"
            except InterruptedError as e:  # stopped: where it is now, and that is its target
                position = getattr(e, "position", None)
                if position is None:
                    try:
                        position = stage.read()
                    except Exception as read_error:
                        self.log.warning("Channel %d: could not read where it stopped: %s", channel, read_error)
                if position is not None:
                    state["actual_position"] = position
                state["target_position"] = state["actual_position"]
                raise
            except (ConnectionLost, ValueError):
                raise  # the port is gone (offline), or a refusal (the stage is fine)
            except Exception as e:
                state["status"] = f"error: {e}"
                raise
            finally:
                state["is_moving"] = False

    @action
    def set_position(self, channel: int, position: float):
        """Move a channel and wait until it got there; the actual position is the one the stage reports back."""
        self._go_to(channel, position)

    def _go_to(self, channel: int, position: float):
        state, stage = self._channel(channel)
        if state["type"] == "discrete" and position != int(position):
            raise ValueError(f"Channel {channel} is a slider: its position is a slot number, a whole number (not {position})")
        stage.to_pulses(position)  # a slot that is not there is refused before anything moves
        state["target_position"] = position
        self._move(channel, lambda stop: stage.move(position, stop))

    @action
    def move_by(self, channel: int, distance: float):
        """Move a channel by a distance (degrees, micrometres, or slots of a slider) from where it is. A relative move of a stage is
        tried once, since repeating it would add up; a slider goes to the slot that many away."""
        state, stage = self._channel(channel)
        if stage.kind == "slider":
            return self._go_to(channel, state["actual_position"] + distance)
        if stage.kind == "iris":
            stage.to_pulses(state["actual_position"] + distance)  # refused before it moves when it would leave the aperture's range
        stage.to_pulses(distance, relative=True)
        state["target_position"] = state["actual_position"] + distance
        self._move(channel, lambda stop: stage.move_by(distance, stop))
        state["target_position"] = state["actual_position"]  # where it is now (a rotation stage counts from 0 to 360)

    @action
    def home(self, channel: int):
        """Moves a channel to its home position (0, or slot 1) and returns when it is there."""
        state, stage = self._channel(channel)
        self._move(channel, stage.home)
        state["target_position"] = state["actual_position"]

    @action
    def set_speed(self, channel: int, percent: int):
        """The speed of a channel's moves, in percent of its highest (1 to 100); not every model or firmware has it."""
        state, stage = self._channel(channel)
        if not 1 <= percent <= 100:
            raise ValueError(f"The speed is a percentage from 1 to 100, not {percent}")
        with self._locks[channel]:
            stage.set_speed(int(percent))
        state["speed"] = int(percent)

    @action
    def stop(self, channel: int | None = None):
        """Stops the move of a channel (or of all) and returns when it has ended; the interrupted move fails with InterruptedError,
        and the channel's target is where it stopped. A stage that cannot stop (it answers "command not supported") finishes its
        move, and this call says so."""
        channels = list(range(len(self._stages))) if channel is None else [channel]
        for i in channels:
            self._channel(i)
        for i in channels:
            self._stops[i].set()  # also a move that is between two attempts, or about to start
            self._stages[i].stop()
        for i in channels:
            if self._locks[i].acquire(timeout=self.move_timeout_s):  # the move has ended and the state says where it is
                self._locks[i].release()
        cannot = [f"channel {i} (ELL{self._stages[i].model})" for i in channels if self._stages[i].cannot_stop]
        if cannot:
            raise ValueError(f"{', '.join(cannot)} cannot stop a move (\"command not supported\"): it went on to its target")

    @action
    def update_positions(self):
        """Read the actual positions of all channels (one bus access per channel: do not call this often). A channel that is moving
        is left out: its move reports where it got to."""
        for i, (state, stage) in enumerate(zip(self.state["channels"], self._stages)):
            if not self._locks[i].acquire(blocking=False):
                continue
            try:
                state["actual_position"] = stage.read()
                state["status"] = "ok"
            except ConnectionLost:
                raise  # the port is gone: offline, and connect again
            except Exception as e:  # all attempts failed
                if state["status"] == "ok":  # say it once, not at every poll
                    self.log.warning("Channel %d: could not read the position (%d attempts): %s", i, self.attempts, e)
                state["status"] = f"error: {e}"
            finally:
                self._locks[i].release()

    def run(self):
        while self.running:
            self.update_positions()
            self.sleep(self.poll_s)
