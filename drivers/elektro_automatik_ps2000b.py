# /// script
# requires-python = ">=3.11"
# dependencies = ["pyserial"]
# ///
# title: Elektro-Automatik PS 2000 B power supply
# maker: Elektro-Automatik
# category: power
"""Single models, and outputs 1 and 2 of the triple models; USB (a virtual COM port).

Elektro-Automatik PS 2000 B laboratory power supplies (single models such as the PS 2042-06 B or PS 2084-05 B, and the triple
models, PS 2342-10 B and others, whose outputs 1 and 2 are channels 0 and 1; their fixed third output cannot be controlled) over the
USB port, which appears as a virtual COM port (`port`; 115200 baud, 8 data bits, odd parity, 1 stop bit, fixed at the device; on
Windows with EA's USB driver, on Linux and macOS the system's CDC driver).

The supply speaks EA's binary telegram protocol, which this driver implements: start delimiter (message type, direction, data length),
device node (the output), object number, up to 16 data bytes and a 16-bit checksum (the sum of all bytes before it). Set and actual
values are percent of the nominal value, 25600 (0x6400) being 100 %; the nominal voltage, current and power are read from the device
at the start and are the channel's `voltage_max`, `current_max` and `power_max`. There are at least 50 ms between two telegrams (the
guide's minimum; faster ones may go unanswered).

* The supply accepts settings only in **remote** mode, and in remote its front panel controls are locked (also its output button). The
  driver switches each output to remote at the start and gives it back to the front panel at close (`is_remote` says which); remote is
  taken again before a setting if someone took it back at the panel. Remote never changes the output.
* **No restart switches an output on, and connect never switches one off either:** connecting reads and takes remote, nothing more.
* Every `poll_seconds` the actual voltage and current, the set values, the over-voltage limit and the status (output, CV/CC, alarms)
  are read, so changes made before remote was taken, or after it was given back, show. `mode` is None while the output is off.
* The protections OVP, OCP, OPP (power) and OT (temperature) switch the output off; `is_tripped` says so and `alarms` which one.
  `clear_trip` switches the output off and acknowledges the alarms (the output stays off). The over-voltage limit cannot be switched off.
* A value outside 0 to the nominal value (the OVP: 0 to 110 % of it) is a ValueError before anything is sent; the supply's own
  refusals (upper or lower limit exceeded, locked at its front panel) are ValueErrors too.

`simulate = True` answers the protocol from a PS 2042-06 B that is not there (the bytes go through the driver's own encoding and
decoding): the output drives a resistor (10 ohm; `simulate_load` changes it), goes into constant current when the load would draw
more than the limit, and its OVP trips.

Written from EA's "PS 2000 B Programming Guide" (28.05.2014, the object list of its German part, the telegrams of its examples) and
the PS 2000 B user manual; ideas from pylablib's `ElektroAutomatik.base` (Alexey Shkarin); no code taken. Where they differ: the guide
puts constant current at bit 2 of the status (its example 0x05 = output on, CC), pylablib reads bit 1 (this driver follows the guide);
the guide gives the OVP and OCP thresholds as "% of 1.1 * Unom * 256", which this driver reads as pylablib does (the same scale as the
set value, up to 110 %); floats are big-endian (pylablib; the guide does not say). Not known: whether giving back remote changes the
output (it should not: it is a different bit). The 2020 TFT models of the series speak SCPI and ModBus instead and are not covered.
**Untested on hardware.**"""

import struct
import threading

from laborchestra import Device, action
from laborchestra.profiles import PowerSupply
from laborchestra.transport import ConnectionLost, Serial, Transport, TransportTimeout

# objects of the PS 2000 B (number, data length)
DEVICE_TYPE, SERIAL_NUMBER, NOMINAL_VOLTAGE, NOMINAL_CURRENT, NOMINAL_POWER = 0, 1, 2, 3, 4
MANUFACTURER, SOFTWARE, DEVICE_CLASS = 8, 9, 19
OVP_THRESHOLD, OCP_THRESHOLD, SET_VOLTAGE, SET_CURRENT, CONTROL, ACTUAL, SET_VALUES = 38, 39, 50, 51, 54, 71, 72
LENGTH = {DEVICE_TYPE: 16, SERIAL_NUMBER: 16, NOMINAL_VOLTAGE: 4, NOMINAL_CURRENT: 4, NOMINAL_POWER: 4, MANUFACTURER: 16, SOFTWARE: 16,
          DEVICE_CLASS: 2, OVP_THRESHOLD: 2, OCP_THRESHOLD: 2, SET_VOLTAGE: 2, SET_CURRENT: 2, CONTROL: 2, ACTUAL: 6, SET_VALUES: 6}
# object 54, mask and control byte
OUTPUT_ON, OUTPUT_OFF, REMOTE_ON, REMOTE_OFF, ACKNOWLEDGE = b"\x01\x01", b"\x01\x00", b"\x10\x10", b"\x10\x00", b"\x0a\x0a"
FULL = 25600  # 0x6400 = 100 %
ERRORS = {0x03: "checksum incorrect", 0x04: "start delimiter incorrect", 0x05: "wrong address for the output", 0x07: "object not defined",
          0x08: "object length incorrect", 0x09: "read/write permission violated", 0x0F: "the device is locked (not in remote, or locked at its front panel)",
          0x30: "upper limit of the object exceeded", 0x31: "lower limit of the object exceeded"}
REFUSALS = {0x0F, 0x30, 0x31}  # the value or the moment does not suit the supply: a ValueError for the caller
ALARMS = {4: "over_voltage", 5: "over_current", 6: "over_power", 7: "over_temperature"}  # bits of the second status byte


class Ps2000bError(RuntimeError):
    """The supply answered a telegram with an error code."""

    def __init__(self, code: int, what: str):
        self.code = code
        super().__init__(f"The supply answered {what} with error 0x{code:02X}: {ERRORS.get(code, 'unknown')}")


def checksum(body: bytes) -> bytes:
    return (sum(body) & 0xFFFF).to_bytes(2, "big")


def telegram(obj: int, data: bytes = b"", node: int = 0, query: bool = False) -> bytes:
    """A telegram to the supply: a query of `obj` (the length is the one of its reply) or data to send to it."""
    length = LENGTH[obj] if query else len(data)
    if not 1 <= length <= 16:
        raise ValueError(f"A telegram carries 1 to 16 bytes, not {length}")
    sd = (0x40 if query else 0xC0) | 0x20 | 0x10 | (length - 1)  # message type, single cast, to the device, length - 1
    body = bytes([sd, node, obj]) + (b"" if query else data)
    return body + checksum(body)


def percent(value: float, nominal: float) -> int:
    """A value in volts or amperes as the supply's percent value (25600 = 100 %)."""
    return round(FULL * value / nominal)


def decode_status(data: bytes, nominal_voltage: float, nominal_current: float) -> dict:
    """The six bytes of object 71 (status and actual values) or 72 (status and set values)."""
    remote, flags, u, i = data[0], data[1], *struct.unpack(">HH", data[2:6])
    return {"is_remote": remote & 0x03 == 0x01, "is_on": bool(flags & 0x01), "is_cc": bool(flags & 0x04),
            "alarms": [name for bit, name in ALARMS.items() if flags >> bit & 1],
            "voltage": u * nominal_voltage / FULL, "current": i * nominal_current / FULL}


def text(data: bytes) -> str:
    return data.split(b"\x00", 1)[0].decode("ascii", "replace").strip()


class _FakePs2000b(Transport):
    """A PS 2042-06 B that is not there, for `simulate`: it answers the telegrams as the guide says (also with its error codes) and
    its output drives a resistor."""

    NOMINAL = (42.0, 6.0, 100.0)

    def __init__(self, **kw):
        super().__init__(termination="", **kw)
        self.set_u, self.set_i, self.ovp, self.ocp = 0, FULL, round(FULL * 1.1), round(FULL * 1.1)
        self.on = self.remote = False
        self.alarms = 0
        self.load = 10.0
        self.unplugged = False
        self.telegrams: list[bytes] = []
        self._out = b""
        self._mutex = threading.Lock()

    def _open(self):
        if self.unplugged:
            raise ConnectionLost("The supply is not connected")

    def _close(self):
        pass

    def output(self) -> tuple[float, float, bool]:
        """Voltage, current and whether it is in constant current."""
        u_nom, i_nom, _ = self.NOMINAL
        if not self.on:
            return 0.0, 0.0, False
        u, i = self.set_u * u_nom / FULL, self.set_i * i_nom / FULL
        if u / self.load > i:
            return i * self.load, i, True
        return u, u / self.load, False

    def _status(self, values: tuple[float, float]) -> bytes:
        u_nom, i_nom, _ = self.NOMINAL
        flags = (0x01 if self.on else 0) | (0x04 if self.output()[2] else 0) | self.alarms
        return bytes([0x01 if self.remote else 0x00, flags]) + struct.pack(">HH", round(values[0] * FULL / u_nom), round(values[1] * FULL / i_nom))

    def _answer(self, node: int, obj: int, data: bytes) -> None:
        body = bytes([0x80 | (len(data) - 1), node, obj]) + data
        with self._mutex:
            self._out += body + checksum(body)

    def _send(self, data: bytes) -> None:
        if self.unplugged:
            raise OSError("the USB cable is unplugged")
        self.telegrams.append(bytes(data))
        if len(self.telegrams) > 2000:
            del self.telegrams[:1000]
        sd, node, obj, payload = data[0], data[1], data[2], data[3:-2]
        if checksum(data[:-2]) != data[-2:]:
            return self._answer(node, 0xFF, b"\x03")
        if sd & 0x30 != 0x30 or sd >> 6 not in (1, 3):
            return self._answer(node, 0xFF, b"\x04")
        if node != 0:
            return self._answer(node, 0xFF, b"\x05")  # a single model has one node
        if obj not in LENGTH:
            return self._answer(node, 0xFF, b"\x07")
        length = (sd & 0x0F) + 1
        if sd >> 6 == 1:  # a query
            if length != LENGTH[obj]:
                return self._answer(node, 0xFF, b"\x08")
            return self._answer(node, obj, self._read(obj))
        if length != len(payload) or length != LENGTH[obj]:
            return self._answer(node, 0xFF, b"\x08")
        self._answer(node, 0xFF, bytes([self._write(obj, payload)]))

    def _read(self, obj: int) -> bytes:
        u_nom, i_nom, p_nom = self.NOMINAL
        if obj in (NOMINAL_VOLTAGE, NOMINAL_CURRENT, NOMINAL_POWER):
            return struct.pack(">f", self.NOMINAL[obj - NOMINAL_VOLTAGE])
        strings = {DEVICE_TYPE: "PS 2042-06B", SERIAL_NUMBER: "1234567890", MANUFACTURER: "EA Elektro-Automatik", SOFTWARE: "V2.11 01.08.12"}
        if obj in strings:
            return strings[obj].encode().ljust(16, b"\x00")[:15] + b"\x00"
        if obj == DEVICE_CLASS:
            return b"\x00\x10"
        if obj in (OVP_THRESHOLD, OCP_THRESHOLD, SET_VOLTAGE, SET_CURRENT):
            return struct.pack(">H", {OVP_THRESHOLD: self.ovp, OCP_THRESHOLD: self.ocp, SET_VOLTAGE: self.set_u, SET_CURRENT: self.set_i}[obj])
        if obj == ACTUAL:
            return self._status(self.output()[:2])
        if obj == SET_VALUES:
            return self._status((self.set_u * u_nom / FULL, self.set_i * i_nom / FULL))
        return b"\x00" * LENGTH[obj]

    def _write(self, obj: int, payload: bytes) -> int:
        if obj == CONTROL:
            mask, bits = payload
            if mask == 0x10:
                self.remote = bool(bits & 0x10)
                return 0
            if not self.remote:
                return 0x0F
            if mask == 0x01:
                self.on = bool(bits & 0x01) and not self.alarms  # an alarm keeps it off until it is acknowledged
            elif mask == 0x0A:
                self.alarms = 0
            self._protect()
            return 0
        if obj not in (OVP_THRESHOLD, OCP_THRESHOLD, SET_VOLTAGE, SET_CURRENT):
            return 0x09
        if not self.remote:
            return 0x0F
        value = struct.unpack(">H", payload)[0]
        if value > (round(FULL * 1.1) if obj in (OVP_THRESHOLD, OCP_THRESHOLD) else FULL):
            return 0x30
        setattr(self, {OVP_THRESHOLD: "ovp", OCP_THRESHOLD: "ocp", SET_VOLTAGE: "set_u", SET_CURRENT: "set_i"}[obj], value)
        self._protect()
        return 0

    def _protect(self) -> None:
        u, i, _ = self.output()
        if self.on and u > self.ovp * self.NOMINAL[0] / FULL:
            self.on, self.alarms = False, self.alarms | 0x10

    def _recv_some(self, timeout: float) -> bytes:
        if self.unplugged:
            raise OSError("the USB cable is unplugged")
        with self._mutex:
            data, self._out = self._out, b""
        if not data:
            threading.Event().wait(min(timeout, 0.01))
        return data


class ElektroAutomatikPs2000b(Device):
    profiles = [PowerSupply]

    port: str = ""  # the virtual COM port of its USB connection
    option_choices = {"port": "serial_ports"}
    simulate = False
    poll_seconds = 1.0
    timeout_s = 1.0
    min_interval_s = 0.05  # the guide's minimum time between two telegrams
    units = {"channels.*.power_max": "W"}

    state = {"simulated": False, "model": None, "serial_number": None, "manufacturer": None, "firmware": None, "channels": []}
    _fake = None  # the simulated supply, kept across restarts of the device in the same worker (as a supply keeps its settings)

    def connect(self):
        self.state["simulated"] = self.simulate
        if self.simulate:
            if type(self)._fake is None:
                type(self)._fake = _FakePs2000b(timeout=self.timeout_s, min_interval=self.min_interval_s)
            self._link = type(self)._fake
        elif not self.port:
            raise ValueError("Set the option 'port' (the supply's virtual COM port), or 'simulate' to run without hardware")
        else:
            self._link = Serial(self.port, 115200, parity="O", stopbits=1, timeout=self.timeout_s, termination="", min_interval=self.min_interval_s)
        self._link.open()
        self._late = False
        with self.lock:
            info = {"model": text(self._query(DEVICE_TYPE)), "serial_number": text(self._query(SERIAL_NUMBER)),
                    "manufacturer": text(self._query(MANUFACTURER)), "firmware": text(self._query(SOFTWARE))}
            kind = struct.unpack(">H", self._query(DEVICE_CLASS))[0]
            if kind not in (0x0010, 0x0018):
                self.log.warning("Unknown device class 0x%04X; taken as a single-output supply", kind)
            self._nominal = []
            for node in range(2 if kind == 0x0018 else 1):  # a triple: outputs 1 and 2 are nodes 0 and 1
                u, i, p = (struct.unpack(">f", self._query(obj, node))[0] for obj in (NOMINAL_VOLTAGE, NOMINAL_CURRENT, NOMINAL_POWER))
                self._nominal.append((u, i, p))
            for node in range(len(self._nominal)):
                self._send(CONTROL, REMOTE_ON, node)  # settings need remote; the output is not touched
            channels = [self._read_node(node) for node in range(len(self._nominal))]
        self.state.update(info, channels=channels)

    def run(self):
        while self.running:
            if self.sleep(self.poll_seconds):
                break
            self._read_all()  # a lost port raises here: the device goes offline and reconnects by itself

    def close(self):
        link = getattr(self, "_link", None)
        if link is None:
            return
        if link.is_open:
            for node in range(len(getattr(self, "_nominal", []))):
                try:
                    with self.lock:
                        self._send(CONTROL, REMOTE_OFF, node)  # the front panel has the supply again
                except (ConnectionLost, TransportTimeout, Ps2000bError, ValueError) as e:  # ValueError: locked at the front panel
                    self.log.debug("Could not give output %d back to the front panel: %s", node + 1, e)
        link.close()

    # protocol ----------------------------------------------------------------------------------------------------------------------
    def _exchange(self, data: bytes, what: str) -> tuple[int, bytes]:
        link = self._link
        with link.lock:
            if self._late:  # a reply that came after its timeout must not be taken for the next one
                self._late = False
                link.flush_input(wait=0.2)
            link.write_raw(data)
            try:
                head = link.read_bytes(3)
                sd, node, obj = head
                body = link.read_bytes((sd & 0x0F) + 1)
                cs = link.read_bytes(2)
            except TransportTimeout:
                self._late = True
                raise
        if checksum(head + body) != cs:
            self._late = True
            raise ConnectionLost(f"The supply's reply to {what} has a wrong checksum: {(head + body + cs).hex(' ')}")
        if sd >> 6 != 0x02 or sd & 0x30:
            self._late = True
            raise ConnectionLost(f"The supply's reply to {what} is not an answer: {(head + body + cs).hex(' ')}")
        if obj == 0xFF and body[0]:
            code = body[0]
            if code in REFUSALS:
                raise ValueError(f"The supply refused {what}: {ERRORS[code]}")
            raise Ps2000bError(code, what)
        return obj, body

    def _query(self, obj: int, node: int = 0) -> bytes:
        what = f"the query of object {obj}"
        got, body = self._exchange(telegram(obj, node=node, query=True), what)
        if got != obj:
            raise RuntimeError(f"The supply answered {what} with object {got}")
        return body

    def _send(self, obj: int, data: bytes, node: int = 0) -> None:
        self._exchange(telegram(obj, data, node), f"object {obj} = {data.hex(' ')}")

    # state ---------------------------------------------------------------------------------------------------------------------------
    def _read_node(self, node: int) -> dict:
        u_nom, i_nom, p_nom = self._nominal[node]
        actual = decode_status(self._query(ACTUAL, node), u_nom, i_nom)
        wanted = decode_status(self._query(SET_VALUES, node), u_nom, i_nom)
        ovp = struct.unpack(">H", self._query(OVP_THRESHOLD, node))[0] * u_nom / FULL
        on = actual["is_on"]
        return {"target_voltage": round(wanted["voltage"], 4), "current_limit": round(wanted["current"], 5),
                "actual_voltage": round(actual["voltage"], 4), "actual_current": round(actual["current"], 5), "is_on": on,
                "mode": ("constant_current" if actual["is_cc"] else "constant_voltage") if on else None,
                "voltage_max": u_nom, "current_max": i_nom, "power_max": p_nom, "over_voltage_limit": round(ovp, 4),
                "is_tripped": bool(actual["alarms"]), "alarms": actual["alarms"], "is_remote": actual["is_remote"]}

    def _read_all(self):
        with self.lock:
            values = [self._read_node(node) for node in range(len(self._nominal))]
        for channel, v in zip(self.state["channels"], values):
            channel.update(v)

    def _read(self, channel: int):
        with self.lock:
            values = self._read_node(channel)
        self.state["channels"][channel].update(values)

    def _node(self, channel: int) -> int:
        if not 0 <= channel < len(self._nominal):
            raise ValueError(f"The {self.state['model']} has channels 0 to {len(self._nominal) - 1}, not {channel}")
        return channel

    def _setting(self, node: int, obj: int, data: bytes) -> None:
        """A setting in remote mode (taken again if it was given back at the front panel)."""
        with self.lock:
            if not decode_status(self._query(ACTUAL, node), 1, 1)["is_remote"]:
                self._send(CONTROL, REMOTE_ON, node)
            self._send(obj, data, node)

    # actions -------------------------------------------------------------------------------------------------------------------------
    @action
    def set_voltage(self, channel: int, voltage: float):
        """The target voltage in volts (0 to the nominal voltage)."""
        node = self._node(channel)
        top = self._nominal[node][0]
        if not 0 <= voltage <= top:
            raise ValueError(f"Voltage {voltage:g} V is outside 0 to {top:g} V for channel {channel}")
        self._setting(node, SET_VOLTAGE, struct.pack(">H", percent(voltage, top)))
        self._read(channel)

    @action
    def set_current_limit(self, channel: int, current: float):
        """The current limit in amperes (0 to the nominal current)."""
        node = self._node(channel)
        top = self._nominal[node][1]
        if not 0 <= current <= top:
            raise ValueError(f"Current {current:g} A is outside 0 to {top:g} A for channel {channel}")
        self._setting(node, SET_CURRENT, struct.pack(">H", percent(current, top)))
        self._read(channel)

    @action
    def set_on(self, channel: int, is_on: bool):
        """Switches the output on or off."""
        node = self._node(channel)
        if is_on and self.state["channels"][channel].get("is_tripped"):
            raise ValueError(f"A protection switched channel {channel} off ({', '.join(self.state['channels'][channel]['alarms'])}); call clear_trip first")
        self._setting(node, CONTROL, OUTPUT_ON if is_on else OUTPUT_OFF)
        self._read(channel)

    @action
    def set_over_voltage_limit(self, channel: int, voltage: float | None):
        """The over-voltage protection in volts (0 to 110 % of the nominal voltage); it cannot be switched off."""
        node = self._node(channel)
        if voltage is None:
            raise ValueError("The over-voltage protection of the PS 2000 B cannot be switched off, only its level set")
        nominal = self._nominal[node][0]
        if not 0 <= voltage <= 1.1 * nominal:
            raise ValueError(f"Over-voltage limit {voltage:g} V is outside 0 to {1.1 * nominal:g} V for channel {channel}")
        self._setting(node, OVP_THRESHOLD, struct.pack(">H", percent(voltage, nominal)))
        self._read(channel)

    @action
    def clear_trip(self, channel: int):
        """Acknowledges the alarms of a protection that switched the output off (the output is switched off first and stays off)."""
        node = self._node(channel)
        self._setting(node, CONTROL, OUTPUT_OFF)
        self._setting(node, CONTROL, ACKNOWLEDGE)
        self._read(channel)

    @action
    def simulate_load(self, channel: int, resistance: float):
        """Only when simulating: the resistance (ohm) the output drives; a small one makes it go into constant current."""
        if not self.simulate:
            raise ValueError("Only available with simulate = True")
        self._node(channel)
        if resistance <= 0:
            raise ValueError("The resistance must be above 0 ohm")
        type(self)._fake.load = resistance
        with self.lock:
            type(self)._fake._protect()
        self._read(channel)
