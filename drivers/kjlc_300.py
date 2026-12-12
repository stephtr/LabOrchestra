# /// script
# requires-python = ">=3.11"
# dependencies = ["pyserial"]
# ///
# title: Kurt J. Lesker KJLC 300 convection gauge
# maker: Kurt J. Lesker
# category: vacuum
"""Convection-enhanced Pirani, 1e-4 to 1000 Torr; RS-232, or several on one RS-485 bus.

Kurt J. Lesker (KJLC) 300 Series convection vacuum gauge modules (part numbers KJL300...): a convection-enhanced Pirani gauge
with its controller and display in one housing, 1e-4 to 1000 Torr (1.3e-4 to 1333 mbar). It is not an ionization gauge: there is no
filament, emission or degas to switch. Its protocol is that of the Granville-Phillips Mini-Convectron (the manual says 100 %
compatible); the InstruTech CVM211 "Stinger" is the same module.

* **Connection:** RS-232 or RS-485 on the 15-pin connector, **19200 baud, 8N1** from the factory (`baudrate` if it was changed on the
  gauge; another parity is not supported here). Every command carries the gauge's address, also on RS-232 (factory default 1; set on
  the gauge's menu, "RS485 ADDR" and "OFFSET"). Several gauges on one RS-485 bus are one device with one channel each: list their
  addresses in `addresses`, in the order the channels should have.
* **Readings:** `#01RD` is answered `*01 7.60E+02`; the gauge always answers in Torr, whatever its display shows, and the driver
  converts to mbar. Each gauge is read every `poll_s`. A gauge that does not answer, or answers something that is not a number, is
  `None` with the status saying why (logged once); the others go on. If no gauge answers at all, the device goes offline and
  reconnects by itself (cable, power, wrong port or baud rate).
* **Actions:** `calibrate_atmosphere` (the gauge's SET ATM / span, `TS`) and `calibrate_vacuum` (SET VAC / zero, `TZ`), with the
  pressure in mbar; they change the gauge's calibration, so only call them with the gauge at that pressure. The relay set points are
  left to the gauge's menu.
* `simulate = True` puts a fake bus in place of the serial port that answers the commands of the manual for each address, so the
  driver's own protocol code runs; `simulate_fault` makes the gauge at the last address stop answering (with a single gauge that is
  the whole device offline).

Written from the KJLC 300 Series user manual (p/n 000487-124, section 8, "RS485 / RS232 Command Protocol Summary"). Ideas from
pylablib's devices.KJL (Alexey Shkarin); no code taken. Untested on hardware."""

import math
import random
import re
import threading
import time

from laborchestra import Device, action
from laborchestra.profiles import PressureSensor
from laborchestra.transport import Serial, Transport, TransportTimeout

TORR = 1.33322368  # mbar per Torr: the gauge talks in Torr
MAX_MBAR = 1000 * TORR  # top of the measuring range
REPLY = re.compile(r"([*?])([0-9A-Fa-f]{2})[ _]?(.*)")  # *01 7.60E+02, *0105041-00 (VER has no space), ?01 ... (an error)
PROGRAMMED = "PROGM OK"


def command(address: int, text: str) -> str:
    """`#`, the address as two hex digits, the command (the transport adds the CR)."""
    return f"#{address:02X}{text}"


def torr_text(mbar: float) -> str:
    """A pressure for a set command, in Torr as the manual writes it: 7.60E+02."""
    return f"{mbar / TORR:.2E}"


class _FakeBus(Transport):
    """KJLC 300 gauges on a bus that is not there, for `simulate`: each address answers RD, VER, TS, TZ (and RST, without a reply) as the
    manual says; the pressures drift. Addresses in `silent` do not answer (a gauge unplugged or switched off). `lost` (for tests) makes the
    port fail as an unplugged adapter does."""

    def __init__(self, addresses: list[int], **kw):
        super().__init__(**kw)
        self.base = {a: 10 ** (-2 + i) for i, a in enumerate(addresses)}  # Torr
        self.silent: set[int] = set()
        self.lost = False
        self.received: list[str] = []
        self.span: dict[int, float] = {}
        self.zero: dict[int, float] = {}
        self._out = b""
        self._t0 = time.monotonic()
        self._mutex = threading.Lock()

    def _open(self): pass
    def _close(self): pass

    def _send(self, data: bytes) -> None:
        if self.lost:
            raise OSError("device reports readiness to read but returned no data")
        text = data.decode().rstrip("\r")
        self.received.append(text)
        m = re.fullmatch(r"#([0-9A-F]{2})(.*)", text)
        if not m:
            return
        address, body = int(m.group(1), 16), m.group(2)
        if address not in self.base or address in self.silent:
            return  # nobody answers
        t = time.monotonic() - self._t0
        if body == "RD":
            p = self.base[address] * 10 ** (0.2 * math.sin(t / 20 + address)) * (1 + random.gauss(0, 0.01))
            reply = f"{p:.2E}"
        elif body == "VER":
            reply = "05041-00"
        elif body[:2] in ("TS", "TZ") and re.fullmatch(r"\d\.\d\dE[+-]\d\d", body[2:]):
            (self.span if body[:2] == "TS" else self.zero)[address] = float(body[2:])
            reply = PROGRAMMED
        elif body == "RST":
            return
        else:
            reply = "INVALID"  # the manual does not say what the gauge answers to a wrong command; a guess for the fake
            with self._mutex:
                self._out += f"?{address:02X} {reply}\r".encode()
            return
        with self._mutex:
            self._out += (f"*{address:02X} {reply}\r" if body != "VER" else f"*{address:02X}{reply}\r").encode()

    def _recv_some(self, timeout: float) -> bytes:
        if self.lost:
            raise OSError("device reports readiness to read but returned no data")
        with self._mutex:
            out, self._out = self._out, b""
        if not out:
            time.sleep(min(timeout, 0.01))
        return out


class Kjlc300(Device):
    profiles = [PressureSensor]

    port: str = ""  # e.g. "COM6"; not needed when simulating
    option_choices = {"port": "serial_ports"}  # the dialog for adding the device offers the serial ports
    addresses = [1]  # one gauge per entry, one channel each, in this order: its address (menu "RS485 OFFSET" x 16 + "RS485 ADDR"; factory 1; also needed on RS-232)
    baudrate = 19200  # as set on the gauges (factory 19200)
    simulate = False  # no hardware: gauges that answer the protocol
    poll_s = 1.0  # how often each gauge is read
    timeout_s = 0.5  # for an answer
    simulate_fault = False  # with `simulate`: the gauge at the last address does not answer

    state = {"simulated": False, "channels": []}

    def connect(self):
        if not self.addresses or not all(isinstance(a, int) and 0 <= a <= 0xFF for a in self.addresses):
            raise ValueError(f"'addresses' lists the gauges' addresses, each 0 to 255 (factory 1): {self.addresses}")
        if len(set(self.addresses)) != len(self.addresses):
            raise ValueError(f"Two gauges have the same address: {self.addresses}")
        self.state["simulated"] = self.simulate
        line = dict(timeout=self.timeout_s, termination="\r", read_termination="\r")
        if self.simulate:
            transport = _FakeBus(list(self.addresses), **line)
            if self.simulate_fault:
                transport.silent.add(self.addresses[-1])
        else:
            if not self.port:
                raise ValueError("Set the option 'port' (e.g. COM6), or 'simulate' to run without hardware")
            transport = Serial(self.port, self.baudrate, **line)
        self._port = transport.open()
        self._late = False
        self.state["channels"] = [{"pressure": None, "status": "starting", "address": a, "firmware": None} for a in self.addresses]
        answered = False
        for channel, address in zip(self.state["channels"], self.addresses):
            try:
                channel["firmware"] = self._query(address, "VER")
                answered = True
                self.log.info("Gauge at address %d: firmware %s", address, channel["firmware"])
            except TransportTimeout:
                channel["status"] = f"error: no answer at address {address}"
                self.log.warning("The gauge at address %d does not answer", address)
        if not answered:  # an instrument that is off: offline, and the framework tries again
            raise TransportTimeout(f"No gauge answers on {self.port or 'the simulated port'} (addresses {self.addresses}, {self.baudrate} baud)")

    def _query(self, address: int, text: str) -> str:
        """The reply of the gauge at `address`, without `*xx`. Lines of other addresses (a late reply on a bus) are read past."""
        with self._port.lock:
            if self._late:  # a reply that came after its timeout must not be taken for the next one
                self._late = False
                self._port.flush_input(wait=0.05)
            self._port.write(command(address, text))
            deadline = time.monotonic() + self.timeout_s
            while True:
                try:
                    line = self._port.read(max(deadline - time.monotonic(), 0.0)).strip()
                except TransportTimeout:
                    self._late = True
                    raise
                m = REPLY.fullmatch(line)
                if not m or int(m.group(2), 16) != address:
                    continue
                if m.group(1) == "?":
                    raise ValueError(f"The gauge at address {address} refused {text!r}: {m.group(3)}")
                return m.group(3).strip()

    def _read(self, channel: dict) -> None:
        address = channel["address"]
        try:
            reply = self._query(address, "RD")
            try:
                pressure, status = float(reply) * TORR, "ok"
            except ValueError:
                pressure, status = None, f"error: the gauge says {reply!r}"
        except TransportTimeout:
            pressure, status = None, f"error: no answer at address {address}"
        except ValueError as e:
            pressure, status = None, f"error: {e}"
        if status != channel["status"] and status != "ok":
            self.log.warning("Gauge at address %d: %s", address, status.removeprefix("error: "))  # once per change, not at every poll
        channel["pressure"], channel["status"] = pressure, status

    def run(self):
        while self.running:
            for channel in self.state["channels"]:
                self._read(channel)
            if all(c["status"].startswith("error: no answer") for c in self.state["channels"]):
                raise TransportTimeout(f"No gauge answers on {self.port or 'the simulated port'}")  # offline; the framework reconnects
            self.sleep(self.poll_s)

    def _calibrate(self, channel: int, code: str, pressure: float, what: str) -> None:
        if not 0 <= channel < len(self.state["channels"]):
            raise ValueError(f"There is no channel {channel} (0 to {len(self.state['channels']) - 1})")
        if not 0 <= pressure <= MAX_MBAR:
            raise ValueError(f"The {what} pressure must be within 0 to {MAX_MBAR:.0f} mbar (the gauge's range), not {pressure:g}")
        c = self.state["channels"][channel]
        reply = self._query(c["address"], code + torr_text(pressure))
        if reply.replace("_", " ") != PROGRAMMED:
            raise RuntimeError(f"The gauge at address {c['address']} answered {reply!r} to the {what} calibration")
        self._read(c)

    @action
    def calibrate_atmosphere(self, channel: int, pressure: float):
        """Set the gauge's atmosphere reading (span, SET ATM) to `pressure` in mbar: with the gauge at the local atmospheric pressure (vented
        with nitrogen or air), the known barometric pressure. Changes the gauge's calibration. In mbar or Pa display units the gauge wants
        this done before `calibrate_vacuum`."""
        self._calibrate(channel, "TS", pressure, "atmosphere")

    @action
    def calibrate_vacuum(self, channel: int, pressure: float = 0.0):
        """Set the gauge's vacuum reading (zero, SET VAC) to `pressure` in mbar, with the gauge pumped below 1.3e-4 mbar (1e-4 Torr). Changes
        the gauge's calibration; only needed for readings below about 1e-3 Torr."""
        self._calibrate(channel, "TZ", pressure, "vacuum")

    def close(self):
        if getattr(self, "_port", None):
            self._port.close()
