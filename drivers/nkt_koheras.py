# /// script
# requires-python = ">=3.11"
# dependencies = ["pyserial"]
# ///
# title: NKT Photonics Koheras fiber laser
# maker: NKT Photonics
# category: optics
"""Koheras BASIK (K1x2), BASIK MIKRO (K0x2) and the BASIK inside an ADJUSTIK or BOOSTIK; a virtual COM port (USB or RS-485 adapter).

Single-frequency CW fiber lasers of NKT Photonics, spoken to in NKT's Interbus protocol, which this driver implements itself (no vendor
DLL, so it runs on every system): a telegram is SOT (0x0D), destination (the module address), source (the host, 0xA2), message type,
register, little-endian data, a CRC-16-CCITT (XModem: polynomial 0x1021, start 0) sent MSB first, EOT (0x0A); 0x0A, 0x0D and 0x5E inside
are sent as 0x5E followed by the byte + 0x40. 115200 baud, 8N1. A BASIK module is reached through NKT's USB-to-RS-485 adapter (hardware
handshake off, the SDK manual says), an ADJUSTIK or BOOSTIK through its own USB port (`rtscts` on is what NKT recommends for a system).
Each request waits for its answer (a datagram for a read, an acknowledge for a write; a Nack is a ValueError with the register); a
timeout, a busy module or a damaged answer is tried `attempts` times. A lost port or a laser that does not answer makes the device offline,
and it connects again by itself.

**The driver talks to the BASIK laser module** (`address`, 1 from the factory). In an ADJUSTIK or BOOSTIK that is the seed laser module
inside; the amplifier stage of a BOOSTIK is not controlled by this driver. The older BasiK K80-1 (module type 0x21) has other registers
and is refused, as is the address of a system's mainboard.

One channel (0) with the `laser` profile:

* `is_on` is the emission (register 0x30, status bit 0). **No (re)start switches emission on or off: connecting only reads.** A laser
  with the factory's Auto-start bit (0x31 bit 10) emits after power-up by itself; that is the laser's setting, not the driver's.
  `set_on(0, True)` is refused while the interlock is open (status bit 1) or the module is disabled (bit 4).
* `target_power` in W (setpoint 0x22, 0.01 mW steps; `power_unit` "W": the BASIK regulates its output power), `actual_power` (0x17).
  A module in constant-current mode (0x31 bit 8; `pump_mode` "current") ignores the power setpoint, so `set_power` is refused there.
  `power_max` is the option of that name (the module's own limit is not in a documented register), else the register's 655.35 mW.
* `tuning`: the BASIK is thermally tunable by a wavelength offset from its standard wavelength (0x32, 0.1 pm). The `tuning` part fits:
  `target_wavelength` = standard + setpoint (0x2A, 0.1 pm, signed 16 bit), `actual_wavelength` = standard + the module's
  measured/calculated offset (0x72), `wavelength_min/max` = standard + the options `offset_min`/`offset_max` (pm; NKT does not publish
  the range in a register: "approximately 1 nm", contact NKT). `set_wavelength` waits until the offset readout is within
  `wavelength_tolerance` (pm) of the target, at most `settle_timeout` s (thermal tuning takes seconds).
* `temperature` is the module temperature (0x1C, 0.1 degC); `status` is "ok" or the status register's reasons (interlock open, module
  disabled, supply voltage low, module temperature out of range, waiting for the temperature to drop, error code from 0x67).
* Extras: `serial_number`, `module_type`, `standard_wavelength` (nm), `pump_mode`, `supply_voltage` (V, 0x1E), and
  `modulation_gain` / `set_modulation_gain` on an ADJUSTIK's mainboard (option `mainboard_address`, 128 for a K822; 0: none).

Everything is read every `poll_seconds`, so changes made in NKT's CONTROL software show.

`simulate = True` answers the Interbus telegrams from a BASIK K1x2 at 1550.12 nm that is not there (the same framing, CRC and escaping
code as a real port); its offset readout follows the setpoint at 2 nm/s, `simulate_interlock` opens and closes its interlock.

Written from NKT Photonics' "Software Development Kit Instruction Manual" (v2.1.3, 2018; chapter 2 the Interbus protocol and its three
examples, which the test checks byte for byte; 6.3 ADJUSTIK K822, 6.5 BASIK MIKRO K0x2, 6.6 BASIK K1x2) and the "Koheras BASIK Product
Guide" (setup bits, Auto-start, emission delay), and from the author's earlier C# driver (registers 0x66, 0x30, 0x22, 0x2A, 0x38).
From the old driver only, not in NKT's documents: the modulation gain (U32 register 0x38 of the mainboard, written as `39 << 16 | gain
* 10`, read as the low 16 bits / 10; taken as percent). Where they differ: the product guide gives 0x2A in pm, the SDK manual (and the
old driver) in 0.1 pm (this driver follows the SDK manual); the old driver took status bit 13 as "not settled", the manual has bit 14
"wavelength stabilized (X15 modules only)" (not used). Guesses: the tuning range +-500 pm, that 0x72 converges to the setpoint, that a
power setpoint above the module's limit is refused or clipped by the module. **Untested on hardware.**"""

import struct
import threading
import time

from laborchestra import Device, action
from laborchestra.profiles import Laser
from laborchestra.transport import ConnectionLost, Serial, Transport, TransportTimeout

SOT, EOT, SOE = 0x0D, 0x0A, 0x5E
HOST = 0xA2  # the host address of the SDK manual's examples (hosts are above 160)
NACK, CRC_ERROR, BUSY, ACK, READ, WRITE, DATAGRAM = 0, 1, 2, 3, 4, 5, 8
KINDS = {NACK: "Nack", CRC_ERROR: "CRC error", BUSY: "busy", ACK: "acknowledge", READ: "read", WRITE: "write", DATAGRAM: "datagram"}

# registers of the BASIK K1x2 and K0x2 (SDK manual 6.5, 6.6; 0x61, 0x65 to 0x67 are the general ones of 6.1)
EMISSION, SETUP, POWER_SETPOINT, OFFSET_SETPOINT = 0x30, 0x31, 0x22, 0x2A
OUTPUT_POWER, STANDARD_WAVELENGTH, OFFSET_READOUT, MODULE_TEMPERATURE, SUPPLY_VOLTAGE = 0x17, 0x32, 0x72, 0x1C, 0x1E
MODULE_TYPE, SERIAL_NUMBER, STATUS, ERROR_CODE = 0x61, 0x65, 0x66, 0x67
MODULATION_GAIN = 0x38  # of an ADJUSTIK's mainboard; from the author's old driver only

BASIK_TYPES = {0x33: "Koheras BASIK (K1x2)", 0x36: "Koheras BASIK MIKRO (K0x2)"}
OTHER_TYPES = {0x21: "a Koheras BasiK K80-1, whose registers differ (not supported)",
               0x34: "the mainboard of a Koheras ADJUSTIK/ACOUSTIK (K822/K852): set 'address' to its laser module (1)",
               0x20: "the mainboard of an older Koheras AdjustiK/BoostiK (K81-1 to K83-1), not supported"}
STATUS_BITS = {1: "interlock open", 4: "module disabled", 5: "supply voltage low", 6: "module temperature out of range",
               11: "waiting for the temperature to drop"}
CURRENT_MODE_BIT = 1 << 8  # setup bits (0x31): pump operation constant current
FORMATS = {"u8": "<B", "u16": "<H", "s16": "<h", "u32": "<I", "s32": "<i"}
POWER_STEP = 1e-5  # W per count of 0x22 and 0x17 (0.01 mW)
OFFSET_STEP = 0.1  # pm per count of 0x2A and 0x72
REGISTER_POWER_MAX = 65535 * POWER_STEP


def crc16(data: bytes, crc: int = 0) -> int:
    """CRC-16-CCITT as Interbus uses it (XModem: polynomial 0x1021, start value 0, no final XOR)."""
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def escape(data: bytes) -> bytes:
    out = bytearray()
    for byte in data:
        if byte in (SOT, EOT, SOE):
            out += bytes((SOE, byte + 0x40))
        else:
            out.append(byte)
    return bytes(out)


def unescape(data: bytes) -> bytes:
    out, it = bytearray(), iter(data)
    for byte in it:
        if byte == SOE:
            following = next(it, None)
            if following is None:
                raise ValueError("A telegram ends inside a substitution (0x5E)")
            byte = following - 0x40
        out.append(byte)
    return bytes(out)


def telegram(destination: int, kind: int, register: int, data: bytes = b"", source: int = HOST) -> bytes:
    """A whole telegram, framed and escaped: SOT, destination, source, type, register, data, CRC (MSB first), EOT."""
    message = bytes((destination, source, kind, register)) + data
    return bytes((SOT,)) + escape(message + crc16(message).to_bytes(2, "big")) + bytes((EOT,))


def parse(frame: bytes) -> tuple[int, int, int, int, bytes]:
    """(destination, source, type, register, data) of a telegram (with or without SOT and EOT); a damaged one raises ValueError."""
    start = frame.rfind(bytes((SOT,)))  # SOT appears nowhere else; anything before it is noise
    body = unescape(frame[start + 1:].rstrip(bytes((EOT,))))
    if len(body) < 6:
        raise ValueError(f"A telegram too short to be one: {frame.hex(' ')}")
    if crc16(body) != 0:  # the CRC over the message including its CRC is 0
        raise ValueError(f"CRC wrong in {frame.hex(' ')}")
    return body[0], body[1], body[2], body[3], body[4:-2]


def pack(fmt: str, value: int) -> bytes:
    return struct.pack(FORMATS[fmt], value)


def unpack(fmt: str, data: bytes) -> int:
    size = struct.calcsize(FORMATS[fmt])
    if len(data) < size:
        raise ValueError(f"Expected {size} data bytes, got {data.hex(' ') or 'none'}")
    return struct.unpack(FORMATS[fmt], data[:size])[0]


class _FakeKoheras(Transport):
    """A BASIK K1x2 that is not there, for `simulate`: it takes the telegrams byte by byte, checks their CRC and answers as the SDK
    manual says (datagram, acknowledge, Nack for an unknown register, CRC error). With `mainboard` it also answers as an ADJUSTIK's
    mainboard (only the modulation gain)."""

    STANDARD = 15501200  # 1550.12 nm in 0.1 pm

    def __init__(self, address: int = 1, mainboard: int = 0, **kw):
        super().__init__(termination="", read_termination="\n", encoding="latin-1", **kw)
        self.address, self.mainboard = address, mainboard
        self.emission, self.interlock_open, self.setup = 0, False, 0x0000
        self.power, self.offset, self.gain = 2000, 0, (39 << 16) | 500  # 20 mW, offset 0, gain 50 %
        self.readout, self._at = 0.0, time.monotonic()
        self.unplugged, self.corrupt_next = False, 0
        self.received: list[bytes] = []  # the raw telegrams, as they came over the wire
        self._in, self._out = b"", b""
        self._mutex = threading.Lock()

    def _open(self):
        if self.unplugged:
            raise ConnectionLost("The laser is not connected")

    def _close(self):
        pass

    def _send(self, data: bytes) -> None:
        if self.unplugged:
            raise OSError("the USB cable is unplugged")
        self._in += data
        while (end := self._in.find(bytes((EOT,)))) >= 0:
            frame, self._in = self._in[:end + 1], self._in[end + 1:]
            self.received.append(frame)
            self._handle(frame)

    def _recv_some(self, timeout: float) -> bytes:
        if self.unplugged:
            raise OSError("the USB cable is unplugged")
        with self._mutex:
            data, self._out = self._out, b""
        if not data:
            threading.Event().wait(min(timeout, 0.01))
        return data

    def _reply(self, destination: int, source: int, kind: int, register: int, data: bytes = b"") -> None:
        message = bytes((destination, source, kind, register)) + data
        crc = crc16(message)
        if self.corrupt_next:  # a bit flipped on the way
            self.corrupt_next -= 1
            crc ^= 0x0100
        frame = bytes((SOT,)) + escape(message + crc.to_bytes(2, "big")) + bytes((EOT,))
        with self._mutex:
            self._out += frame

    def _advance(self):
        now = time.monotonic()
        step = 20000.0 * (now - self._at)  # 0.1 pm per second: 2 nm/s
        self.readout = min(self.offset, self.readout + step) if self.offset > self.readout else max(self.offset, self.readout - step)
        self._at = now

    def _registers(self, address: int) -> dict:
        if address == self.mainboard:
            return {MODULE_TYPE: ("u8", 0x34), MODULATION_GAIN: ("u32", self.gain)}
        self._advance()
        status = (self.emission & 1) | (2 if self.interlock_open else 0)
        return {
            MODULE_TYPE: ("u8", 0x33), STATUS: ("u16", status), ERROR_CODE: ("u8", 0), EMISSION: ("u8", self.emission),
            SETUP: ("u16", self.setup), POWER_SETPOINT: ("u16", self.power), OFFSET_SETPOINT: ("s16", self.offset),
            OUTPUT_POWER: ("u16", self.power if self.emission else 0), STANDARD_WAVELENGTH: ("u32", self.STANDARD),
            OFFSET_READOUT: ("s32", round(self.readout)), MODULE_TEMPERATURE: ("s16", 251), SUPPLY_VOLTAGE: ("u16", 12010),
        }

    def _handle(self, frame: bytes) -> None:
        try:
            destination, source, kind, register, data = parse(frame)
        except ValueError:
            if len(frame) > 3:  # the address is still readable: the module says so
                self._reply(HOST, unescape(frame[1:])[0], CRC_ERROR, 0)
            return
        if destination not in (self.address, self.mainboard):
            return  # nobody at that address: no answer
        if destination == self.address and register == SERIAL_NUMBER and kind == READ:
            return self._reply(source, destination, DATAGRAM, register, b"10000001")
        registers = self._registers(destination)
        if register not in registers:
            return self._reply(source, destination, NACK, register)
        fmt, value = registers[register]
        if kind == READ:
            return self._reply(source, destination, DATAGRAM, register, pack(fmt, value))
        if kind != WRITE:
            return self._reply(source, destination, NACK, register)
        try:
            value = unpack(fmt, data)
        except ValueError:
            return self._reply(source, destination, NACK, register)
        if destination == self.mainboard and register == MODULATION_GAIN:
            self.gain = value
        elif register == EMISSION and value in (0, 1):
            self.emission = 0 if self.interlock_open else value  # on only with the interlock closed (the write is acknowledged anyway)
        elif register == POWER_SETPOINT:
            self.power = value
        elif register == OFFSET_SETPOINT:
            self._advance()
            self.offset = value
        else:
            return self._reply(source, destination, NACK, register)
        self._reply(source, destination, ACK, register)


class NktKoheras(Device):
    """A Koheras fiber laser (its BASIK module): emission, output power and the thermally tuned wavelength. Power in W, wavelength in nm."""

    profiles = [Laser]

    port: str = ""  # the virtual COM port (NKT's USB-to-RS-485 adapter, or the USB port of an ADJUSTIK/BOOSTIK)
    option_choices = {"port": "serial_ports"}
    address = 1  # the BASIK module's Interbus address (1 from the factory, also inside an ADJUSTIK or BOOSTIK)
    rtscts = False  # hardware handshake: off for a module on the RS-485 adapter, NKT recommends it on for a whole system
    mainboard_address = 0  # an ADJUSTIK's mainboard (128 for a K822), for the modulation gain; 0: none
    simulate = False  # no hardware: a BASIK at 1550.12 nm that answers the protocol
    power_max = 0.0  # W, the highest set_power accepts; 0: the register's limit (0.65535 W). Set it to the laser's rating
    offset_min = -500.0  # pm below the standard wavelength that set_wavelength accepts (ask NKT for the laser's range)
    offset_max = 500.0  # pm above it
    wavelength_tolerance = 1.0  # pm: set_wavelength returns once the offset readout is this close
    settle_timeout = 60.0  # s that set_wavelength waits for it
    poll_seconds = 1.0
    timeout_s = 0.5  # for one answer (the manual's address scan uses 50 to 100 ms)
    attempts = 3  # tries of a request that timed out, got "busy" or a damaged answer

    units = {"standard_wavelength": "nm", "supply_voltage": "V", "modulation_gain": "%"}
    state = {"simulated": False, "module_type": None, "serial_number": None, "standard_wavelength": None, "pump_mode": None,
             "supply_voltage": None, "modulation_gain": None, "channels": []}
    _fake = None  # the simulated laser, kept across restarts of the device in the same worker (a laser keeps its settings)

    def connect(self):
        self.state["simulated"] = self.simulate
        if self.simulate:
            if type(self)._fake is None:
                type(self)._fake = _FakeKoheras(self.address, self.mainboard_address, timeout=self.timeout_s)
            self._link = type(self)._fake
        elif not self.port:
            raise ValueError("Set the option 'port' (the laser's virtual COM port), or 'simulate' to run without hardware")
        else:
            self._link = Serial(self.port, 115200, rtscts=self.rtscts, timeout=self.timeout_s, termination="", read_termination="\n",
                                encoding="latin-1")
        self._link.open()
        self._late = False
        with self.lock:
            try:
                kind = self._read(self.address, MODULE_TYPE, "u8")
            except TransportTimeout:
                raise TransportTimeout(f"No answer from a laser module at address {self.address} on {self.port or 'the simulated laser'}"
                                       " (check the port, the address and the power)") from None
            if kind not in BASIK_TYPES:
                raise ValueError(f"Address {self.address} is {OTHER_TYPES.get(kind, f'a module of type 0x{kind:02X}, not a Koheras BASIK')}")
            serial = self._exchange(self.address, READ, SERIAL_NUMBER, b"", "the serial number")
            self.state.update(module_type=BASIK_TYPES[kind], serial_number=serial.split(b"\0")[0].decode("ascii", "replace").strip())
            self._standard = self._read(self.address, STANDARD_WAVELENGTH, "u32") * OFFSET_STEP / 1000  # nm
            self.state["standard_wavelength"] = round(self._standard, 4)
            self.state["channels"] = [self._read_channel(None)]
            if self.mainboard_address:
                self._read_gain()

    def run(self):
        while self.running:
            if self.sleep(self.poll_seconds):
                break
            with self.lock:  # a lost port or a silent laser raises here: the device goes offline and connects again
                self.state["channels"][0] = self._read_channel(self.state["channels"][0])
                if self.mainboard_address:
                    self._read_gain()

    def close(self):
        link = getattr(self, "_link", None)
        if link is not None:
            link.close()  # emission is left as it is

    # protocol ----------------------------------------------------------------------------------------------------------------------
    def _exchange(self, address: int, kind: int, register: int, data: bytes, what: str) -> bytes:
        """Sends a read or write and returns the data of its answer. Retries a timeout, a busy module and a damaged answer."""
        link, request = self._link, telegram(address, kind, register, data)
        expected = DATAGRAM if kind == READ else ACK
        problem = None
        for attempt in range(self.attempts):
            with link.lock:
                if self._late:  # an answer that came after its timeout must not be taken for the next one
                    self._late = False
                    link.flush_input(wait=0.1)
                link.write_raw(request)
                try:
                    answer, payload = self._answer(address, register)
                except TransportTimeout as e:
                    self._late, problem = True, e
                    continue
                except ValueError as e:  # damaged on the way
                    self._late, problem = True, e
                    continue
            if answer == expected:
                return payload
            if answer == NACK:
                raise ValueError(f"The laser refused {what} (register 0x{register:02X}): not understood, not applicable or not allowed")
            problem = f"the module answered {KINDS.get(answer, answer)}"
            time.sleep(0.05)
        if isinstance(problem, TransportTimeout):
            raise TransportTimeout(f"No answer to {what} (register 0x{register:02X}) from address {address} after {self.attempts} tries")
        raise ConnectionLost(f"No valid answer to {what} (register 0x{register:02X}) after {self.attempts} tries: {problem}")

    def _answer(self, address: int, register: int) -> tuple[int, bytes]:
        """Reads telegrams until the one for this request comes (a late answer to an earlier one is passed over)."""
        end = time.monotonic() + self.timeout_s
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise TransportTimeout(f"No answer from address {address}")
            line = self._link.read(timeout=left).encode("latin-1")
            if SOT not in line:
                continue  # noise between telegrams
            destination, source, kind, reg, payload = parse(line)
            if destination == HOST and source == address and (reg == register or (kind in (ACK, NACK, CRC_ERROR, BUSY) and reg == 0)):
                return kind, payload

    def _read(self, address: int, register: int, fmt: str) -> int:
        return unpack(fmt, self._exchange(address, READ, register, b"", f"the read of register 0x{register:02X}"))

    def _write(self, address: int, register: int, fmt: str, value: int, what: str) -> None:
        self._exchange(address, WRITE, register, pack(fmt, value), what)

    # state -------------------------------------------------------------------------------------------------------------------------
    def _read_channel(self, old: dict | None) -> dict:
        a = self.address
        status = self._read(a, STATUS, "u16")
        reasons = [text for bit, text in STATUS_BITS.items() if status & (1 << bit)]
        if status & (1 << 15):
            reasons.append(f"error code {self._read(a, ERROR_CODE, 'u8')}")
        setup = self._read(a, SETUP, "u16")
        self.state["pump_mode"] = "current" if setup & CURRENT_MODE_BIT else "power"
        self.state["supply_voltage"] = self._read(a, SUPPLY_VOLTAGE, "u16") / 1000
        target = self._standard + self._read(a, OFFSET_SETPOINT, "s16") * OFFSET_STEP / 1000
        actual = self._standard + self._read(a, OFFSET_READOUT, "s32") * OFFSET_STEP / 1000
        channel = old if old is not None else {}
        channel.update({
            "is_on": bool(status & 1),
            "target_power": round(self._read(a, POWER_SETPOINT, "u16") * POWER_STEP, 8),
            "power_unit": "W",
            "status": ", ".join(reasons) or "ok",
            "actual_power": round(self._read(a, OUTPUT_POWER, "u16") * POWER_STEP, 8),
            "power_min": 0.0,
            "power_max": self._power_max,
            "temperature": self._read(a, MODULE_TEMPERATURE, "s16") / 10,
            "is_interlock_ok": not status & (1 << 1),
            "tuning": {"target_wavelength": round(target, 5), "actual_wavelength": round(actual, 5),
                       "wavelength_min": round(self._standard + self.offset_min / 1000, 5),
                       "wavelength_max": round(self._standard + self.offset_max / 1000, 5)},
        })
        self._status = status
        return channel

    @property
    def _power_max(self) -> float:
        return float(self.power_max) if self.power_max > 0 else REGISTER_POWER_MAX

    def _read_gain(self):
        self.state["modulation_gain"] = (self._read(self.mainboard_address, MODULATION_GAIN, "u32") & 0xFFFF) / 10

    def _refresh(self):
        self.state["channels"][0] = self._read_channel(self.state["channels"][0])

    @staticmethod
    def _check(channel: int):
        if channel != 0:
            raise ValueError(f"The Koheras has one channel, 0, not {channel}")

    # actions -----------------------------------------------------------------------------------------------------------------------
    @action
    def set_on(self, channel: int, is_on: bool):
        """Switches emission on or off. Refused while the interlock is open or the module is disabled; the laser itself delays the light
        by its emission delay (1.5 s from the factory)."""
        self._check(channel)
        with self.lock:
            if is_on:
                self._refresh()
                blocked = [text for bit, text in STATUS_BITS.items() if bit in (1, 4) and self._status & (1 << bit)]
                if blocked:
                    raise ValueError(f"Emission cannot be switched on: {', '.join(blocked)}")
            self._write(self.address, EMISSION, "u8", 1 if is_on else 0, "emission " + ("on" if is_on else "off"))
            self._refresh()
            if bool(is_on) != self.state["channels"][0]["is_on"]:
                raise ValueError(f"The laser did not switch emission {'on' if is_on else 'off'}: {self.state['channels'][0]['status']}")

    @action
    def set_power(self, channel: int, power: float):
        """The output power in W (0.01 mW steps, up to the option power_max). Refused in constant-current mode, where the module ignores it."""
        self._check(channel)
        if not 0 <= power <= self._power_max + 1e-12:
            raise ValueError(f"The power must be between 0 and {self._power_max:g} W, not {power:g} W")
        with self.lock:
            if self.state["pump_mode"] == "current":
                raise ValueError("The laser runs in constant-current mode (setup bit 8 of register 0x31), where it ignores the power setpoint; "
                                 "switch it to power mode with NKT's CONTROL software")
            self._write(self.address, POWER_SETPOINT, "u16", round(power / POWER_STEP), f"the power {power:g} W")
            self._refresh()

    @action
    def set_wavelength(self, channel: int, wavelength: float):
        """The wavelength in nm, within the channel's tuning.wavelength_min to wavelength_max (0.1 pm steps). Returns once the laser's offset
        readout is within wavelength_tolerance of it (thermal tuning: seconds), or raises after settle_timeout."""
        self._check(channel)
        offset = (wavelength - self._standard) * 1000  # pm
        if not self.offset_min - 1e-9 <= offset <= self.offset_max + 1e-9:
            tuning = self.state["channels"][0]["tuning"]
            raise ValueError(f"{wavelength:.4f} nm is outside the tuning range {tuning['wavelength_min']:.4f} to {tuning['wavelength_max']:.4f} nm "
                             f"(options offset_min/offset_max, {self.offset_min:g} to {self.offset_max:g} pm)")
        counts = round(offset / OFFSET_STEP)
        if not -32768 <= counts <= 32767:
            raise ValueError(f"An offset of {offset:g} pm does not fit the laser's register (+-3276.7 pm)")
        with self.lock:
            self._write(self.address, OFFSET_SETPOINT, "s16", counts, f"the wavelength {wavelength:.4f} nm")
            self._refresh()
        end = time.monotonic() + self.settle_timeout
        while True:  # not under the lock: the poll goes on meanwhile
            with self.lock:
                readout = self._read(self.address, OFFSET_READOUT, "s32") * OFFSET_STEP
            if abs(readout - counts * OFFSET_STEP) <= self.wavelength_tolerance:
                with self.lock:
                    self._refresh()
                return
            if time.monotonic() >= end or self.sleep(0.2):
                with self.lock:
                    self._refresh()
                raise RuntimeError(f"The laser did not reach {wavelength:.4f} nm within {self.settle_timeout:g} s; it is at "
                                   f"{self._standard + readout / 1000:.4f} nm")

    @action
    def set_modulation_gain(self, channel: int, gain: float):
        """The wavelength modulation gain of an ADJUSTIK's mainboard, in % (0 to 100, 0.1 steps; needs the option mainboard_address)."""
        self._check(channel)
        if not self.mainboard_address:
            raise ValueError("Set the option 'mainboard_address' (128 for an ADJUSTIK K822) to use the modulation gain")
        if not 0 <= gain <= 100:
            raise ValueError(f"The modulation gain must be between 0 and 100 %, not {gain:g}")
        with self.lock:
            self._write(self.mainboard_address, MODULATION_GAIN, "u32", 39 << 16 | round(gain * 10), f"the modulation gain {gain:g} %")
            self._read_gain()

    @action
    def simulate_interlock(self, is_open: bool):
        """Simulation only: opens or closes the simulated laser's interlock (opening it stops the emission)."""
        if not self.simulate:
            raise ValueError("Only a simulated laser has an interlock to open from here")
        fake = type(self)._fake
        fake.interlock_open = bool(is_open)
        if is_open:
            fake.emission = 0
        with self.lock:
            self._refresh()
