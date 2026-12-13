# /// script
# requires-python = ">=3.11"
# dependencies = ["pyserial"]
# ///
# title: Pfeiffer turbo pumps (TM 700, TC 110)
# maker: Pfeiffer
# category: vacuum
"""Run state, speed, current, power and hours; start, stop, standby; several pumps on one RS-485 bus.

Pfeiffer turbo pumps on RS-485, in the Pfeiffer Vacuum protocol, which the TM 700 and TC 110 drive units speak with the same
parameters for what is read here (TC 400 and TC 1200 likely too; not tried). Pumps on one bus share its port and differ by
`address`; `port` may also be `socket://host:port` for a serial-to-Ethernet gateway.

Every pump is a channel. A pump that cannot be reached does not stop the others: its channel says why (`status`), its values are
`None`, and the driver tries to connect again every `reconnect_s`. A reading that fails is tried `attempts` times (the drive unit
now and then answers with a bad checksum) before the channel reports an error, once in the log, not at every poll.

The fast values (speed, current, power, running) are read at every poll; the slow ones (voltage, operating hours, error code,
standby, target speed) at every tenth. The drive unit wants a pause between two requests (`pause_s`)."""

import time

from laborchestra import Device, action
from laborchestra.profiles import TurboPump
from laborchestra.transport import Serial

SLOW_EVERY = 10  # polls
NO_ERROR = ("", "0", "000000")

# The parameters read and written here, with their data type in the protocol: bool (six characters, 000000 or 111111), int
# (six digits), real (six digits, hundredths), text (six characters).
STANDBY, PUMPING, ERROR_CODE, SET_SPEED, ACTUAL_SPEED, CURRENT, HOURS, VOLTAGE, POWER = 2, 10, 303, 308, 309, 310, 311, 313, 316
TYPES = {STANDBY: "bool", PUMPING: "bool", ERROR_CODE: "text", SET_SPEED: "int", ACTUAL_SPEED: "int", CURRENT: "real",
         HOURS: "int", VOLTAGE: "real", POWER: "int"}
REFUSALS = {"NO_DEF": "the parameter does not exist", "_RANGE": "the value is out of range", "_LOGIC": "not allowed now"}


def telegram(address: int, parameter: int, data: str = "=?") -> str:
    """A request (`=?`) or a command, without the CR: address, action (0 asks, 1 sets), 0, parameter, length, data, checksum (the
    sum of the characters before it, modulo 256)."""
    action = 0 if data == "=?" else 1
    body = f"{address:03d}{action}0{parameter:03d}{len(data):02d}{data}"
    return f"{body}{sum(body.encode()) % 256:03d}"


def answer(line: str) -> tuple[int, int, str]:
    """(address, parameter, data) of a reply; a damaged one raises ValueError."""
    line = line.strip()
    if len(line) < 13 or not line[:3].isdigit() or not line[5:10].isdigit():
        raise ValueError(f"Not a reply from a drive unit: {line!r}")
    if len(line) != 13 + int(line[8:10]):
        raise ValueError(f"A reply of the wrong length: {line!r}")
    if not line[-3:].isdigit() or int(line[-3:]) != sum(line[:-3].encode()) % 256:
        raise ValueError(f"Checksum wrong in {line!r}")
    return int(line[:3]), int(line[5:8]), line[10:-3]


def encode(kind: str, value) -> str:
    if kind == "bool":
        return "111111" if value else "000000"
    if kind == "real":
        return f"{round(float(value) * 100):06d}"
    return f"{int(value):06d}"


def decode(kind: str, data: str):
    if kind == "bool":
        if data.strip("0") == "":
            return False
        if data.strip("1") == "":
            return True
        raise ValueError(f"Not a yes or no: {data!r}")
    if kind == "int":
        return int(data)
    if kind == "real":
        return int(data) / 100
    return data.strip()


class _Simulated:
    """Stands in for a drive unit when `simulate` is on: runs up and down at 200 Hz per second."""

    def __init__(self):
        self.running, self.standby, self.target, self.speed, self._at = False, False, 1000, 0.0, time.monotonic()

    def _advance(self):
        now = time.monotonic()
        goal = (self.target * (0.6 if self.standby else 1.0)) if self.running else 0.0
        step = 200.0 * (now - self._at)
        self.speed = min(goal, self.speed + step) if goal > self.speed else max(goal, self.speed - step)
        self._at = now

    def read_fast(self):
        self._advance()
        return self.speed, 0.1 + 0.4 * self.speed / 1500 if self.speed else 0.0, round(self.speed * 0.3), self.running

    def read_slow(self):
        return 24.0, 1234, "000000", self.standby, self.target

    def set_running(self, running):
        self._advance()
        self.running = running

    def set_target(self, speed):
        self.target = int(speed)

    def set_standby(self, standby):
        self.standby = standby

    def close(self):
        pass


class _DriveUnit:
    """A real drive unit at an address of an RS-485 bus. Several share one transport, whose lock keeps their telegrams apart."""

    def __init__(self, transport, address):
        self._t, self._address = transport, address

    def _ask(self, parameter: int, value=None):
        kind = TYPES[parameter]
        data = "=?" if value is None else encode(kind, value)
        with self._t.lock:
            if not self._t.is_open:
                self._t.open()  # after a lost port, the next access opens it again
            for attempt in range(3):
                try:
                    reply = self._t.query(telegram(self._address, parameter, data))
                    while True:
                        address, number, got = answer(reply)
                        if (address, number) == (self._address, parameter):
                            break
                        reply = self._t.read()  # a late reply of another request on the bus: not ours
                except ValueError as e:
                    if "Checksum" in str(e) and attempt < 2:  # the drive unit garbles an answer now and then
                        continue
                    raise OSError(str(e)) from None
                if got in REFUSALS:
                    raise ValueError(f"The drive unit refused parameter {parameter}: {REFUSALS[got]}")
                return decode(kind, got)

    def _read(self, *parameters):
        return [self._ask(p) for p in parameters]

    def read_fast(self):
        speed, current, power, running = self._read(ACTUAL_SPEED, CURRENT, POWER, PUMPING)
        return float(speed), float(current), int(power), bool(running)

    def read_slow(self):
        voltage, hours, error, standby, target = self._read(VOLTAGE, HOURS, ERROR_CODE, STANDBY, SET_SPEED)
        return float(voltage), int(hours), str(error), bool(standby), int(target)

    def set_running(self, running):
        self._ask(PUMPING, bool(running))

    def set_target(self, speed):
        self._ask(SET_SPEED, int(speed))

    def set_standby(self, standby):
        self._ask(STANDBY, bool(standby))

    def close(self):
        pass  # the port belongs to the device: it may serve other pumps


def _blank():
    return {
        "status": "connecting", "is_running": None, "is_standby": None, "actual_speed": None, "target_speed": None,
        "current": None, "power": None, "voltage": None, "operating_hours": None, "error_code": None,
    }


class PfeifferTurboPump(Device):
    """Turbo pumps, one channel per entry of `pumps`. Speeds are in Hz."""

    profiles = [TurboPump]

    pumps = [{"port": "", "address": 1}]  # one entry per pump: serial port (e.g. "COM7"; pumps on one bus give the same port) and drive unit address; the names of the pumps are the option channel_names
    simulate = False  # no hardware: pumps that run up and down
    max_speed = 1500  # Hz, the highest speed set_speed accepts
    poll_s = 0.5
    pause_s = 0.05  # between two requests to a drive unit
    attempts = 3  # failed polls in a row before a channel reports an error
    reconnect_s = 10.0

    state = {"simulated": False, "channels": []}

    def connect(self):
        bad = [p for p in self.pumps if not isinstance(p, dict) or (not self.simulate and not p.get("port"))]
        if bad:
            raise ValueError(f"Every pump needs a port (or set 'simulate'): {bad}")
        self.state["simulated"] = self.simulate
        self._ports = {}  # port name -> transport, shared by the pumps of one bus
        self._units = [None] * len(self.pumps)
        self._failures = [0] * len(self.pumps)
        self._polls = [0] * len(self.pumps)
        self._next_try = [0.0] * len(self.pumps)
        self._complained = set()  # channels whose problem is in the log already
        self.state["channels"] = [_blank() for _ in self.pumps]
        for channel in range(len(self.pumps)):
            self._open(channel)

    def _open(self, channel: int):
        config = self.pumps[channel]
        try:
            self._units[channel] = _Simulated() if self.simulate else _DriveUnit(self._port(config["port"]), int(config.get("address", 1)))
            self._poll(channel, slow=True)
        except Exception as e:
            self._units[channel] = None
            self._next_try[channel] = time.monotonic() + self.reconnect_s
            self._fail(channel, f"not connected: {e}")

    def _port(self, name: str):
        """The transport of a bus: 9600 8N1, telegrams end with CR, a pause between two requests."""
        if name not in self._ports:
            self._ports[name] = self._open_port(name)
        transport = self._ports[name]
        if not transport.is_open:
            transport.open()
        return transport

    def _open_port(self, name: str):
        return Serial(name, 9600, timeout=0.5, termination="\r", read_termination="\r", min_interval=self.pause_s)

    def _fail(self, channel: int, status: str):
        """The channel cannot be read: say it once in the log, show it in the state, and drop the values (never show old ones)."""
        state = self.state["channels"][channel]
        if channel not in self._complained:
            self._complained.add(channel)
            self.log.warning("Pump %d: %s", channel, status)
        state["status"] = status
        for key in ("is_running", "is_standby", "actual_speed", "target_speed", "current", "power", "voltage", "operating_hours", "error_code"):
            state[key] = None

    def _poll(self, channel: int, slow: bool = False):
        unit, state = self._units[channel], self.state["channels"][channel]
        speed, current, power, running = unit.read_fast()
        if slow or self._polls[channel] % SLOW_EVERY == 0 or state["voltage"] is None:
            voltage, hours, error, standby, target = unit.read_slow()
            state["voltage"], state["operating_hours"], state["is_standby"], state["target_speed"] = voltage, hours, standby, target
            state["error_code"] = None if error in NO_ERROR else error
        self._polls[channel] += 1
        state["actual_speed"], state["current"], state["power"], state["is_running"] = speed, current, power, running
        if channel in self._complained:
            self._complained.discard(channel)
            self.log.info("Pump %d: reading again", channel)
        state["status"] = "ok"
        self._failures[channel] = 0

    def run(self):
        while self.running:
            for channel in range(len(self.pumps)):
                with self.lock:
                    if self._units[channel] is None:
                        if time.monotonic() >= self._next_try[channel]:
                            self._open(channel)
                        continue
                    try:
                        self._poll(channel)
                    except Exception as e:
                        self._failures[channel] += 1
                        self.log.debug("Pump %d: reading failed (%d of %d): %s", channel, self._failures[channel], self.attempts, e)
                        if self._failures[channel] >= self.attempts:
                            self._fail(channel, f"error: {e}")
            if self.sleep(self.poll_s):
                return

    def close(self):
        for unit in getattr(self, "_units", []):
            if unit is not None:
                try:
                    unit.close()
                except Exception as e:
                    self.log.debug("closing: %s", e)
        for transport in getattr(self, "_ports", {}).values():
            transport.close()

    # --- actions ---------------------------------------------------------------------------------
    def _unit(self, channel: int):
        if not 0 <= channel < len(self.pumps):
            raise ValueError(f"There is no pump {channel} (0 to {len(self.pumps) - 1})")
        if self._units[channel] is None:
            raise RuntimeError(f"Pump {channel} is not connected: {self.state['channels'][channel]['status']}")
        return self._units[channel]

    def _command(self, channel: int, change):
        """Sends a command, waits a moment, and reads the pump back so that the state shows the effect when the action returns."""
        with self.lock:
            unit = self._unit(channel)
            change(unit)
            self.sleep(self.pause_s * 3)
            self._poll(channel, slow=True)

    @action
    def start(self, channel: int):
        """Switches the pump on; the speed follows."""
        self._command(channel, lambda unit: unit.set_running(True))

    @action
    def stop(self, channel: int):
        """Switches the pump off; it runs down."""
        self._command(channel, lambda unit: unit.set_running(False))

    @action
    def set_speed(self, channel: int, speed: float):
        """The speed the pump runs at, in Hz (0 to max_speed)."""
        if not 0 <= speed <= self.max_speed:
            raise ValueError(f"The speed must be between 0 and {self.max_speed} Hz")
        self._command(channel, lambda unit: unit.set_target(speed))

    @action
    def set_standby(self, channel: int, is_standby: bool):
        """Switches the reduced-speed mode on or off."""
        self._command(channel, lambda unit: unit.set_standby(bool(is_standby)))
