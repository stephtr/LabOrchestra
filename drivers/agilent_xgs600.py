# /// script
# requires-python = ">=3.11"
# dependencies = ["pyserial"]
# ///
# title: Agilent XGS-600 gauge controller
# maker: Agilent
# category: vacuum
"""Up to six boards: hot-filament and inverted-magnetron ion gauges, convection gauges; RS-232 or RS-485.

Agilent (formerly Varian) XGS-600 vacuum gauge controller on a serial port, with up to six boards: hot-filament ion gauge (HFIG,
one gauge), inverted magnetron (IMG, one gauge), convection (CNV, two gauges) and analog input boards (two active gauges each). The
driver asks the controller which boards it has (`#0001`) and makes one channel per gauge in the controller's own order (left to right,
front view), which is also the order of its pressure dump.

* **Connection:** RS-232 (the controller's `address` is 0) or RS-485 (its address, at most 0x20), **9600 baud** from the factory or
  19200 (`baudrate`), 8N1. Commands are `#`, the address and a two-digit hex code, ended by CR; replies start with `>` and end with CR,
  `?FF` is a refused command. The manual asks for at most 10 queries a second; the driver keeps 0.1 s between them.
* **Readings** every `poll_s`: one command (`0F`) for all gauges, and the unit (`13`) every time, since it can be changed on the front
  panel; the readings are in that unit (Torr, mbar or Pa) and converted here, so the state always has mbar. For ion gauges also the
  emission (`32`), for hot-filament gauges the degas (`42`). What the controller shows instead of a number becomes the status
  ("off", "no sensor" for an open or missing cable, "overrange", "underrange", or "error: ..."), with the pressure `None`; an ion gauge
  whose emission is off has no reading either.
* **Actions:** `set_emission` (ion gauges; filament 1 or 2 of a hot-filament gauge), `set_degas` (hot-filament gauges, only with the
  emission on and below 1e-5 Torr, as the controller allows), `set_display_unit` (the front panel's unit; the state stays in mbar).
  Each reads the result back before it returns.
* If the controller does not answer, the device goes offline and reconnects by itself (cable, power, wrong port, address or baud rate).
* `simulate = True` puts a fake controller in place of the serial port that answers the commands of the manual, with the boards of
  `simulate_boards` (default a hot-filament and a convection board); `simulate_fault` breaks filament 1 of the first ion gauge.

Written from the XGS-600 instruction manual (Agilent, manual no. 699908410, revision A, January 2012, appendix B "ASCII Serial
Commands", table 4-1 for the error displays). Ideas from pylablib's devices.Agilent.pressure (Alexey Shkarin); no code taken. Untested
on hardware."""

import math
import random
import re
import threading
import time

from laborchestra import Device, action
from laborchestra.profiles import PressureSensor
from laborchestra.transport import Serial, Transport, TransportTimeout

BOARDS = {"10": ("hot_filament", 1), "3A": ("inverted_magnetron", 1), "40": ("convection", 2), "4C": ("analog", 2), "FE": (None, 0)}
SHORT = {"HFIG": "10", "IMG": "3A", "CNV": "40", "ANALOG": "4C"}  # for `simulate_boards`
ION = ("hot_filament", "inverted_magnetron")  # sensor code I; the others are T (the manual: "T for CNVs + AUXs")
UNITS = {"00": "torr", "01": "mbar", "02": "pa"}
UNIT_CODE = {"torr": "10", "mbar": "11", "pa": "12"}
TO_MBAR = {"torr": 1.33322368, "mbar": 1.0, "pa": 0.01}
DEGAS_BELOW = 1e-5 * TO_MBAR["torr"]  # mbar
# What the controller shows instead of a reading (manual table 4-1). "OFF" for an ion gauge whose emission is off is a guess: the
# manual does not list the text of the dump for it; the emission status read with it decides anyway.
TEXT = {"OFF": "off", "OPEN": "no sensor", "NOCBL": "no sensor", "NO CBL": "no sensor", "P>MAX": "overrange", "UNDER": "underrange"}
ERROR_TEXT = {"NOFIL1": "filament 1 open or cable disconnected", "NOFIL2": "filament 2 open or cable disconnected", "FAULT": "gauge voltage below 0.5 V",
              "HITEMP": "controller above 75 °C"}


def sensors(boards: list[str]) -> list[dict]:
    """The gauges of the boards in the controller's order, with the sensor code of each (I1, I2 ... T1, T2 ...)."""
    out, count = [], {"I": 0, "T": 0}
    for code in boards:
        kind, n = BOARDS.get(code, (None, 0))
        for _ in range(n):
            letter = "I" if kind in ION else "T"
            count[letter] += 1
            out.append({"kind": kind, "sensor": f"{letter}{count[letter]}"})
    return out


def reading(text: str, unit: str) -> tuple[float | None, str]:
    """A value of the pressure dump as (mbar, status)."""
    text = text.strip()
    try:
        return float(text) * TO_MBAR[unit], "ok"
    except ValueError:
        pass
    word = text.upper()
    if word in TEXT:
        return None, TEXT[word]
    return None, f"error: {ERROR_TEXT[word]} ({word})" if word in ERROR_TEXT else f"error: {text}"


class _FakeXgs(Transport):
    """An XGS-600 that is not there, for `simulate`: it answers the ASCII commands of the manual for the boards given (slot codes), in Torr
    from the start like the factory setting; the pressures drift. With `fault` filament 1 of the first ion gauge is broken. `silent` makes it
    stop answering, `lost` (for tests) makes the port fail as an unplugged adapter does."""

    def __init__(self, boards: list[str], address: int = 0, fault: bool = False, **kw):
        super().__init__(**kw)
        self.boards = (boards + ["FE"] * 6)[:6]
        self.address, self.fault = address, fault
        self.gauges = sensors(self.boards)
        for i, g in enumerate(self.gauges):
            g.update(base=1e-7 * 10 ** i if g["kind"] in ION else 10 ** (-3 + i), emission=g["kind"] in ION, filament=1, degas=False)
        self.unit = "00"
        self.silent = self.lost = False
        self.received: list[str] = []
        self._out = b""
        self._t0 = time.monotonic()
        self._mutex = threading.Lock()

    def _open(self): pass
    def _close(self): pass

    def _gauge(self, code: str):
        return next((g for g in self.gauges if g["sensor"] == code), None)

    def _value(self, g) -> str:
        if g["kind"] in ION and self.fault and g is next(x for x in self.gauges if x["kind"] in ION) and g["filament"] == 1:
            return "NOFIL1"
        if g["kind"] in ION and not g["emission"]:
            return "OFF"
        t = time.monotonic() - self._t0
        torr = g["base"] * 10 ** (0.2 * math.sin(t / 25 + len(g["sensor"]))) * (1 + random.gauss(0, 0.01))
        return f"{torr / TO_MBAR[UNITS[self.unit]] * TO_MBAR['torr']:.3E}"

    def _answer(self, body: str) -> str | None:
        code, arg = body[:2], body[2:]
        g = self._gauge(arg) if arg else None
        if code == "01":
            return "".join(self.boards)
        if code == "05":
            return ",".join(["0130"] + ["0110" for b in self.boards if b != "FE"])
        if code == "0F":
            return ",".join(self._value(g) for g in self.gauges)
        if code == "13":
            return self.unit
        if code in ("10", "11", "12"):
            self.unit = f"0{int(code) - 10}"
            return ""
        if g is None or g["kind"] not in ION:
            return None
        if code in ("30", "31", "33"):
            g["emission"], g["degas"] = code != "30", False
            g["filament"] = 2 if code == "33" else 1
            return ""
        if code == "32":
            return "01" if g["emission"] and self._value(g) != "NOFIL1" else "00"
        if g["kind"] != "hot_filament":
            return None
        if code == "34":
            return f"0{g['filament']}"
        if code == "41":
            torr = float(self._value(g)) * TO_MBAR[UNITS[self.unit]] / TO_MBAR["torr"] if g["emission"] else math.inf
            g["degas"] = torr < 1e-5  # otherwise the controller does not start it (the manual: "Cannot turn on Degas")
            return ""
        if code == "40":
            g["degas"] = False
            return ""
        if code == "42":
            return "01" if g["degas"] else "00"
        return None

    def _send(self, data: bytes) -> None:
        if self.lost:
            raise OSError("device reports readiness to read but returned no data")
        text = data.decode().rstrip("\r\n")
        self.received.append(text)
        m = re.fullmatch(r"#([0-9A-F]{2})(.*)", text)
        if self.silent or not m or int(m.group(1), 16) != self.address:
            return  # no answer to a wrong address (the manual)
        reply = self._answer(m.group(2))
        with self._mutex:
            self._out += b"?FF\r" if reply is None else f">{reply}\r".encode()

    def _recv_some(self, timeout: float) -> bytes:
        if self.lost:
            raise OSError("device reports readiness to read but returned no data")
        with self._mutex:
            out, self._out = self._out, b""
        if not out:
            time.sleep(min(timeout, 0.01))
        return out


class AgilentXgs600(Device):
    profiles = [PressureSensor]

    port: str = ""  # e.g. "COM7"; not needed when simulating
    option_choices = {"port": "serial_ports"}  # the dialog for adding the device offers the serial ports
    address = 0  # 0 on RS-232; on RS-485 the controller's address (1 to 32)
    baudrate = 9600  # as set on the controller (9600 or 19200)
    simulate = False  # no hardware: a fake controller that answers the protocol
    poll_s = 1.0  # how often the pressures are read
    timeout_s = 1.0  # for an answer (the controller answers within 10 to 20 ms)
    simulate_boards = ["HFIG", "CNV"]  # with `simulate`: the boards from left to right (HFIG, IMG, CNV, ANALOG)
    simulate_fault = False  # with `simulate`: filament 1 of the first ion gauge is broken

    state = {"simulated": False, "display_unit": None, "firmware": None, "channels": []}

    def connect(self):
        if not 0 <= self.address <= 0x20:
            raise ValueError(f"'address' is 0 on RS-232, at most 32 (0x20) on RS-485, not {self.address}")
        self.state["simulated"] = self.simulate
        line = dict(timeout=self.timeout_s, termination="\r", read_termination="\r", min_interval=0.1)
        if self.simulate:
            boards = [SHORT.get(str(b).upper(), str(b).upper()) for b in self.simulate_boards]
            transport = _FakeXgs(boards, self.address, self.simulate_fault, **line)
        else:
            if not self.port:
                raise ValueError("Set the option 'port' (e.g. COM7), or 'simulate' to run without hardware")
            transport = Serial(self.port, self.baudrate, **line)
        self._port = transport.open()
        reply = self._query("01")  # a controller that is off times out here: offline, and the framework tries again
        boards = [reply[i:i + 2].upper() for i in range(0, len(reply), 2)]
        unknown = [b for b in boards if b not in BOARDS]
        if unknown:
            raise ValueError(f"The controller has boards this driver does not know: {unknown} (of {boards})")
        self._sensors = sensors(boards)
        main = self._query("05").split(",")[0].strip()  # hhhh = revision hh.hh, the main board first
        self.state["firmware"] = f"{main[:2]}.{main[2:]}" if len(main) == 4 else main
        self.state["channels"] = [{"pressure": None, "status": "starting", **s} for s in self._sensors]
        for c in self.state["channels"]:
            if c["kind"] in ION:
                c["is_emission_on"] = None
            if c["kind"] == "hot_filament":
                c["is_degassing"] = None
        self.log.info("XGS-600 (firmware %s) with %s", self.state["firmware"], ", ".join(f"{s['sensor']} {s['kind']}" for s in self._sensors) or "no gauges")
        self._poll()

    def _query(self, code: str, arg: str = "") -> str:
        """The reply of the controller without its `>`; `?FF` (a refused command) raises ValueError."""
        reply = self._port.query(f"#{self.address:02X}{code}{arg}").strip()
        if reply.startswith(">"):
            return reply[1:].strip()
        if reply.startswith("?"):
            raise ValueError(f"The controller refused '{code}{arg}' ({reply})")
        raise ValueError(f"Unexpected answer to '{code}{arg}': {reply!r}")

    def _status(self, channel: dict) -> None:
        """Emission and degas of an ion gauge (they are not in the pressure dump)."""
        if channel["kind"] in ION:
            channel["is_emission_on"] = self._query("32", channel["sensor"]) == "01"
        if channel["kind"] == "hot_filament":
            channel["is_degassing"] = self._query("42", channel["sensor"]) == "01"

    def _poll(self) -> None:
        with self.lock:  # run and the actions read the same channels
            self._poll_locked()

    def _poll_locked(self) -> None:
        unit_code = self._query("13")
        unit = UNITS.get(unit_code)
        if unit is None:
            raise ValueError(f"The controller reports the unit code {unit_code!r}, which is none of Torr, mbar, Pa")
        self.state["display_unit"] = unit
        values = self._query("0F").split(",") if self._sensors else []
        if len(values) != len(self._sensors):
            raise ValueError(f"The controller sent {len(values)} readings for {len(self._sensors)} gauges: {values}")
        for channel, text in zip(self.state["channels"], values):
            self._status(channel)
            pressure, status = reading(text, unit)
            if channel.get("is_emission_on") is False and status == "ok":
                pressure, status = None, "off"  # an ion gauge without emission has no reading
            if status != channel["status"] and status not in ("ok", "off"):
                self.log.warning("Gauge %s: %s", channel["sensor"], status)  # once per change, not at every poll
            channel["pressure"], channel["status"] = pressure, status

    def run(self):
        while self.running:
            self._poll()  # a timeout or a lost port raises: offline, and the framework reconnects
            self.sleep(self.poll_s)

    def _ion_gauge(self, channel: int, kinds=ION) -> dict:
        channels = self.state["channels"]
        if not 0 <= channel < len(channels):
            raise ValueError(f"There is no channel {channel} (0 to {len(channels) - 1})")
        if channels[channel]["kind"] not in kinds:
            raise ValueError(f"Channel {channel} is a {channels[channel]['kind']} gauge; this needs a {' or '.join(k.replace('_', ' ') for k in kinds)} gauge")
        return channels[channel]

    @action
    def set_emission(self, channel: int, is_on: bool, filament: int = 1):
        """Switch the emission of an ion gauge on or off. `filament`: 1 or 2 of a hot-filament gauge (an inverted magnetron has none)."""
        c = self._ion_gauge(channel)
        if filament not in (1, 2):
            raise ValueError(f"The filament is 1 or 2, not {filament}")
        with self.lock:
            self._switch_emission(c, is_on, filament)

    def _switch_emission(self, c: dict, is_on: bool, filament: int) -> None:
        self._query("30" if not is_on else ("33" if filament == 2 and c["kind"] == "hot_filament" else "31"), c["sensor"])
        deadline = time.monotonic() + 3.0
        while True:  # the emission may take a moment to come up
            self._status(c)
            if c["is_emission_on"] == is_on or time.monotonic() > deadline:
                break
            time.sleep(0.2)
        self._poll()
        if c["is_emission_on"] != is_on:
            raise RuntimeError(f"The controller did not switch the emission of {c['sensor']} {'on' if is_on else 'off'} (status: {c['status']})")

    @action
    def set_degas(self, channel: int, is_on: bool):
        """Degas a hot-filament gauge (heats the grid to clean it), or end a degas. Needs the emission on and a pressure below 1e-5 Torr
        (1.3e-5 mbar); the controller degasses at most two gauges at a time."""
        c = self._ion_gauge(channel, ("hot_filament",))
        with self.lock:
            self._switch_degas(c, is_on)

    def _switch_degas(self, c: dict, is_on: bool) -> None:
        if is_on:
            if not c["is_emission_on"] or c["pressure"] is None or c["pressure"] >= DEGAS_BELOW:
                raise ValueError(f"Degas needs the emission on and a pressure below {DEGAS_BELOW:.2g} mbar (1e-5 Torr); "
                                 f"{c['sensor']} has emission {'on' if c['is_emission_on'] else 'off'} and {c['pressure'] if c['pressure'] is not None else 'no reading'}")
        self._query("41" if is_on else "40", c["sensor"])
        self._poll()
        if c["is_degassing"] != is_on:
            raise RuntimeError(f"The controller did not {'start' if is_on else 'end'} the degas of {c['sensor']} (at most two gauges degas at a time)")

    @action
    def set_display_unit(self, unit: str):
        """The unit the controller shows on its front panel: "torr", "mbar" or "pa". The state stays in mbar."""
        unit = unit.lower()
        if unit not in UNIT_CODE:
            raise ValueError(f"The unit is one of torr, mbar, pa, not {unit!r}")
        self._query(UNIT_CODE[unit])
        self._poll()

    def close(self):
        if getattr(self, "_port", None):
            self._port.close()
