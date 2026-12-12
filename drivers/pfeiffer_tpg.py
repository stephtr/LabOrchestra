# /// script
# requires-python = ">=3.11"
# dependencies = ["pyserial"]
# ///
# title: Pfeiffer TPG 26x / 36x / 256 A gauge controller
# maker: Pfeiffer
# category: vacuum
"""TPG 261, 262, 361, 362, 366 and the MaxiGauge TPG 256 A; serial port.

Pfeiffer vacuum gauge controllers on a serial port, in their mnemonics protocol (three-letter commands, `ACK`, `ENQ`):
SingleGauge and DualGauge TPG 261 and 262, TPG 361 and 362, the TPG 366 (six gauges), and the MaxiGauge TPG 256 A (six gauges).
9600 baud 8N1 unless the option `baudrate` says otherwise (the TPG 36x's USB port can be set faster; RS-485 stays at 9600). `port`
may also be `socket://host:port` for a serial-to-Ethernet gateway. The MaxiGauge's addressed RS-485 mode is not supported.

Which controller it is, the driver finds out: a TPG 36x answers `AYT` with its type and serial number; otherwise six gauges in
`TID` make a MaxiGauge, two a TPG 26x. The option `controller` skips the guess.

The TPG 26x and 36x are put into continuous mode (`COM,1`) and send one line per second, a status and a pressure per gauge. The
MaxiGauge has no continuous mode: it is asked (`PR1` ... `PR6`) every `poll_s`. Any character sent to a controller in continuous
mode stops its lines, so after each exchange (an action, the refresh below) the driver starts them again.

Pressures are in mbar whatever the controller shows: Torr, Pa, micron (mTorr) and hPa are converted; volts (a TPG 36x can show
the gauges' measurement voltages) are an error that names the unit, as is an unknown unit. A reading that is not valid (under
range, over range, sensor error, gauge off) is `None` with the status saying why, never 0. Sockets without a gauge at the end of
the line are left out; an empty socket between two gauges stays a channel with the status "no sensor", so the numbering does not
change. If the controller falls silent the driver says so once and starts it again.

Every `refresh_s` (and when the controller is started) the driver reads the unit (someone may change it on the front panel), the
gauge types (`TID`, as `gauge` per channel), which gauges are switched on (`SEN`, `is_on`; `None` for a gauge the controller
cannot switch, such as a Pirani), the switching relays (`SPS`, `relays`), and the controller's own error list (`RES` on a TPG
26x/36x, `ERR` on the MaxiGauge, as `errors` with the manuals' wording; logged once when it changes). `set_gauge_on` switches a
cold or hot cathode gauge on or off. The relays' thresholds are not read or set.

`simulate` answers the protocol itself (a fake controller: `simulate_controller` says which, `channel_count` how many gauges,
`simulate_fault` gives gauge 2 a sensor error), so the driver's own parsing runs.

Written from Pfeiffer's manuals: TPG 261 operating instructions BG 805 195 BE/B (2004-08), TPG 361/362 communication protocol
BG 5510 BEN/D (2018-08), TPG 366 communication protocol BG 5511 BEN, MaxiGauge TPG 256 A operating manual BG 805 186 BE/B
(2005-07). Ideas from pylablib's Pfeiffer module (Alexey Shkarin); no code taken. Tested with the TPG 26x and 36x protocol on a
real controller before the changes of 2026-12-12; the MaxiGauge, `set_gauge_on`, relays and errors are untested on hardware."""

import math
import random
import threading
import time
from contextlib import contextmanager

from laborchestra import Device, action
from laborchestra.profiles import PressureSensor
from laborchestra.transport import ConnectionLost, Serial, Transport, TransportError, TransportTimeout

STATUS = ["ok", "underrange", "overrange", "error", "off", "no sensor", "identification error"]
ACK, NAK, ENQ, ETX = "\x06", "\x15", b"\x05", b"\x03"
# The controller's serial line: commands end with CR LF, and so do its lines. It needs a moment between a command and the ENQ
# that asks for its answer.
LINE = dict(timeout=2.0, termination="\r\n", read_termination="\n", min_interval=0.05)
MAXIGAUGE, TPG26X, TPG36X = "TPG 256 A", "TPG 26x", "TPG 36x"

# UNI: the unit the controller shows pressures in, and the factor to mbar. The TPG 26x and the MaxiGauge (2005 manual) know 0 to 2,
# the TPG 36x 0 to 5; the numbers mean the same everywhere. 0 is "mbar/bar" in the manuals: the interface sends mbar.
TORR = 1.33322368  # mbar (101325 Pa / 760)
UNITS = {0: ("mbar", 1.0), 1: ("Torr", TORR), 2: ("Pa", 0.01), 3: ("micron", TORR / 1000), 4: ("hPa", 1.0), 5: ("V", None)}

# The answer to an ENQ after a refused command (the error word of ERR on a TPG 26x/36x).
ERROR_WORD = {"1000": "controller error (see the front panel)", "0100": "no hardware", "0010": "inadmissible parameter", "0001": "syntax error"}

# RES: the list of present errors. TPG 26x, 362 and 366 share the numbers (3 is "EPROM" on the 26x, "FLASH" on the 36x); from 9
# on, two per gauge: an error, then an identification error. The TPG 361 numbers differently.
RES_ERRORS = {1: "watchdog has responded", 2: "task fail error", 3: "FLASH error", 4: "RAM error", 5: "EEPROM error",
              6: "display error", 7: "A/D converter error", 8: "UART error"}
RES_ERRORS_361 = {1: "watchdog has responded", 2: "task fail error", 5: "FLASH error", 6: "RAM error", 7: "EEPROM error",
                  9: "display error", 10: "A/D converter error", 11: "gauge error (filament rupture or no supply)", 12: "gauge identification error"}
# ERR of the MaxiGauge: two bit fields, the gauges' errors and the controller's.
MAXI_SYSTEM_BITS = {1: "watchdog has responded", 2: "task fail error", 4: "IDCX idle error", 8: "stack overflow error",
                    16: "EPROM error", 32: "RAM error", 64: "EEPROM error", 128: "key error", 16384: "no hardware", 32768: "fatal error"}
COMMUNICATION_BITS = 4096 | 8192  # syntax error, inadmissible parameter: about a command, which its caller hears of already


class Refused(OSError):
    """The controller answered a command with NAK."""


class UnitError(ValueError):
    """The controller shows something that is not a pressure (volts) or a unit we do not know."""


def gauge_error(number: int, identification: bool) -> str:
    what = "identification error" if identification else "error (filament rupture or no supply)"
    return f"gauge {number} (channel {number - 1}): {what}"


def res_errors(model: str, reply: str) -> list[tuple[str, bool]]:
    """RES's list of codes as (text, is about a gauge)."""
    errors = []
    for field in reply.split(","):
        field = field.strip()
        if not field or not field.isdigit() or int(field) == 0:
            continue
        code = int(field)
        if model == "TPG 361":
            errors.append((RES_ERRORS_361.get(code, f"error {code}"), code in (11, 12)))
        elif code >= 9:
            errors.append((gauge_error((code - 9) // 2 + 1, (code - 9) % 2 == 1), True))
        elif code == 3 and model == TPG26X:
            errors.append(("EPROM error", False))
        else:
            errors.append((RES_ERRORS.get(code, f"error {code}"), False))
    return errors


def maxigauge_errors(reply: str) -> list[tuple[str, bool]]:
    """ERR of the MaxiGauge: "sensors,system" (the order of the manual's table; a guess where the manual is not explicit)."""
    fields = [f.strip() for f in reply.split(",")]
    if len(fields) != 2 or not all(f.isdigit() for f in fields):
        raise ValueError(f"Unexpected error status from the MaxiGauge: {reply!r}")
    sensors, system = int(fields[0]), int(fields[1]) & ~COMMUNICATION_BITS
    errors = []
    for k in range(6):
        if sensors & (1 << k):
            errors.append((gauge_error(k + 1, False).replace(" (filament rupture or no supply)", " (measurement)"), True))
        if sensors & (512 << k):
            errors.append((gauge_error(k + 1, True), True))
    errors += [(text, False) for bit, text in MAXI_SYSTEM_BITS.items() if system & bit]
    return errors


def parse_gauge(text: str) -> tuple[str | None, bool]:
    """A TID entry: (the gauge's type, the socket is empty). "noSEn"/"noSENSOR"/"no Sensor" is an empty socket, "noid"/"noIDENT"/
    "no Ident" a gauge that could not be identified."""
    word = text.strip()
    squeezed = word.replace(" ", "").lower()
    if not word or squeezed.startswith("nosen"):
        return None, True
    if squeezed.startswith("noid"):
        return None, False
    return word, False


def parse_readings(text: str) -> list[tuple[str, float]]:
    """A continuous line or a PRx/PRX reply: status,pressure[,status,pressure...] in the controller's unit."""
    fields = text.split(",")
    if len(fields) < 2 or len(fields) % 2:
        raise ValueError(f"Unexpected line from the controller: {text!r}")
    try:
        return [(STATUS[int(s)] if 0 <= int(s) < len(STATUS) else f"status {s.strip()}", float(p)) for s, p in zip(fields[::2], fields[1::2])]
    except ValueError:
        raise ValueError(f"Unexpected line from the controller: {text!r}") from None


class PfeifferTpg(Device):
    """Pfeiffer gauge controllers (TPG 26x, 36x, MaxiGauge TPG 256 A). Pressures in mbar."""

    profiles = [PressureSensor]

    port: str = ""  # e.g. "COM4"; not needed when simulating
    option_choices = {"port": "serial_ports", "controller": "controllers"}
    baudrate = 9600
    controller = ""  # "" asks the controller; or "TPG 26x", "TPG 36x", "TPG 256 A"
    simulate = False  # no hardware: a fake controller that answers the protocol, with pressures that drift and wiggle
    simulate_controller = "TPG 362"  # with `simulate`: TPG 261, 262, 361, 362, 366 or 256 A
    channel_count = 2  # with `simulate`: how many gauges; with hardware the controller says
    simulate_fault = False  # with `simulate`: gauge 2 reports a sensor error, to see how the dashboard copes
    silence_s = 5.0  # no line for this long: the controller is started again
    poll_s = 1.0  # MaxiGauge: how often the pressures are asked for
    refresh_s = 10.0  # how often unit, gauge types, on/off, relays and errors are read (this interrupts the continuous lines briefly)

    state = {"simulated": False, "status": "starting", "controller": None, "serial_number": None, "firmware": None,
             "display_unit": None, "errors": [], "relays": [], "channels": []}

    @staticmethod
    def controllers():
        return [("", "Find out (ask the controller)"), (TPG26X, "TPG 261 / 262"), (TPG36X, "TPG 361 / 362 / 366"), (MAXIGAUGE, "MaxiGauge TPG 256 A")]

    # --- the serial line -------------------------------------------------------------------------
    def _open_port(self):
        return Serial(self.port, self.baudrate, **LINE)

    def _send(self, command: str) -> None:
        """A command, which the controller acknowledges (ACK) or refuses (NAK, then Refused with its reason)."""
        with self._port.lock:
            self._port.flush_input()  # continuous lines that nobody read
            self._port.write(command)
            for _ in range(4):  # a continuous line that was on its way when the command went out may come first
                answer = self._port.read()
                if answer.strip() == ACK:
                    return
                if answer.strip() == NAK:
                    raise Refused(f"The controller refused '{command}'{self._refusal()}")
            raise OSError(f"The controller answered '{command}' with {answer!r}")

    def _refusal(self) -> str:
        try:
            self._port.write_raw(ENQ)  # without a valid request the controller sends its error word
            word = self._port.read().strip()
        except TransportTimeout:
            return ""
        return f": {ERROR_WORD.get(word, word)}" if word else ""

    def _request(self, command: str) -> str:
        """The answer to a command: the controller sends it after an ENQ."""
        with self._port.lock:
            self._send(command)
            self._port.write_raw(ENQ)
            return self._port.read().strip()

    def _optional(self, command: str) -> str | None:
        """A request that an older controller may not know: None if it refuses (asked once, not again)."""
        if command in self._unsupported:
            return None
        try:
            return self._request(command)
        except Refused as e:
            self._unsupported.add(command)
            self.log.info("%s; not asked again", e)
            return None

    @contextmanager
    def _commands(self):
        """Commands between the continuous lines: any character stops them, so they are started again afterwards."""
        with self._port.lock:
            try:
                yield
            finally:
                if self._continuous and self._port.is_open:
                    try:
                        self._send("COM,1")
                    except (TransportError, OSError) as e:
                        self.log.debug("continuous mode not started again: %s (the silence watchdog will)", e)

    # --- what the controller is and says ---------------------------------------------------------
    def _identify(self) -> str:
        wanted = self.controller.replace(" ", "").upper()
        if wanted and ("256" in wanted or "MAXI" in wanted):
            return MAXIGAUGE
        if wanted.startswith("TPG2"):
            return TPG26X
        try:
            reply = self._request("AYT")  # TPG 36x: type, model number, serial number, firmware, hardware
        except Refused:
            reply = ""
        if reply.upper().startswith("TPG"):
            fields = [f.strip() for f in reply.split(",")]
            self.state["serial_number"] = fields[2] if len(fields) > 2 else None
            self.state["firmware"] = fields[3] if len(fields) > 3 else None
            return "TPG " + fields[0][3:].strip()
        if wanted.startswith("TPG3"):
            return TPG36X
        return MAXIGAUGE if len(self._request("TID").split(",")) == 6 else TPG26X

    def _refresh(self) -> None:
        """Unit, gauge types, on/off, relays and errors; call inside `_commands` (or while starting the controller)."""
        unit = self._request("UNI")
        if not unit.isdigit() or int(unit) not in UNITS or UNITS[int(unit)][1] is None:
            name = UNITS[int(unit)][0] if unit.isdigit() and int(unit) in UNITS else unit
            raise UnitError(f"The controller shows readings in unit {unit} ({name}), which is not a pressure this driver can convert; "
                            "set it to mbar, hPa, Torr, Pa or micron (UNI on its front panel)")
        self._unit = int(unit)
        tid = self._optional("TID")
        if tid is not None:
            parsed = [parse_gauge(t) for t in tid.split(",")] if tid else []
            self._gauges, self._empty = [g for g, _ in parsed], {i for i, (_, empty) in enumerate(parsed) if empty}
        sen = self._optional("SEN")
        if sen is not None:
            self._switch = [int(v) if v.strip().isdigit() else 0 for v in sen.split(",")] if sen else []
        sps = self._optional("SPS")
        relays = [v.strip() == "1" for v in sps.split(",")] if sps else []
        if self._model == MAXIGAUGE:
            reply = self._optional("ERR")
            errors = maxigauge_errors(reply) if reply else []
        else:
            reply = self._optional("RES")
            errors = res_errors(self._model, reply) if reply else []
        with self.lock:
            self.state["display_unit"] = UNITS[self._unit][0]
            self.state["relays"] = relays
            self._report_errors(errors)
            for i, channel in enumerate(self.state["channels"]):
                channel["gauge"], channel["is_on"] = self._gauge(i), self._is_on(i)

    def _report_errors(self, errors: list[tuple[str, bool]]) -> None:
        texts = [t for t, _ in errors]
        if texts != self.state["errors"]:
            if texts:
                self.log.warning("The controller reports: %s", "; ".join(texts))
            elif self.state["errors"]:
                self.log.info("The controller reports no more errors")
        self.state["errors"] = texts
        self._controller_error = any(not about_gauge for _, about_gauge in errors)
        self._update_status()

    def _gauge(self, i: int) -> str | None:
        return self._gauges[i] if i < len(self._gauges) else None

    def _is_on(self, i: int) -> bool | None:
        """SEN: 0 cannot be switched (None), 1 off, 2 on."""
        code = self._switch[i] if i < len(self._switch) else 0
        return None if code == 0 else code == 2

    def _start_controller(self) -> None:
        # The controller may already be sending when we connect, and then the answer to the first command arrives late: try again.
        last = None
        for _ in range(3):
            try:
                with self._port.lock:
                    self._continuous = False
                    self._model = self._identify()
                    self.state["controller"] = self._model
                    self._refresh()
                    if self._model != MAXIGAUGE:
                        try:
                            self._send("COM,1")  # continuous mode, one line per second
                            self._continuous = True
                        except Refused as e:
                            self.log.info("%s; asking for the pressures instead", e)
                return
            except (ValueError, ConnectionLost):
                raise  # a unit that is not a pressure is the user's to change; a lost port makes the device offline
            except Exception as e:
                last = e
        if isinstance(last, TimeoutError):
            raise TransportTimeout(f"The pressure controller does not answer ({last})")
        raise OSError(f"The pressure controller does not start ({last})")

    # --- device ----------------------------------------------------------------------------------
    def connect(self):
        self.state["simulated"] = self.simulate
        self._unsupported, self._gauges, self._empty, self._switch = set(), [], set(), []
        self._unit, self._model, self._continuous, self._controller_error, self._silent = 0, TPG26X, False, False, False
        if self.simulate:
            self._port = _FakeTpg(self.simulate_controller, self.channel_count, self.simulate_fault, **LINE)
        else:
            if not self.port:
                raise ValueError("Set the option 'port' (e.g. COM4), or 'simulate' to run without hardware")
            self._port = self._open_port()
        self._port.open()
        self._start_controller()

    def _update_status(self) -> None:
        channels = self.state["channels"]
        if self._controller_error:
            self.state["status"] = "controller error"
        elif self._silent:
            self.state["status"] = "no data"
        elif channels:
            self.state["status"] = "ok" if all(c["status"] in ("ok", "no sensor", "off") for c in channels) else "check gauges"

    def _publish(self, readings) -> None:
        """readings: [(status, pressure in the controller's unit)]; a pressure only counts when the status is ok. Empty sockets at the
        end are no channels."""
        factor = UNITS[self._unit][1]
        channels = []
        for i, (status, value) in enumerate(readings):
            if i in self._empty:
                status = "no sensor"
            channels.append({"pressure": value * factor if status == "ok" else None, "status": status, "gauge": self._gauge(i), "is_on": self._is_on(i)})
        while len(channels) > 1 and channels[-1]["status"] == "no sensor":
            channels.pop()
        with self.lock:
            self.state["channels"] = channels
            self._silent = False
            self._update_status()

    def _next_readings(self):
        """The next continuous line, or the answers to PR1 ... PRn; TransportTimeout when there is nothing."""
        if not self._continuous:
            count = len(self._gauges) or (6 if self._model == MAXIGAUGE else 2)
            with self._port.lock:
                return [parse_readings(self._request(f"PR{n}"))[0] for n in range(1, count + 1)]
        while True:
            line = self._port.read(0.25).strip()  # short waits keep stopping responsive; a partial line is kept
            if line and line not in (ACK, NAK):
                return parse_readings(line)

    def run(self):
        silent_since, complained, problem = time.monotonic(), False, None
        next_refresh = time.monotonic() + self.refresh_s
        while self.running:
            if time.monotonic() >= next_refresh:
                next_refresh = time.monotonic() + self.refresh_s
                try:
                    with self._commands():
                        self._refresh()
                except (UnitError, ConnectionLost):
                    raise
                except (TransportError, OSError, ValueError) as e:
                    self.log.debug("refresh: %s", e)  # whether the controller is there, the readings say
            try:
                self._publish(self._next_readings())
                if complained:
                    self.log.info("The controller sends readings again")
                silent_since, complained, problem = time.monotonic(), False, None
                if not self._continuous and self.sleep(self.poll_s):
                    return
                continue
            except TransportTimeout:
                if not self.running:
                    break
            except (Refused, ValueError) as e:  # a garbled line, or a request the controller does not take: said once
                if str(e) != problem:
                    self.log.warning("%s", e)
                    problem = str(e)
                if isinstance(e, Refused):
                    self.sleep(1)
                continue
            if time.monotonic() - silent_since > self.silence_s:
                if not complained:  # say it once, not at every attempt
                    self.log.warning("The controller is silent; starting it again")
                    complained = True
                    with self.lock:
                        self._silent = True
                        self._update_status()
                        for channel in self.state["channels"]:
                            channel["pressure"], channel["status"] = None, "error"
                try:
                    self._start_controller()
                except ConnectionLost:
                    raise
                except OSError as e:
                    self.log.debug("%s", e)
                    self.sleep(1)
                silent_since = time.monotonic()

    def close(self):
        port = getattr(self, "_port", None)
        if port is None:
            return
        try:
            if self._continuous and port.is_open:
                port.write_raw(ETX)  # any character ends the continuous lines; ETX also clears the controller's input
        except TransportError:
            pass  # the port is gone already
        finally:
            port.close()

    # --- actions ---------------------------------------------------------------------------------
    @action
    def set_gauge_on(self, channel: int, is_on: bool):
        """Switches a gauge on or off (cold and hot cathode gauges: IKR, PKR, PBR, IMR). A gauge the controller cannot switch, such as
        a Pirani, is refused."""
        with self._commands():
            sen = self._request("SEN")
            codes = [int(v) if v.strip().isdigit() else 0 for v in sen.split(",")] if sen else []
            if not 0 <= channel < len(codes):
                raise ValueError(f"There is no gauge {channel} (channels 0 to {len(codes) - 1})")
            if codes[channel] == 0:
                gauge = self._gauge(channel)
                raise ValueError(f"Gauge {channel}{f' ({gauge})' if gauge else ''} cannot be switched on or off: the controller says so")
            values = [0] * len(codes)  # 0: leave as it is
            values[channel] = 2 if is_on else 1
            reply = self._request("SEN," + ",".join(map(str, values)))
            self._switch = [int(v) if v.strip().isdigit() else 0 for v in reply.split(",")] if reply else codes
        with self.lock:
            if channel < len(self.state["channels"]):
                self.state["channels"][channel]["is_on"] = self._is_on(channel)


class _FakeTpg(Transport):
    """A gauge controller that is not there, for `simulate` and the tests: answers the mnemonics protocol (ACK or NAK, the answer
    after ENQ), sends a line every `line_s` in continuous mode and stops at the next character it receives, as the manuals say.
    Pressures drift and wiggle; a Pirani (TPR) cannot be switched off, the others can."""

    TYPES = ["PKR", "TPR", "IKR9", "PBR", "CMR", "IMR"]

    def __init__(self, model: str = "TPG 362", channels: int = 2, fault: bool = False, **kw):
        super().__init__(**kw)
        self.model = model if model.startswith("TPG") else f"TPG {model}"
        self.maxi = "256" in self.model
        self.series36 = self.model.startswith("TPG 36")
        slots = 6 if self.maxi or self.model == "TPG 366" else 2
        self.gauges = [self.TYPES[i] if i < channels else None for i in range(slots)]
        self.on = [True] * slots
        self.fault = fault
        self.unit = 4 if self.series36 else 0
        self.line_s = 1.0
        self.received: list[str] = []  # the commands, for tests
        self._continuous, self._next, self._out, self._answer = False, 0.0, b"", "0000"
        self._start = time.monotonic()
        self._mutex = threading.Lock()

    def _open(self): pass
    def _close(self): pass

    def _line(self, text: str) -> None:
        with self._mutex:
            self._out += (text + "\r\n").encode()

    def reading(self, i: int) -> tuple[int, float]:
        """(status, value in the display unit) of socket i."""
        if self.gauges[i] is None:
            return 5, 2.0e-2
        if not self.on[i]:
            return 4, 0.0
        if self.fault and i == 1:
            return 3, 0.0
        t = time.monotonic() - self._start
        mbar = 1e-6 * 10 ** (i + 0.3 * math.sin(t / 30 + i)) * (1 + random.gauss(0, 0.01))
        return 0, mbar / UNITS[self.unit][1] if UNITS[self.unit][1] else 5.0

    def _pairs(self, sockets) -> str:
        return ",".join(f"{s},{v:.4E}" for s, v in (self.reading(i) for i in sockets))

    def _switchable(self, i: int) -> bool:
        return self.gauges[i] not in (None, "TPR", "CMR")

    def _answer_to(self, cmd: str, args: list[str]) -> str | None:
        """The text an ENQ will get, or None for a NAK."""
        n = len(self.gauges)
        if cmd == "UNI":
            if args:
                self.unit = int(args[0])
            return str(self.unit)
        if cmd == "TID":
            empty = "no Sensor" if self.maxi else "noSENSOR" if self.series36 else "noSEn"
            return ",".join(g or empty for g in self.gauges)
        if cmd == "SEN":
            if args:
                if len(args) != n:
                    return None  # as many values as the controller has gauges
                for i, a in enumerate(args):
                    if a.strip() in ("1", "2") and self._switchable(i):
                        self.on[i] = a.strip() == "2"
            return ",".join(str(2 if self.on[i] else 1) if self._switchable(i) else "0" for i in range(n))
        if cmd == "SPS":
            relays = 6 if n == 6 else 4
            return ",".join("1" if self.reading(k % n)[0] == 0 and self.reading(k % n)[1] * (UNITS[self.unit][1] or 1) < 1e-5 else "0" for k in range(relays))
        if cmd == "ERR":
            return (f"{'00002' if self.fault else '00000'},00000") if self.maxi else "0000"
        if cmd == "RES" and not self.maxi:
            return "11" if self.fault else "0"
        if cmd == "AYT" and self.series36:
            return f"{self.model.replace(' ', '')},PTG28290,44990000,010100,010100"
        if cmd == "PRX" and not self.maxi:
            return self._pairs(range(n))
        if len(cmd) == 3 and cmd[:2] == "PR" and cmd[2].isdigit() and 1 <= int(cmd[2]) <= n:
            return self._pairs([int(cmd[2]) - 1])
        return None

    def _send(self, data: bytes) -> None:
        if data == ENQ:
            self._line(self._answer)
            return
        self._continuous = False  # any character stops the continuous lines
        text = data.decode().strip()
        if not text or data == ETX:
            return
        self.received.append(text)
        cmd, args = text[:3].upper(), [a for a in text[4:].split(",") if a] if len(text) > 3 else []
        if cmd == "COM" and not self.maxi:
            self._line(ACK)
            self._continuous, self._next = True, time.monotonic()  # the first line follows the ACK at once
            return
        answer = self._answer_to(cmd, args)
        if answer is None:
            self._answer = "0001"  # syntax error
            self._line(NAK)
        else:
            self._answer = answer
            self._line(ACK)

    def _recv_some(self, timeout: float) -> bytes:
        with self._mutex:
            if not self._out and self._continuous and time.monotonic() >= self._next:
                self._next = time.monotonic() + self.line_s
                self._out = (self._pairs(range(len(self.gauges))) + "\r\n").encode()
            data, self._out = self._out, b""
        if not data:
            time.sleep(min(timeout, 0.02))
        return data
