# /// script
# requires-python = ">=3.11"
# dependencies = ["pyserial"]
# ///
# title: Pfeiffer DPG 202 / DigiLine gauges (RS-485)
# maker: Pfeiffer
# category: vacuum
"""CPT, PPT, RPT, HPT and MPT gauges, alone on RS-485 or behind a DPG 202.

Pfeiffer's digital gauges on RS-485, in the Pfeiffer Vacuum protocol (the telegrams the turbo pumps speak too): the DigiLine
gauges CPT, PPT, RPT, HPT and MPT, 100 and 200 series, on a USB-RS-485 adapter, or behind the DPG 202 control unit, whose USB
port passes the telegrams to the gauges (TPG 202 likely the same, as pylablib treats it; not checked). 9600 baud 8N1, telegrams
end with CR. Every gauge has an address (its address switch, 1 to 16; a DPG 202's inputs are 1 and 2): `gauges` lists the
addresses on `port`, or entries `{"port": "COM6", "address": 3}` for gauges on another port. Gauges on one port share it.
ActiveLine gauges (PKR 361, TPR 280, ...) have no RS-485: read them through a TPG controller (pfeiffer_tpg).

Every gauge is a channel: the pressure (parameter 740, always hPa in the gauge, = mbar in the state; 000000 is under range,
999999 over range), the error code (303: Err001 defective gauge, ... as `error_code`; an Err makes the reading `None` with the
status saying why, a Wrn only shows), the gauge's name (349, as `gauge`) and software version (312). Gauges with a sensor that
can be switched (the cold cathode of an MPT, the hot cathode of an HPT: parameter 041) have `is_on`, the others `None`;
`set_gauge_on` switches it. A gauge that does not answer does not stop the others: its channel says so and it is asked again every
`reconnect_s`. A lost port makes the device offline; it reconnects by itself.

`simulate` puts a fake bus in place of the port that answers telegrams (an MPT at the first address, a PPT at the second, ...),
so the driver's own encoding runs; `simulate_fault` makes the second gauge report Err001.

Written from Pfeiffer's manuals: DPG 202 operating instructions PG 0030 BEN/E (1605, telegram frame and the P:740 example),
MPT 200 / PPT 200 / CPT 200 / RPT 200 / HPT 200 operating instructions PG 0025 BEN/D (parameters, data types, error codes), and
the TPG 366's parameter table for under/over range (000000 / 999999, which the DigiLine manuals do not state). Ideas from pylablib's
Pfeiffer module (Alexey Shkarin, DPG202); no code taken. Untested on hardware."""

import math
import random
import threading
import time

from laborchestra import Device, action
from laborchestra.profiles import PressureSensor
from laborchestra.transport import ConnectionLost, Serial, Transport, TransportTimeout

SLOW_EVERY = 10  # polls between reads of the name, the version and the switch
PRESSURE, ERROR_CODE, SOFTWARE, NAME, SENSOR_ON = 740, 303, 312, 349, 41
# The parameters used here and their data types in the protocol: expo (u_expo_new, six digits: four of mantissa, 1000 = 1.000, and
# the exponent + 20), text (six characters), bool_new (one character, 0 or 1).
TYPES = {PRESSURE: "expo", ERROR_CODE: "text", SOFTWARE: "text", NAME: "text", SENSOR_ON: "bool_new"}
REFUSALS = {"NO_DEF": "the parameter does not exist", "_RANGE": "the value is out of range", "_LOGIC": "not allowed now"}
UNDERRANGE, OVERRANGE = "000000", "999999"
NO_ERROR = ("", "0", "000000", "no err", "noerr")
ERRORS = {"Err001": "defective gauge", "Err002": "defective memory", "Err003": "filament 1 defective", "Err004": "filament 2 defective",
          "Err005": "both filaments defective", "Wrn001": "filament 1 defective in auto mode"}


# --- the Pfeiffer Vacuum protocol (as in pfeiffer_turbo_pump.py, plus the types of the gauges) -----------------------------------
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
        raise ValueError(f"Not a reply from a gauge: {line!r}")
    if len(line) != 13 + int(line[8:10]):
        raise ValueError(f"A reply of the wrong length: {line!r}")
    if not line[-3:].isdigit() or int(line[-3:]) != sum(line[:-3].encode()) % 256:
        raise ValueError(f"Checksum wrong in {line!r}")
    return int(line[:3]), int(line[5:8]), line[10:-3]


def encode(kind: str, value) -> str:
    if kind == "bool":
        return "111111" if value else "000000"
    if kind == "bool_new":
        return "1" if value else "0"
    if kind == "real":
        return f"{round(float(value) * 100):06d}"
    if kind == "expo":
        value = float(value)
        if value <= 0:
            return UNDERRANGE
        exponent = math.floor(math.log10(value))
        mantissa = round(value / 10 ** exponent * 1000)
        if mantissa >= 10000:  # 9.9996 rounds up to 10.00
            mantissa, exponent = 1000, exponent + 1
        if not 0 <= exponent + 20 <= 99:
            raise ValueError(f"{value} cannot be written as u_expo_new")
        return f"{mantissa:04d}{exponent + 20:02d}"
    if kind == "text":
        return str(value)[:6].ljust(6)
    return f"{int(value):06d}"


def decode(kind: str, data: str):
    if kind == "bool":
        if data.strip("0") == "":
            return False
        if data.strip("1") == "":
            return True
        raise ValueError(f"Not a yes or no: {data!r}")
    if kind == "bool_new":
        if data not in ("0", "1"):
            raise ValueError(f"Not a yes or no: {data!r}")
        return data == "1"
    if kind == "int":
        return int(data)
    if kind == "real":
        return int(data) / 100
    if kind == "expo":
        if len(data) != 6 or not data.isdigit():
            raise ValueError(f"Not a number in u_expo_new: {data!r}")
        return int(data[:4]) / 1000 * 10 ** (int(data[4:]) - 20)
    return data.strip()


class _Gauge:
    """A gauge at an address of an RS-485 bus. Several share one transport, whose lock keeps their telegrams apart."""

    def __init__(self, transport, address: int):
        self._t, self.address = transport, address

    def ask(self, parameter: int, value=None):
        """A parameter's value (or, with `value`, set it). No answer: TransportTimeout; a refusal: ValueError."""
        kind = TYPES[parameter]
        data = "=?" if value is None else encode(kind, value)
        with self._t.lock:
            for attempt in range(3):
                try:
                    reply = self._t.query(telegram(self.address, parameter, data))
                    while True:
                        address, number, got = answer(reply)
                        if (address, number) == (self.address, parameter):
                            break
                        reply = self._t.read()  # a late reply of another request on the bus: not ours
                except ValueError as e:
                    if "Checksum" in str(e) and attempt < 2:  # a telegram garbled on the line: ask again
                        continue
                    raise OSError(str(e)) from None
                if got in REFUSALS:
                    raise ValueError(f"The gauge at address {self.address} refused parameter {parameter:03d}: {REFUSALS[got]}")
                if parameter == PRESSURE and got in (UNDERRANGE, OVERRANGE):
                    return got
                return decode(kind, got)


def _blank():
    return {"pressure": None, "status": "connecting", "gauge": None, "software_version": None, "error_code": None, "is_on": None}


class PfeifferDpg(Device):
    """Pfeiffer DigiLine gauges on RS-485 (directly, or through a DPG 202), one channel per gauge. Pressures in mbar."""

    profiles = [PressureSensor]

    port: str = ""  # e.g. "COM5" (the DPG 202's USB port, or a USB-RS-485 adapter); not needed when simulating
    option_choices = {"port": "serial_ports"}
    gauges = [1]  # the gauges' addresses on `port` (1 to 16; a DPG 202's inputs are 1 and 2), or {"port": "COM6", "address": 3} for a gauge on another port
    baudrate = 9600
    simulate = False  # no hardware: a fake bus with gauges whose pressures drift
    simulate_fault = False  # with `simulate`: the second gauge reports Err001 (defective gauge)
    poll_s = 1.0
    pause_s = 0.02  # between two telegrams on a bus
    timeout_s = 0.5  # a gauge that has not answered by then is not there (or busy)
    attempts = 3  # failed polls in a row before a channel reports an error
    reconnect_s = 10.0  # how often a gauge that does not answer is looked for again

    state = {"simulated": False, "status": "starting", "channels": []}

    def _entries(self) -> list[tuple[str, int]]:
        entries = []
        for g in self.gauges:
            if isinstance(g, dict):
                port, address = g.get("port") or self.port, g.get("address", 1)
            else:
                port, address = self.port, g
            if not isinstance(address, int) or isinstance(address, bool) or not 1 <= address <= 999:
                raise ValueError(f"A gauge's address is a number from 1 to 16 (the address switch): {g!r}")
            if not port and not self.simulate:
                raise ValueError("Set the option 'port' (e.g. COM5), or 'simulate' to run without hardware")
            entries.append((port or "simulated", address))
        if not entries:
            raise ValueError("The option 'gauges' lists no gauge (their addresses, e.g. [1, 2])")
        return entries

    def connect(self):
        self.state["simulated"] = self.simulate
        entries = self._entries()
        self._ports = {}  # port name -> transport, shared by the gauges on that bus
        if self.simulate:
            names = ["MPT200", "PPT200", "RPT200", "CPT200", "HPT200"]  # six characters, as parameter 349 is a string of six (a guess at the spelling)
            addresses = {a for _, a in entries}
            fake = _FakeBus({a: names[i % len(names)] for i, a in enumerate(sorted(addresses))}, self.simulate_fault, **self._line())
            self._ports = {p: fake for p, _ in entries}
        for port in {p for p, _ in entries}:
            if port not in self._ports:
                self._ports[port] = self._open_port(port)
            self._ports[port].open()  # a port that cannot be opened: ConnectionLost, the device is offline and tries again
        self._gauges = [_Gauge(self._ports[p], a) for p, a in entries]
        self._found = [False] * len(entries)
        self._has_switch = [None] * len(entries)  # unknown until asked; False once a gauge says it has no parameter 041
        self._failures, self._polls = [0] * len(entries), [0] * len(entries)
        self._next_try = [0.0] * len(entries)
        self._complained: dict[int, str] = {}  # channel -> what is in the log already
        self.state["channels"] = [_blank() for _ in entries]
        for channel in range(len(entries)):
            self._look_for(channel)

    def _line(self) -> dict:
        return dict(timeout=self.timeout_s, termination="\r", read_termination="\r", min_interval=self.pause_s)

    def _open_port(self, name: str):
        return Serial(name, self.baudrate, **self._line())

    # --- reading ---------------------------------------------------------------------------------
    def _say(self, channel: int, problem: str | None) -> None:
        """Logs a channel's problem once (and that it is gone)."""
        if problem is None:
            if self._complained.pop(channel, None) is not None:
                self.log.info("Gauge %d: reading again", channel)
        elif self._complained.get(channel) != problem:
            self._complained[channel] = problem
            self.log.warning("Gauge %d (address %d): %s", channel, self._gauges[channel].address, problem)

    def _look_for(self, channel: int) -> None:
        """Reads the gauge's name, version and switch; a gauge that does not answer is looked for again later."""
        gauge = self._gauges[channel]
        try:
            name, version = gauge.ask(NAME), gauge.ask(SOFTWARE)
        except ConnectionLost:
            raise
        except (TransportTimeout, OSError, ValueError) as e:
            self._next_try[channel] = time.monotonic() + self.reconnect_s
            reason = f"no answer at address {gauge.address}" if isinstance(e, TimeoutError) else str(e)
            with self.lock:
                self.state["channels"][channel] = {**_blank(), "status": f"not connected: {reason}"}
                self._update_status()
            self._say(channel, f"not connected: {reason}")
            return
        self._found[channel] = True
        with self.lock:
            self.state["channels"][channel].update(gauge=name, software_version=version)
        self._read_switch(channel)
        self._poll(channel)

    def _read_switch(self, channel: int) -> None:
        if self._has_switch[channel] is False:
            return
        try:
            is_on = self._gauges[channel].ask(SENSOR_ON)
            self._has_switch[channel] = True
        except ValueError:  # NO_DEF: a gauge without a sensor to switch
            self._has_switch[channel], is_on = False, None
        with self.lock:
            self.state["channels"][channel]["is_on"] = is_on

    def _poll(self, channel: int) -> None:
        gauge = self._gauges[channel]
        if self._polls[channel] % SLOW_EVERY == SLOW_EVERY - 1:
            name = gauge.ask(NAME)
            with self.lock:
                self.state["channels"][channel]["gauge"] = name
            self._read_switch(channel)
        self._polls[channel] += 1
        raw, code = gauge.ask(PRESSURE), gauge.ask(ERROR_CODE)
        code = None if code.lower() in NO_ERROR else code
        if code and code.startswith("Err"):
            status, pressure = f"error: {code} ({ERRORS.get(code, 'see the manual')})", None
        elif raw == UNDERRANGE:
            status, pressure = "underrange", None
        elif raw == OVERRANGE:
            status, pressure = "overrange", None
        else:
            status, pressure = "ok", raw  # hPa = mbar
        with self.lock:
            self.state["channels"][channel].update(pressure=pressure, status=status, error_code=code)
            self._update_status()
        self._failures[channel] = 0
        self._say(channel, f"reports {code} ({ERRORS.get(code, 'see the manual')})" if code else None)

    def _update_status(self) -> None:
        channels = self.state["channels"]
        self.state["status"] = "ok" if all(c["status"] in ("ok", "underrange", "overrange") for c in channels) else "check gauges"

    def run(self):
        while self.running:
            for channel in range(len(self._gauges)):
                if not self.running:
                    return
                if not self._found[channel]:
                    if time.monotonic() >= self._next_try[channel]:
                        self._look_for(channel)
                    continue
                try:
                    self._poll(channel)
                except ConnectionLost:
                    raise  # the port is gone: offline, and the framework reconnects
                except (TransportTimeout, OSError, ValueError) as e:
                    self._failures[channel] += 1
                    self.log.debug("Gauge %d: reading failed (%d of %d): %s", channel, self._failures[channel], self.attempts, e)
                    if self._failures[channel] >= self.attempts:
                        problem = f"no answer at address {self._gauges[channel].address}" if isinstance(e, TimeoutError) else str(e)
                        with self.lock:  # never the old values
                            self.state["channels"][channel].update(pressure=None, status=f"error: {problem}")
                            self._update_status()
                        self._say(channel, problem)
            if self.sleep(self.poll_s):
                return

    def close(self):
        for transport in set(getattr(self, "_ports", {}).values()):
            transport.close()

    # --- actions ---------------------------------------------------------------------------------
    @action
    def set_gauge_on(self, channel: int, is_on: bool):
        """Switches the gauge's cold or hot cathode sensor on or off (MPT, HPT; parameter 041). A gauge without one is refused."""
        if not 0 <= channel < len(self._gauges):
            raise ValueError(f"There is no gauge {channel} (channels 0 to {len(self._gauges) - 1})")
        if not self._found[channel]:
            raise RuntimeError(f"Gauge {channel} is not connected: {self.state['channels'][channel]['status']}")
        gauge = self._gauges[channel]
        if self._has_switch[channel] is False:
            raise ValueError(f"Gauge {channel} ({self.state['channels'][channel]['gauge']}) has no sensor that can be switched on or off")
        try:
            gauge.ask(SENSOR_ON, bool(is_on))
        except ValueError as e:
            if "does not exist" in str(e):
                self._has_switch[channel] = False
                raise ValueError(f"Gauge {channel} ({self.state['channels'][channel]['gauge']}) has no sensor that can be switched on or off") from None
            raise
        self._read_switch(channel)


class _FakeBus(Transport):
    """Gauges on an RS-485 bus that is not there, for `simulate` and the tests: they answer the telegrams of the Pfeiffer Vacuum
    protocol at their addresses (others stay silent), MPT and HPT have a sensor to switch, and `garble` spoils the checksum of that
    many replies."""

    def __init__(self, names: dict[int, str], fault: bool = False, **kw):
        super().__init__(**kw)
        self.gauges = {a: {"name": n, "on": True, "error": "000000"} for a, n in names.items()}
        if fault and len(names) > 1:
            self.gauges[sorted(names)[1]]["error"] = "Err001"
        self.garble = 0
        self.lost = False  # the adapter was unplugged
        self.received: list[str] = []
        self._out, self._start, self._mutex = b"", time.monotonic(), threading.Lock()

    def _open(self):
        if self.lost:
            raise ConnectionLost("Cannot open the port: it is gone")

    def _close(self): pass

    def hpa(self, address: int) -> float:
        i = sorted(self.gauges).index(address)
        t = time.monotonic() - self._start
        return 1e-6 * 10 ** (i + 0.3 * math.sin(t / 30 + i)) * (1 + random.gauss(0, 0.01))

    def _reply(self, address: int, parameter: int, data: str) -> None:
        line = telegram(address, parameter, data)  # a reply carries data, so its action is 1
        if self.garble:
            self.garble -= 1
            line = line[:-3] + ("001" if line[-3:] != "001" else "002")
        with self._mutex:
            self._out += (line + "\r").encode()

    def _send(self, data: bytes) -> None:
        if self.lost:
            raise OSError("the port is gone")
        text = data.decode().strip()
        self.received.append(text)
        address, parameter, value = answer(text)
        gauge = self.gauges.get(address)
        if gauge is None:
            return  # nobody at that address
        switchable = gauge["name"].startswith(("MPT", "HPT"))
        if parameter not in TYPES or (parameter == SENSOR_ON and not switchable):
            self._reply(address, parameter, "NO_DEF")
        elif value != "=?":
            if parameter != SENSOR_ON or value not in ("0", "1"):
                self._reply(address, parameter, "_RANGE" if parameter == SENSOR_ON else "_LOGIC")
            else:
                gauge["on"] = value == "1"
                self._reply(address, parameter, value)
        elif parameter == PRESSURE:
            p = self.hpa(address)
            self._reply(address, parameter, UNDERRANGE if not gauge["on"] and p < 1e-4 else encode("expo", p))  # the Pirani alone
        elif parameter == SENSOR_ON:
            self._reply(address, parameter, encode("bool_new", gauge["on"]))
        else:
            self._reply(address, parameter, {ERROR_CODE: gauge["error"], SOFTWARE: "010100", NAME: gauge["name"]}[parameter])

    def _recv_some(self, timeout: float) -> bytes:
        if self.lost:
            raise OSError("the port is gone")
        with self._mutex:
            data, self._out = self._out, b""
        if not data:
            time.sleep(min(timeout, 0.01))
        return data
