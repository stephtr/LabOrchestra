# /// script
# requires-python = ">=3.11"
# dependencies = ["pyserial"]
# ///
# title: Leybold ITR 90 gauge
# maker: Leybold
# category: vacuum
"""Pirani and hot cathode, 5e-10 to 1000 mbar (also sold by Pfeiffer and INFICON); RS-232.

One Leybold IONIVAC ITR 90 (or ITR 90 P) on a serial port: a combined Pirani and hot-cathode (Bayard-Alpert) gauge for
5e-10 to 1000 mbar with its own RS-232 interface. The same gauge is sold by Pfeiffer and built by INFICON; their ITR 90 speaks the
same protocol. Several gauges are several devices, one serial port each.

* **Connection:** the gauge's own RS-232 (pins 13 TxD, 14 RxD, 5 GND of its connector), **9600 baud, 8N1, no handshake**, always (it
  cannot be changed). A USB-to-serial adapter is fine.
* **Readings:** the gauge sends a 9-byte frame about every 20 ms without being asked: length (7), page (5), status, error, the
  measured value (two bytes), software version, sensor type (10 for the ITR 90), checksum. The driver keeps the newest and updates the
  state every `interval_s`. The pressure is in the unit the gauge is set to (its status byte says which: mbar, Torr or Pa) and is
  converted here, so the state always has mbar. A gauge error (hot cathode, Pirani) makes the pressure `None` with the status saying
  which; "Pirani adjusted poorly" keeps the reading and says so in `warning`.
* **Actions:** `start_degas` / `stop_degas` (the gauge ends a degas by itself after 3 minutes; it degasses only below 7.2e-6 mbar),
  `set_display_unit` (what the gauge shows on its display and sends; the state stays in mbar). Each returns when a frame of the gauge
  says it took the command (the toggle bit of the status byte).
* **No data** for `silence_s` (unplugged, no power, wrong port or baud rate): the device goes offline and reconnects by itself.
* `simulate = True` puts a fake gauge in place of the serial port that sends real frames and takes real commands, so the driver's
  own decoding runs; `simulate_fault` makes it report a hot-cathode error.

Written from the ITR 90 operating instructions (Pfeiffer BG 5040 BEN; Leybold KA 09.420): output string, status and error byte,
the formula p = 10^((high * 256 + low) / 4000 - c) with c = 12.5 (mbar), 12.625 (Torr), 10.5 (Pa), and the command strings. Ideas from
pylablib's devices.Leybold (Alexey Shkarin); no code taken. Untested on hardware."""

import math
import random
import threading
import time

from laborchestra import Device, action
from laborchestra.profiles import PressureSensor
from laborchestra.transport import Serial, Transport, TransportTimeout

LENGTH, PAGE, FRAME = 7, 5, 9  # bytes 0 and 1 of every frame from the gauge, and its length
ITR90 = 10  # the sensor type of an ITR 90 (byte 7)
UNITS = {0: "mbar", 1: "torr", 2: "pa"}  # bits 5-4 of the status byte
OFFSET = {"mbar": 12.5, "torr": 12.625, "pa": 10.5}  # p = 10^(value / 4000 - offset), in that unit
TO_MBAR = {"mbar": 1.0, "torr": 1.33322368, "pa": 0.01}
EMISSION = {0: "off", 1: "25 uA", 2: "5 mA", 3: "degas"}  # bits 1-0 of the status byte
# The error code is the upper half of the error byte in the manual; pylablib reads the lower half. Both are read: whichever is set.
ERRORS = {0x5: "Pirani adjusted poorly", 0x8: "hot cathode (BA) error", 0x9: "Pirani error"}
WARNINGS = {0x5}  # the reading still counts
DEGAS_BELOW = 7.2e-6  # mbar: the gauge degasses only below this


def checksum(data: bytes | list[int]) -> int:
    """The low byte of the sum, as in both directions of the protocol."""
    return sum(data) & 0xFF


def command_frame(b1: int, b2: int, b3: int) -> bytes:
    """A command to the gauge: length 3, three bytes, checksum of the three."""
    return bytes([3, b1, b2, b3, checksum([b1, b2, b3])])


SET_UNIT = {u: command_frame(16, 62, code) for code, u in UNITS.items()}
STORE_UNIT = command_frame(32, 62, 62)  # keep the unit over a power failure
DEGAS_ON = command_frame(16, 93, 148)
DEGAS_OFF = command_frame(16, 93, 105)


def is_frame(data: bytes) -> bool:
    return len(data) == FRAME and data[0] == LENGTH and data[1] == PAGE and checksum(data[1:8]) == data[8]


def decode(frame: bytes) -> dict:
    """A frame of the gauge as a dict: the pressure in mbar (None when not valid), the channel status and what else it says."""
    status, error = frame[2], frame[3]
    unit = UNITS.get((status >> 4) & 0x3)
    code = (error >> 4) or (error & 0x0F)
    value = frame[4] * 256 + frame[5]
    pressure = 10 ** (value / 4000 - OFFSET[unit]) * TO_MBAR[unit] if unit else None
    if unit is None:
        channel_status = f"error: unknown unit code {(status >> 4) & 0x3}"
    elif code and code not in WARNINGS:
        channel_status = f"error: {ERRORS.get(code, f'error code {code}')}"
    else:
        channel_status = "ok"
    return {
        "pressure": pressure if channel_status == "ok" else None,
        "status": channel_status,
        "warning": ERRORS[code] if code in WARNINGS else None,
        "emission": EMISSION[status & 0x3],
        "display_unit": unit,
        "toggle": bool(status & 0x08),
        "software_version": f"{frame[6] / 20:g}",  # 32 -> "1.6"
        "sensor_type": frame[7],
    }


def encode(pressure_mbar: float, unit: str = "mbar", emission: int = 1, toggle: bool = False, error: int = 0, version: int = 20, sensor: int = ITR90) -> bytes:
    """A frame as the gauge sends it (for the simulation and the tests)."""
    value = round((math.log10(pressure_mbar / TO_MBAR[unit]) + OFFSET[unit]) * 4000)
    value = min(max(value, 0), 0xFFFF)
    code = {v: k for k, v in UNITS.items()}[unit]
    status = (code << 4) | (0x08 if toggle else 0) | (emission & 0x3)
    body = [PAGE, status, error, value >> 8, value & 0xFF, version, sensor]
    return bytes([LENGTH, *body, checksum(body)])


class _FakeItr(Transport):
    """An ITR 90 that is not there, for `simulate`: it sends a frame every 20 ms and takes the commands of the manual (a valid one flips
    the toggle bit); the pressure drifts around `base` mbar. With `fault` it reports a hot-cathode error. `lost` (for tests) makes the
    port fail as an unplugged adapter does; `silent` stops the frames."""

    PERIOD = 0.02

    def __init__(self, base: float = 2e-7, fault: bool = False, **kw):
        super().__init__(**kw)
        self.base, self.fault = base, fault
        self.unit, self.toggle, self.degas_until = "mbar", False, 0.0
        self.lost = self.silent = False
        self.received: list[bytes] = []
        self.garbage = b""  # sent before the next frames (for tests: a frame cut in half, noise)
        self._t0 = self._next = time.monotonic()
        self._mutex = threading.Lock()

    def _open(self): pass
    def _close(self): pass

    def pressure(self) -> float:
        t = time.monotonic() - self._t0
        return self.base * 10 ** (0.3 * math.sin(t / 30)) * (1 + random.gauss(0, 0.01))

    def _frame(self) -> bytes:
        p = self.pressure()
        if time.monotonic() < self.degas_until:
            emission = 3
        else:
            emission = 0 if p > 1e-2 else (2 if p < DEGAS_BELOW else 1)
        return encode(p, self.unit, emission, self.toggle, 0x80 if self.fault else 0)

    def _send(self, data: bytes) -> None:
        if self.lost:
            raise OSError("device reports readiness to read but returned no data")
        with self._mutex:
            self.received.append(bytes(data))
            if len(data) != 5 or data[0] != 3 or checksum(data[1:4]) != data[4]:
                return  # not taken; the toggle bit stays
            self.toggle = not self.toggle
            b1, b2, b3 = data[1:4]
            if (b1, b2) == (16, 62) and b3 in UNITS:
                self.unit = UNITS[b3]
            elif (b1, b2, b3) == (16, 93, 148) and self.pressure() < DEGAS_BELOW and not self.fault:
                self.degas_until = time.monotonic() + 180
            elif (b1, b2, b3) == (16, 93, 105):
                self.degas_until = 0.0

    def _recv_some(self, timeout: float) -> bytes:
        if self.lost:
            raise OSError("device reports readiness to read but returned no data")
        if self.silent:
            time.sleep(min(timeout, 0.05))
            return b""
        wait = self._next - time.monotonic()
        if wait > timeout:
            time.sleep(timeout)
            return b""
        time.sleep(max(wait, 0))
        with self._mutex:
            out, self.garbage = self.garbage, b""
            now = time.monotonic()
            while self._next <= now:
                out += self._frame()
                self._next += self.PERIOD
            self._next = max(self._next, now - self.PERIOD)  # after a long pause the gauge does not send a backlog
        return out


class LeyboldItr(Device):
    profiles = [PressureSensor]

    port: str = ""  # e.g. "COM5"; not needed when simulating
    option_choices = {"port": "serial_ports"}  # the dialog for adding the device offers the serial ports
    simulate = False  # no hardware: a fake gauge that sends real frames
    interval_s = 0.5  # how often the state takes the newest reading (the gauge sends 50 a second)
    silence_s = 3.0  # no valid frame for this long: the device goes offline and reconnects
    ack_timeout_s = 1.0  # how long a command may take until a frame says the gauge took it
    simulate_fault = False  # with `simulate`: the gauge reports a hot-cathode error, to see how the dashboard copes

    state = {"simulated": False, "channels": [{"pressure": None, "status": "starting"}], "warning": None, "emission": None, "is_degassing": False,
             "display_unit": None, "software_version": None, "sensor_type": None}

    def connect(self):
        self.state["simulated"] = self.simulate
        line = dict(timeout=1.0, termination="", read_termination="")
        if self.simulate:
            transport = _FakeItr(fault=self.simulate_fault, **line)
        else:
            if not self.port:
                raise ValueError("Set the option 'port' (e.g. COM5), or 'simulate' to run without hardware")
            transport = Serial(self.port, 9600, **line)
        self._transport = transport.open()
        self._rx = bytearray()
        self._latest: dict | None = None
        self._frames = threading.Condition()
        self._commands = threading.Lock()  # one command at a time, so that each sees its own acknowledgement
        deadline = time.monotonic() + self.silence_s
        while (frame := self._read_frame(0.2)) is None:
            if time.monotonic() > deadline:
                raise TransportTimeout(f"No data from the gauge on {self.port or 'the simulated port'} for {self.silence_s:g} s: is it powered and connected "
                                       "(RS-232, 9600 baud, 8N1)?")
        self._take(frame)
        self._publish(self._latest)
        info = self._latest
        self.log.info("ITR gauge: sensor type %d, software %s, display unit %s", info["sensor_type"], info["software_version"], info["display_unit"])
        if info["sensor_type"] != ITR90:
            self.log.warning("The gauge reports sensor type %d; this driver is written for the ITR 90 (type 10)", info["sensor_type"])

    # --- frames ----------------------------------------------------------------------------------
    def _read_frame(self, timeout: float) -> bytes | None:
        """The newest complete frame that arrived within `timeout`, or None. Bytes before a frame (a cut one, noise) are skipped."""
        try:
            self._rx += self._transport.read_bytes(FRAME, timeout)
        except TransportTimeout:
            pass  # a part of a frame stays in the transport for the next call
        newest, end, i = None, 0, 0
        while i + FRAME <= len(self._rx):
            if is_frame(bytes(self._rx[i:i + FRAME])):
                newest, end = bytes(self._rx[i:i + FRAME]), i + FRAME
                i += FRAME
            else:
                i += 1
        if newest is not None:
            del self._rx[:end]
        elif len(self._rx) > 4 * FRAME:
            del self._rx[:-(FRAME - 1)]  # noise: keep only what could be the start of a frame
        return newest

    def _take(self, frame: bytes) -> None:
        decoded = decode(frame)
        with self._frames:
            self._latest = decoded
            self._frames.notify_all()

    def _publish(self, d: dict) -> None:
        if d["warning"] != self.state["warning"]:
            if d["warning"]:
                self.log.warning("The gauge says: %s", d["warning"])
            self.state["warning"] = d["warning"]
        if d["status"] != self.state["channels"][0]["status"] and d["status"] != "ok":
            self.log.warning("The gauge reports %s", d["status"].removeprefix("error: "))
        self.state["channels"] = [{"pressure": d["pressure"], "status": d["status"]}]
        self.state["emission"] = d["emission"]
        self.state["is_degassing"] = d["emission"] == "degas"
        for key in ("display_unit", "software_version", "sensor_type"):
            self.state[key] = d[key]

    def run(self):
        last_frame = last_publish = time.monotonic()
        while self.running:
            frame = self._read_frame(0.1)  # short waits keep stopping responsive
            now = time.monotonic()
            if frame is None:
                if now - last_frame > self.silence_s:
                    raise TransportTimeout(f"No data from the gauge for {self.silence_s:g} s")  # offline; the framework reconnects
                continue
            last_frame = now
            self._take(frame)
            if now - last_publish >= self.interval_s:
                self._publish(self._latest)
                last_publish = now

    # --- commands --------------------------------------------------------------------------------
    def _command(self, data: bytes, what: str, done=None) -> None:
        """Send a command and wait for a frame whose toggle bit says the gauge took it (and, with `done`, one that shows its effect)."""
        with self._commands:
            with self._frames:
                before = self._latest["toggle"]
            self._transport.write_raw(data)
            with self._frames:
                if not self._frames.wait_for(lambda: self._latest["toggle"] != before, self.ack_timeout_s):
                    raise TimeoutError(f"The gauge did not acknowledge {what} within {self.ack_timeout_s:g} s")
                if done is not None and not self._frames.wait_for(lambda: done(self._latest), self.ack_timeout_s):
                    raise RuntimeError(f"The gauge took {what} but its frames do not show it")
                self._publish(self._latest)

    @action
    def start_degas(self):
        """Heat the hot cathode to clean it (3 minutes, then the gauge stops by itself). Only below 7.2e-6 mbar."""
        pressure = self.state["channels"][0]["pressure"]
        if pressure is None or pressure >= DEGAS_BELOW:
            raise ValueError(f"Degas needs a pressure below {DEGAS_BELOW:g} mbar (now {pressure if pressure is not None else 'no reading'})")
        self._command(DEGAS_ON, "degas on", lambda d: d["emission"] == "degas")

    @action
    def stop_degas(self):
        """End a degas before its 3 minutes are over."""
        self._command(DEGAS_OFF, "degas off", lambda d: d["emission"] != "degas")

    @action
    def set_display_unit(self, unit: str, store: bool = True):
        """The unit the gauge shows on its display: "mbar", "torr" or "pa". The state stays in mbar. With `store` the gauge keeps it over a
        power failure."""
        unit = unit.lower()
        if unit not in SET_UNIT:
            raise ValueError(f"The unit is one of mbar, torr, pa, not {unit!r}")
        self._command(SET_UNIT[unit], f"the unit {unit}", lambda d: d["display_unit"] == unit)
        if store:
            self._command(STORE_UNIT, "storing the unit")

    def close(self):
        if getattr(self, "_transport", None):
            self._transport.close()
