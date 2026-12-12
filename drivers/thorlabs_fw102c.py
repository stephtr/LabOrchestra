# /// script
# requires-python = ">=3.11"
# dependencies = ["pyserial"]
# ///
# title: Thorlabs FW102C / FW212C motorized filter wheel
# maker: Thorlabs
# category: optics
"""6 or 12 positions; USB (a virtual COM port).

Thorlabs motorized filter wheels FW102C (6 positions, Ø1" optics), FW212C (12 positions, Ø1/2" optics) and their NEB versions
(FW102CNEB, FW212CNEB), as one channel of fixed positions: the Positioner profile's type "discrete", unit "slot", the filter
positions counted from 1 as on the unit's display. The number of positions is read from the wheel (`pcount?`).

* `set_position` turns the wheel to a slot and returns when it is there; `move_by` turns it by a number of slots and goes round
  (one slot on from the last is the first). A slot that is not on the wheel, or half a slot, is refused before anything moves.
* The wheel cannot be stopped during a move (it has no command for it), so there is no `stop`. A move takes about 1 s to the next
  slot and 2.5 s to others at high speed (the manual's typical values).
* `set_speed("high" | "low")` (the wheel has two move profiles, no speed in slots per second, so this is not the profile's
  `set_velocity`), `set_trigger("input" | "output")` (the BNC: advance on a pulse, or a 10 ms pulse when a move has ended),
  `set_sensors("off_when_idle" | "always_on")` (the position sensors' light off at rest, so no stray light), `set_slot_count(6 | 12)`
  (after changing the wheel), `save_settings` (the wheel keeps these as its power-up defaults). The buttons on the unit move the
  wheel too: the position is read every `poll_seconds`.
* `avoid_crossing = True` never moves between the last and the first slot directly: a move that would take that way goes the other
  way round in steps of less than half a turn (pylablib does this by default; why it is wanted, the source does not say: a cable or
  an optic in the way are possible reasons). Off by default: the wheel takes the short way.

**Connection:** the USB port is a virtual COM port (on Windows its driver comes with Thorlabs' filter wheel software; Linux and
macOS usually need none): `port`, 115200 baud (`baudrate`; 9600 if the wheel was set to it with `baud=0`), 8N1, no flow
control. The RS-232 port works the same. Commands end with CR; the wheel sends every command back (echo), then its reply, then the
prompt ">" when it is ready for the next one. The prompt after `pos=n` is taken to come when the wheel has arrived (the manual
says only that ">" means ready; Delmic's odemis driver waits for it with a timeout that grows with the distance): the driver waits
for it, then reads `pos?` until the wheel says the new slot, so a firmware that answers at once works too.
`firmware_v1 = True` is for the oldest firmware (pylablib's `FWv1`): a dummy line is sent before every command, as pylablib does
there (the reason is not documented), and `slots` gives the number of positions when the wheel cannot be asked.

`simulate = True` replaces the port with a fake wheel that answers the same protocol (echo, reply, prompt, errors) and takes time to
turn. If the wheel stops answering or the port goes away, the device goes offline and connects again by itself.

Written from Thorlabs' FW102C operating manual (20242-D02 Rev C, 2011: command table, terminal settings, "Command error
CMD_NOT_DEFINED", the prompt, access times); `pos?` and the reply format from pylablib's Thorlabs.serial (FW, FWv1; Alexey Shkarin)
and Delmic's odemis tlfw driver, which wait for the prompt after a move: ideas only, no code taken. Untested on hardware."""

import re
import threading
import time

from laborchestra import Device, action
from laborchestra.profiles import Positioner
from laborchestra.transport import ConnectionLost, Serial, Transport, TransportTimeout

SPEEDS = {"low": 0, "high": 1}  # speed=0 slow move profile, speed=1 high
TRIGGERS = {"input": 0, "output": 1}  # trig=0: the BNC is an input (advance one slot), trig=1: a pulse at the end of a move
SENSORS = {"off_when_idle": 0, "always_on": 1}  # sensors=0: off at rest (no stray light), sensors=1: always on


class WheelRefused(ValueError):
    """The wheel answered "Command error ..." (an unknown command or an argument out of range)."""


def reply_lines(block: str, command: str) -> list[str] | None:
    """The lines of a reply (everything the wheel sent before its prompt) without the echo of the command; None when the block does
    not start with the echo (a stale prompt, or what was left of an earlier exchange). NUL bytes (seen after power-up) are dropped."""
    lines = [line.strip() for line in re.split(r"[\r\n]+", block.replace("\x00", "")) if line.strip()]
    if not lines or lines[0].lower() != command.lower():
        return None
    return lines[1:]


def check(lines: list[str], command: str) -> list[str]:
    """Raises WheelRefused when the wheel said "Command error ..."; returns the lines."""
    for line in lines:
        if "CMD_" in line or "error" in line.lower():
            raise WheelRefused(f"The filter wheel refused {command!r}: {line}")
    return lines


def path(start: int, target: int, slots: int, avoid_crossing: bool) -> list[int]:
    """The slots a move goes to, in order. Without `avoid_crossing` just the target (the wheel takes the short way). With it, a move
    whose short way crosses between the last and the first slot goes the other way, in hops of less than half a turn, so that the wheel
    takes each hop the direct way."""
    if not avoid_crossing or abs(target - start) * 2 < slots:
        return [target]  # the short way does not cross the end (half a turn exactly would be the wheel's choice: hop instead)
    hop = (slots - 1) // 2  # less than half a turn
    stops, here = [], start
    while here != target:
        here = here + max(-hop, min(hop, target - here))
        stops.append(here)
    return stops


class _FakeWheel(Transport):
    """A filter wheel that is not there, for `simulate`: it answers the wheel's protocol (echo, reply, prompt ">", "Command error ..."),
    takes `slot_s` per slot to turn (the short way) and holds back its prompt until it has arrived; commands that come during a move wait.
    `unplugged` makes the port fail (a USB cable pulled)."""

    def __init__(self, slots: int = 6, firmware_v1: bool = False, **kw):
        super().__init__(**kw)
        self.slots, self.firmware_v1 = slots, firmware_v1
        self.position, self.speed, self.trigger, self.sensors, self.baud = 1, 1, 0, 0, 1
        self.slot_s = {0: 0.6, 1: 0.3}  # seconds per slot at low and high speed (the manual: ~1 s to the next slot, 2.5 s to others)
        self.commands: list[str] = []  # every command it got, for tests
        self.unplugged_until = 0.0
        self._in, self._out, self._ready = b"", [], 0.0  # input not yet ended by CR; (when, bytes) to send; when the wheel is free
        self._mutex = threading.Lock()

    @property
    def unplugged(self) -> bool:
        return time.monotonic() < self.unplugged_until

    def _open(self):
        if self.unplugged:
            raise ConnectionLost("Cannot open the simulated port: the wheel is unplugged")
        self._out = [(time.monotonic(), b"\x00> ")]  # what a wheel may have left in the port (the driver reads it away)

    def _close(self): pass

    def _send(self, data: bytes) -> None:
        if self.unplugged:
            raise OSError("the simulated wheel was unplugged")
        self._in += data
        while b"\r" in self._in:
            line, self._in = self._in.split(b"\r", 1)
            self._handle(line.decode("ascii", errors="replace"))

    def _handle(self, command: str) -> None:
        self.commands.append(command)
        start = max(time.monotonic(), self._ready)  # a command during a move waits until the wheel is free
        busy, reply = 0.0, None
        m = re.fullmatch(r"\s*(\*idn|[a-z]+)\s*(\?|=\s*(\S*))?\s*", command, re.IGNORECASE)
        name = m.group(1).lower() if m else ""
        query, arg = (m.group(2) == "?", m.group(3)) if m else (False, None)
        settings = {"speed": ("speed", (0, 1)), "trig": ("trigger", (0, 1)), "sensors": ("sensors", (0, 1)), "baud": ("baud", (0, 1)), "pcount": ("slots", (6, 12))}
        if self.firmware_v1 and name in ("pcount", "speed", "sensors"):
            m = None  # the oldest firmware knows none of these (as pylablib's FWv1 suggests)
        if not m or (name == "*idn" and not query):
            reply = "Command error CMD_NOT_DEFINED"
        elif name == "*idn":
            reply = "THORLABS FW102C/FW212C Filter Wheel version 1.07 (simulated)" if not self.firmware_v1 else "THORLABS FW102C Filter Wheel version 1.0 (simulated)"
        elif name == "pos":
            if query:
                reply = str(self.position)
            elif not (arg or "").isdigit() or not 1 <= int(arg) <= self.slots:
                reply = "Command error CMD_ARG_INVALID"
            else:
                target = int(arg)
                distance = abs(target - self.position)
                distance = min(distance, self.slots - distance)
                busy = (0.05 + distance * self.slot_s[self.speed]) if distance else 0.0
                self.position = target  # every later reply comes after the move
        elif name == "save":
            reply = None if not query and arg is None else "Command error CMD_NOT_DEFINED"
        elif name in settings:
            field, allowed = settings[name]
            if query:
                reply = str(getattr(self, field))
            elif not (arg or "").isdigit() or int(arg) not in allowed:
                reply = "Command error CMD_ARG_INVALID"
            else:
                setattr(self, field, int(arg))
        else:
            reply = "Command error CMD_NOT_DEFINED"
        out = command + "\r" + (reply + "\r" if reply is not None else "")
        with self._mutex:
            self._out.append((start, out.encode()))
            self._ready = start + busy
            self._out.append((self._ready, b"> "))

    def _recv_some(self, timeout: float) -> bytes:
        end = time.monotonic() + timeout
        while True:
            if self.unplugged:
                raise OSError("the simulated wheel was unplugged")
            with self._mutex:
                now = time.monotonic()
                ready = [o for o in self._out if o[0] <= now]
                if ready:
                    self._out = [o for o in self._out if o[0] > now]
                    return b"".join(o[1] for o in ready)
            if time.monotonic() >= end:
                return b""
            time.sleep(0.005)


class ThorlabsFw102c(Device):
    """A Thorlabs FW102C / FW212C filter wheel: one channel, positions are slots counted from 1."""

    profiles = [Positioner]

    port: str = ""  # e.g. "COM5" or "/dev/ttyUSB0"; not needed when simulating
    option_choices = {"port": "serial_ports"}  # the dialog for adding the device offers the serial ports
    baudrate = 115200  # the wheel's default; 9600 if it was set to that (baud=0)
    simulate = False  # no hardware: a fake wheel that answers the same protocol
    simulate_slots = 6  # with `simulate`: the fake wheel's number of positions (6 or 12)
    firmware_v1 = False  # the oldest firmware (pylablib's FWv1): a dummy line before every command, `slots` when the wheel cannot say
    slots = 0  # number of positions when the wheel cannot be asked (firmware_v1); 0: ask the wheel
    avoid_crossing = False  # never move directly between the last and the first slot; go the other way round in hops
    poll_seconds = 1.0  # how often the position is read (the buttons on the unit move the wheel too)
    timeout_s = 1.0  # for the answer to a question
    move_timeout_s = 20.0  # for a move to end (the wheel answers when it has arrived)

    state = {"simulated": False, "identity": None, "speed": None, "trigger": None, "sensors": None, "channels": []}

    def connect(self):
        line = dict(timeout=self.timeout_s, termination="\r", read_termination=">")  # a reply ends with the prompt
        if self.simulate:
            if getattr(self, "_fake", None) is None:  # the same wheel across reconnects: it keeps its position
                if self.simulate_slots not in (6, 12):
                    raise ValueError(f"simulate_slots is 6 or 12, not {self.simulate_slots}")
                self._fake = _FakeWheel(self.simulate_slots, self.firmware_v1, **line)
            self._transport = self._fake
        else:
            if not self.port:
                raise ValueError("Set the option 'port' (e.g. COM5), or 'simulate' to run without hardware")
            self._transport = Serial(self.port, self.baudrate, **line)
        self._transport.open()
        self.state["simulated"] = self.simulate
        self._transport.flush_input(wait=0.2)  # the prompt of a wheel just switched on, or what an earlier session left
        self._move_lock = threading.Lock()  # one move at a time; the poll leaves the wheel alone during a move
        self._read_failed = False
        self.state["identity"] = " ".join(self._ask("*idn?")) or None
        try:
            count = int(self._ask("pcount?")[-1])
        except WheelRefused:
            if not self.slots:
                raise ValueError("The wheel does not say its number of positions (pcount?): set the option 'slots' (6 or 12)") from None
            count = int(self.slots)
        if count < 2:
            raise ValueError(f"The wheel says it has {count} positions")
        position = self._position()
        self.state["speed"] = self._setting("speed?", SPEEDS)
        self.state["trigger"] = self._setting("trig?", TRIGGERS)
        self.state["sensors"] = self._setting("sensors?", SENSORS)
        self.state["channels"] = [{"type": "discrete", "unit": "slot", "target_position": position, "actual_position": position,
                                   "is_moving": False, "status": "ok", "slot_count": count}]
        self.log.info("%s, %d positions, at slot %g", self.state["identity"], count, position)

    def close(self):
        if getattr(self, "_transport", None):
            self._transport.close()

    # --- talking to the wheel ----------------------------------------------------------------
    def _ask(self, command: str, timeout: float | None = None) -> list[str]:
        """Sends a command and returns the lines of its reply (without the echo, up to the prompt). A block that does not start with
        the echo is left over from before (a stale prompt) and read past. "Command error ..." is a WheelRefused."""
        t = self._transport
        wait = self.timeout_s if timeout is None else timeout
        with t.lock:
            if self.firmware_v1:
                t.write_raw(b">\r")  # as pylablib's FWv1 does before every command; whatever comes back is thrown away
                t.flush_input(wait=0.2)
            end = time.monotonic() + wait
            block = t.query(command, wait)
            while (lines := reply_lines(block, command)) is None:
                left = end - time.monotonic()
                if left <= 0:
                    raise TransportTimeout(f"No answer from the filter wheel to {command!r} within {wait:g} s")
                block = t.read(left)
        return check(lines, command)

    def _value(self, command: str) -> int:
        lines = self._ask(command)
        if not lines or not lines[-1].lstrip("+-").isdigit():
            raise RuntimeError(f"The filter wheel answered {command!r} with {lines!r}, not a number")
        return int(lines[-1])

    def _position(self) -> float:
        return float(self._value("pos?"))

    def _setting(self, command: str, names: dict[str, int]) -> str | None:
        """A setting by its name; None when this wheel does not know the command (older firmware)."""
        try:
            value = self._value(command)
        except WheelRefused:
            return None
        return next((name for name, v in names.items() if v == value), str(value))

    def _set(self, name: str, value: int, names: dict[str, int], field: str):
        self._ask(f"{name}={value}")
        self.state[field] = self._setting(f"{name}?", names)

    def _check_channel(self, channel: int) -> dict:
        if channel != 0:
            raise ValueError(f"There is no channel {channel}: a filter wheel has channel 0 only")
        return self.state["channels"][0]

    # --- actions ---------------------------------------------------------------------------------
    @action
    def set_position(self, channel: int, position: float):
        """Turns the wheel to a slot (1 to the number of positions) and returns when it is there."""
        state = self._check_channel(channel)
        count = state["slot_count"]
        if position != int(position):
            raise ValueError(f"A filter wheel's position is a slot, a whole number from 1 to {count}, not {position}")
        if not 1 <= position <= count:
            raise ValueError(f"The filter wheel has slots 1 to {count}, not {int(position)}")
        self._turn(state, int(position))

    @action
    def move_by(self, channel: int, distance: float):
        """Turns the wheel by a number of slots from its target (negative: back) and returns when it is there; it goes round, so one
        on from the last slot is the first."""
        state = self._check_channel(channel)
        if distance != int(distance):
            raise ValueError(f"A filter wheel moves by whole slots, not {distance}")
        count = state["slot_count"]
        self._turn(state, int((int(state["target_position"]) - 1 + int(distance)) % count + 1))

    def _turn(self, state: dict, target: int):
        with self._move_lock:
            start = int(self._position())
            state["actual_position"], state["target_position"], state["is_moving"] = float(start), float(target), True
            try:
                deadline = time.monotonic() + self.move_timeout_s
                for stop in path(start, target, state["slot_count"], self.avoid_crossing):
                    self._ask(f"pos={stop}", max(deadline - time.monotonic(), 0.1))
                self._await(state, target, deadline)
                state["status"] = "ok"
            except (ConnectionLost, WheelRefused):
                raise  # the port is gone (offline), or a refusal (the wheel is fine)
            except Exception as e:
                state["status"] = f"error: {e}"
                raise
            finally:
                state["is_moving"] = False

    def _await(self, state: dict, target: int, deadline: float):
        """Reads the position until the wheel says the target (at once, if it answered the move only when it had arrived)."""
        while True:
            state["actual_position"] = self._position()
            if state["actual_position"] == target:
                return
            if time.monotonic() > deadline:
                raise RuntimeError(f"The filter wheel did not arrive at slot {target} within {self.move_timeout_s:g} s: it says slot "
                                   f"{state['actual_position']:g} (is something blocking it?)")
            self.sleep(0.1)

    @action
    def set_speed(self, speed: str):
        """The move profile: "high" or "low"."""
        if speed not in SPEEDS:
            raise ValueError(f"The speed is \"high\" or \"low\", not {speed!r}")
        self._set("speed", SPEEDS[speed], SPEEDS, "speed")

    @action
    def set_trigger(self, mode: str):
        """The BNC trigger: "input" (a pulse advances the wheel one slot) or "output" (a 10 ms pulse when a move has ended)."""
        if mode not in TRIGGERS:
            raise ValueError(f"The trigger is \"input\" or \"output\", not {mode!r}")
        self._set("trig", TRIGGERS[mode], TRIGGERS, "trigger")

    @action
    def set_sensors(self, mode: str):
        """The position sensors: "off_when_idle" (no stray light at rest) or "always_on"."""
        if mode not in SENSORS:
            raise ValueError(f"The sensors are \"off_when_idle\" or \"always_on\", not {mode!r}")
        self._set("sensors", SENSORS[mode], SENSORS, "sensors")

    @action
    def set_slot_count(self, count: int):
        """Tells the controller which wheel is fitted: 6 or 12 positions."""
        if count not in (6, 12):
            raise ValueError(f"A wheel has 6 or 12 positions, not {count}")
        state = self.state["channels"][0]
        with self._move_lock:
            self._ask(f"pcount={count}")
            state["slot_count"] = self._value("pcount?")
            state["actual_position"] = state["target_position"] = self._position()

    @action
    def save_settings(self):
        """The wheel keeps its present settings (speed, trigger, sensors, number of positions) as its power-up defaults."""
        self._ask("save")

    @action
    def simulate_connection_loss(self, seconds: float = 3.0):
        """Only when simulating: the fake wheel is unplugged for a while (to see how the dashboard copes)."""
        if not self.simulate:
            raise ValueError("Only available with simulate = True")
        self._fake.unplugged_until = time.monotonic() + seconds

    # --- background ------------------------------------------------------------------------------
    def update_position(self):
        """Reads where the wheel is (it may have been turned with its buttons); skipped during a move, which reports itself."""
        if not self._move_lock.acquire(blocking=False):
            return
        try:
            state = self.state["channels"][0]
            try:
                position = self._position()
            except (ConnectionLost, TransportTimeout):
                raise  # the wheel is gone or not answering: offline, and connect again
            except Exception as e:
                if not self._read_failed:  # say it once, not at every poll
                    self.log.warning("Could not read the position: %s", e)
                self._read_failed = True
                state["status"] = f"error: {e}"
                return
            if self._read_failed:
                self.log.info("The position can be read again")
            self._read_failed = False
            if position != state["actual_position"]:  # turned by hand: that is the target now
                state["target_position"] = position
            state["actual_position"], state["status"] = position, "ok"
        finally:
            self._move_lock.release()

    def run(self):
        while self.running:
            if self.sleep(self.poll_seconds):
                break
            self.update_position()
