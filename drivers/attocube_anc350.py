# /// script
# requires-python = ">=3.11"
# dependencies = ["pyusb>=1.2", "libusb-package"]  # raw USB through libusb
# ///
# title: Attocube ANC350 closed-loop piezo controller
# maker: Attocube
# category: motion
"""Three axes with /RES or /NUM sensors: closed loop and steps; USB, without Attocube's DLL.

Attocube ANC350 closed-loop piezo controller (three axes, /RES or /NUM sensors) on USB. The driver speaks the controller's binary
USB protocol itself; Attocube's DLL (anc350v2/v3/v4) is not used.

**Connection:** the ANC350 is not a COM port but a raw USB device (vendor 0x16C0, product 0x055B; bulk endpoints 0x02 out, 0x86 in),
opened through libusb (`pyusb`, `libusb-package`). Several controllers are told apart by `usb_index` (0, 1, ... in the order the
system lists them). **On Windows** libusb needs a driver it can use: pylablib, which was used with real controllers, opens the ANC350
through libusb0 (libusb-win32), which is what Attocube's older USB driver is built on, so with that driver installed it may work as
it is (`usb_backend` "libusb0"); otherwise install WinUSB for the device with Zadig (zadig.akeo.ie; Attocube's software then no longer
sees the controller until its driver is put back). **On Linux** a udev rule that lets the user open the device. The Ethernet option of
the ANC350 is not supported. **This connection is the least certain part of the driver:** which driver Attocube's current installer
puts on Windows, and whether newer firmware (v4) keeps the same USB ids and protocol, is not known.

**Protocol (as pylablib implements it):** a telegram is little-endian 32-bit words: the length of the rest, the opcode (0 set, 1 get,
3 acknowledgement, 4 a value the controller sends by itself), the address, the index (the axis, 0 to 2), a correlation number, and
the data. A get is answered by an acknowledgement with the same correlation number: a reason (0 ok, 2 value out of range, ...) and
the value. Sets are sent without asking for an acknowledgement, as pylablib does, and are read back where it matters. The values the
controller pushes are switched off at the start and read past.

**Modes and units (the Positioner profile):**

* `closed_loop`: positions from the sensor, micrometres for a linear positioner and degrees for a rotator (the channel's `type`, an
  option: the controller counts nm for one and micro-degrees for the other, as its display shows um and m°; the micro-degrees are an
  inference from that, not read in a document). `set_position` sets the target and runs the controller's approach until the position
  is within `target_range` of it, then ends the approach (the axis does not keep correcting).
* `step`: single steps (`set_position` and `move_by` in steps, counted by the driver from 0 when the mode was set), at the step
  frequency (`set_velocity`, steps per second); a step's size follows the amplitude (`set_amplitude`, 0 to 70 V).

A move switches the axis' output on (after a restart of the controller every output is grounded; the device never switches one on
when it starts). `set_output` switches it off again. Extras: `set_frequency` (1 to 5000 Hz, also the speed of the approach),
`set_amplitude`, `set_target_range`, `measure_capacitance` (nF). `is_referenced` is the controller's "reference valid" (a /NUM
sensor after it crossed its reference mark; a /RES sensor is absolute). `stop` ends the approach, continuous moves and single steps.

`simulate = True` replaces the USB device by a fake that answers the protocol (telegrams in, telegrams out, pushed values, moves
that take time, an end of travel), so the driver's own encoding and decoding run. A lost USB connection makes the device offline; it
reconnects.

Written from the ANC350 user manual (v4.0.11: ranges of amplitude and frequency, units, the status shown) and the protocol as
pylablib's `Attocube.anc350` (Alexey Shkarin) implements it, which was used with real controllers; ideas from pylablib's anc350
module, no code taken. The addresses of `stop` for the approach (0x040D set to 0) and the scale of a rotator are guesses. Untested on
hardware."""

import struct
import threading
import time

from laborchestra import Device, action
from laborchestra.profiles import Positioner
from laborchestra.transport import ConnectionLost, Transport, TransportTimeout

VENDOR, PRODUCT, OUT, IN, READ_SIZE = 0x16C0, 0x055B, 0x02, 0x86, 512
SET, GET, ACK, TELL = 0, 1, 3, 4  # opcodes
# addresses (pylablib's anc350 module); per axis unless noted
SYNC = 0x000A  # controller
UPDATES = 0x0145  # controller: push values (TELL) or not
HARDWARE_ID = 0x0168  # controller
AMPLITUDE = 0x0400  # mV
FREQUENCY = 0x0401  # Hz
STATUS = 0x0404  # bits below
TARGET = 0x0408  # nm (linear) or micro-degrees (rotator)
RUN_TARGET = 0x040D  # 1: approach the target (closed loop)
CONTINUOUS_UP, CONTINUOUS_DOWN = 0x040E, 0x040F
STEP_UP, STEP_DOWN = 0x0410, 0x0411  # one step each time 1 is written
POSITION = 0x0415  # nm or micro-degrees
CAPACITANCE_START = 0x051E
CAPACITANCE = 0x0569  # pF
CONNECTED = 0x3002
MOVING = 0x302E
OUTPUT = 0x3030
TARGET_RANGE = 0x3036  # nm or micro-degrees: "target reached" within this
TARGET_REACHED = 0x3037
RUNNING, LIMIT, SENSOR_ERROR, SENSOR_DISCONNECTED, REFERENCE_VALID = 0x001, 0x002, 0x100, 0x400, 0x800  # STATUS bits
REASONS = {1: "invalid address", 2: "value out of range", 3: "telegram ignored", 4: "verify of data failed", 5: "wrong type of data", 99: "unknown error"}
SCALE = {"linear": 1000.0, "rotation": 1e6}  # register counts per um / per degree
UNIT = {"linear": "um", "rotation": "deg"}
AMPLITUDE_MAX = 70.0  # V (manual: 0 to 70 V; the positioner's own limit may be lower)
FREQUENCY_MAX = 5000  # Hz (manual: up to 5 kHz on one axis, 2 kHz when several move)


def encode(opcode: int, address: int, index: int, correlation: int, data: bytes = b"") -> bytes:
    """A telegram: the length of what follows it, opcode, address, index, correlation number (little-endian 32-bit words), then the data."""
    return struct.pack("<IIIII", 16 + len(data), opcode, address, index, correlation) + data


def decode(body: bytes) -> tuple[int, int, int, int, bytes]:
    """(opcode, address, index, correlation number, data) of a telegram without its length word."""
    if len(body) < 16:
        raise ValueError(f"A telegram of {len(body)} bytes is too short")
    opcode, address, index, correlation = struct.unpack("<IIII", body[:16])
    return opcode, address, index, correlation, body[16:]


class Anc350Error(RuntimeError):
    """The controller answered with a reason other than 0."""


class _Usb(Transport):
    """The ANC350 on USB: telegrams go to the bulk endpoint OUT and come from IN, through libusb (libusb0 first, as pylablib opens it,
    then the libusb-1.0 that libusb-package brings)."""

    def __init__(self, index: int = 0, backend: str = "auto", **kw):
        super().__init__(termination="", **kw)
        self.index, self.backend = index, backend
        self._dev = None
        self._timeouts: tuple = (TimeoutError,)

    def _find(self) -> list:
        try:
            import usb.core
        except ImportError as e:
            raise RuntimeError(f"USB needs the packages pyusb and libusb-package in the device's environment ({e})") from e
        self._timeouts = (TimeoutError, usb.core.USBTimeoutError)
        found = []
        if self.backend in ("auto", "libusb0"):
            import usb.backend.libusb0

            backend = usb.backend.libusb0.get_backend()
            if backend is not None:
                found = list(usb.core.find(find_all=True, idVendor=VENDOR, idProduct=PRODUCT, backend=backend))
        if not found and self.backend in ("auto", "libusb1"):
            import libusb_package

            try:
                found = list(libusb_package.find(find_all=True, idVendor=VENDOR, idProduct=PRODUCT))
            except usb.core.NoBackendError as e:
                raise RuntimeError(f"libusb could not be loaded ({e})") from e
        return found

    def _open(self) -> None:
        found = self._find()
        if self.index >= len(found):
            raise ConnectionLost(f"No ANC350 with usb_index {self.index} on USB ({len(found)} found). Is it connected and switched on, and does libusb "
                                 "have a driver for it (on Windows: libusb-win32 or WinUSB, see the driver's description)?")
        self._dev = found[self.index]
        try:  # what an earlier session left (pushed values) would come before the first answer
            for _ in range(100):
                self._dev.read(IN, READ_SIZE, 20)
        except Exception as e:
            if not isinstance(e, self._timeouts):
                self._close()
                raise ConnectionLost(f"Cannot open the ANC350 on USB: {e} (on Linux: does a udev rule let this user open it?)") from e

    def _close(self) -> None:
        dev, self._dev = self._dev, None
        if dev is not None:
            try:
                import usb.util

                usb.util.dispose_resources(dev)
            except Exception:
                pass

    def _send(self, data: bytes) -> None:
        self._dev.write(OUT, data, int(self.timeout * 1000))

    def _recv_some(self, timeout: float) -> bytes:
        try:
            return bytes(self._dev.read(IN, READ_SIZE, max(1, int(timeout * 1000))))
        except Exception as e:
            if isinstance(e, self._timeouts):
                return b""
            raise


class _Protocol:
    """Gets and sets over the link; one question in flight, its acknowledgement found by its correlation number. Values the controller
    pushes, and acknowledgements nobody waits for (a late one, or one of a set), are read past."""

    def __init__(self, link: Transport):
        self.link = link
        self._correlation = 0
        self._late = False

    def _next(self) -> tuple[int, int, int, int, bytes]:
        length = struct.unpack("<I", self.link.read_bytes(4))[0]
        if not 16 <= length <= READ_SIZE:
            self.link.flush_input(wait=0.1)  # out of step: start again with the next telegram
            raise ValueError(f"The ANC350 sent a telegram of length {length}")
        return decode(self.link.read_bytes(length))

    def get(self, address: int, index: int = 0) -> int:
        with self.link.lock:
            if self._late:
                self._late = False
                self.link.flush_input(wait=0.1)
            self._correlation = self._correlation % 0xFFFF + 1
            correlation = self._correlation
            self.link.write_raw(encode(GET, address, index, correlation))
            end = time.monotonic() + self.link.timeout
            try:
                while True:
                    if time.monotonic() > end:
                        raise TransportTimeout(f"No answer from the ANC350 to the question for 0x{address:04X}")
                    opcode, _, _, number, data = self._next()
                    if opcode == ACK and number == correlation:
                        break
            except TransportTimeout:
                self._late = True
                raise
        reason = struct.unpack("<I", data[:4])[0] if len(data) >= 4 else 0
        if reason:
            message = f"The ANC350 answered the question for 0x{address:04X} (axis {index}) with: {REASONS.get(reason, f'reason {reason}')}"
            raise ValueError(message) if reason == 2 else Anc350Error(message)
        return struct.unpack("<i", data[4:8])[0] if len(data) >= 8 else 0

    def set(self, address: int, index: int, value: int) -> None:
        self.link.write_raw(encode(SET, address, index, 0, struct.pack("<i", int(value))))


class _FakeAnc350:
    """A simulated ANC350 on USB (the object pyusb would give): telegrams in, telegrams out. Positioners move at a speed that follows
    frequency and amplitude, stop at the end of their travel, and the controller pushes values until it is told not to."""

    def __init__(self, axes: int = 3, travel: float = 5e6):
        self.axes = [{"position": 0.0, "target": 0.0, "range": 1000, "run": 0, "continuous": 0, "amplitude": 30000, "frequency": 1000,
                      "output": 0, "connected": 1, "status_extra": 0, "limit": 0, "capacitance": 1024500, "updates_t": 0.0} for _ in range(axes)]
        self.axes[0]["status_extra"] = REFERENCE_VALID
        self.travel, self.updates, self.unplugged = travel, True, False
        self.out: list[bytes] = [encode(TELL, POSITION, 0, 0, struct.pack("<i", 0))]  # left from an earlier session
        self.written: list[bytes] = []
        self._t = time.monotonic()
        self._mutex = threading.Lock()

    def _speed(self, a: dict) -> float:
        return a["frequency"] * a["amplitude"] / 1000 * 2  # counts per second: 60 um/s at 30 V and 1 kHz

    def _advance(self) -> None:
        now = time.monotonic()
        dt, self._t = now - self._t, now
        for a in self.axes:
            if not a["output"]:
                continue
            if a["run"] and abs(a["target"] - a["position"]) > a["range"] / 2:
                step = min(self._speed(a) * dt, abs(a["target"] - a["position"]))
                a["position"] += step if a["target"] > a["position"] else -step
            elif a["continuous"]:
                a["position"] += a["continuous"] * self._speed(a) * dt
            if abs(a["position"]) > self.travel:
                a["position"], a["limit"] = max(-self.travel, min(self.travel, a["position"])), 1
            else:
                a["limit"] = 0

    def _moving(self, a: dict) -> bool:
        if not a["output"] or a["limit"]:
            return False
        return bool(a["continuous"]) or (a["run"] and abs(a["target"] - a["position"]) > a["range"] / 2)

    def _value(self, address: int, a: dict) -> int | None:
        reached = abs(a["target"] - a["position"]) <= a["range"]
        status = (RUNNING if self._moving(a) else 0) | (LIMIT if a["limit"] else 0) | a["status_extra"]
        return {HARDWARE_ID: -1, CONNECTED: a["connected"], OUTPUT: a["output"], MOVING: int(self._moving(a)), STATUS: status,
                TARGET: round(a["target"]), TARGET_RANGE: a["range"], TARGET_REACHED: int(reached), AMPLITUDE: a["amplitude"],
                FREQUENCY: a["frequency"], POSITION: round(a["position"]), CAPACITANCE: a["capacitance"]}.get(address)

    def _ack(self, address: int, index: int, correlation: int, reason: int, value: int = 0) -> None:
        self.out.append(encode(ACK, address, index, correlation, struct.pack("<Ii", reason, value)))

    def write(self, endpoint: int, data: bytes, timeout: int) -> int:
        assert endpoint == OUT
        if self.unplugged:
            raise OSError("No such device")
        data = bytes(data)
        self.written.append(data)
        with self._mutex:
            self._advance()
            length = struct.unpack("<I", data[:4])[0]
            opcode, address, index, correlation, payload = decode(data[4:4 + length])
            if self.updates:  # pushed values come between the answers
                self.out.append(encode(TELL, POSITION, 0, 0, struct.pack("<i", round(self.axes[0]["position"]))))
            if index >= len(self.axes):
                return self._ack(address, index, correlation, 1) or len(data)
            a = self.axes[index]
            if opcode == GET:
                value = self._value(address, a)
                self._ack(address, index, correlation, 1 if value is None else 0, value or 0)
            elif opcode == SET:
                value = struct.unpack("<i", payload[:4])[0]
                reason = self._set(address, a, value)
                if correlation:
                    self._ack(address, index, correlation, reason, value)
        return len(data)

    def _set(self, address: int, a: dict, value: int) -> int:
        if address == SYNC:
            return 0
        if address == UPDATES:
            self.updates = bool(value)
        elif address == OUTPUT:
            a["output"] = int(bool(value))
        elif address == TARGET:
            a["target"] = float(value)
        elif address == TARGET_RANGE:
            a["range"] = value
        elif address == RUN_TARGET:
            a["run"] = int(bool(value))
        elif address in (CONTINUOUS_UP, CONTINUOUS_DOWN):
            a["continuous"] = (1 if address == CONTINUOUS_UP else -1) if value else 0
        elif address in (STEP_UP, STEP_DOWN):
            if a["output"] and value:
                a["position"] += (1 if address == STEP_UP else -1) * a["amplitude"] / 1000 * 2
        elif address == AMPLITUDE:
            if not 0 <= value <= 70000:
                return 2
            a["amplitude"] = value
        elif address == FREQUENCY:
            if not 1 <= value <= 5000:
                return 2
            a["frequency"] = value
        elif address == CAPACITANCE_START:
            pass
        else:
            return 1
        return 0

    def read(self, endpoint: int, size: int, timeout: int) -> bytes:
        assert endpoint == IN and size == READ_SIZE
        if self.unplugged:
            raise OSError("No such device")
        with self._mutex:
            if self.out:
                return self.out.pop(0)
        time.sleep(min(timeout, 5) / 1000)
        raise TimeoutError


class AttocubeAnc350(Device):
    """Three closed-loop piezo axes on an Attocube ANC350. Positions are micrometres or degrees (closed loop) or steps (step mode)."""

    profiles = [Positioner]
    units = {"channels.*.amplitude": "V", "channels.*.frequency": "Hz", "channels.*.capacitance": "nF"}

    usb_index: int = 0  # which controller (0, 1, ... with several)
    usb_backend: str = "auto"  # "libusb0" (as pylablib; Attocube's older driver), "libusb1" (WinUSB from Zadig, Linux), or "auto": the first that finds it
    channels: list = [{"axis": 0, "type": "linear"}, {"axis": 1, "type": "linear"}, {"axis": 2, "type": "linear"}]  # axis 0 to 2; type "linear" (um) or "rotation" (deg)
    simulate = False  # no hardware: a fake controller with three positioners (5 mm of travel each way)
    poll_seconds = 0.5  # how often positions and status are read
    timeout_s = 2.0
    move_timeout_s = 120.0  # an approach that has not reached its target by then is stopped and fails

    state = {"simulated": False, "hardware_id": None, "channels": []}

    def connect(self):
        axes = []
        for c in self.channels:
            axis = c.get("axis") if isinstance(c, dict) else None
            if not isinstance(axis, int) or isinstance(axis, bool) or not 0 <= axis <= 2:
                raise ValueError(f"A channel needs an axis from 0 to 2: {c}")
            if c.get("type", "linear") not in SCALE:
                raise ValueError(f"A channel's type is \"linear\" or \"rotation\": {c}")
            axes.append(axis)
        if len(set(axes)) != len(axes):
            raise ValueError(f"Two channels have the same axis: {axes}")
        if self.usb_backend not in ("auto", "libusb0", "libusb1"):
            raise ValueError(f"usb_backend is \"auto\", \"libusb0\" or \"libusb1\", not {self.usb_backend!r}")
        self.state["simulated"] = self.simulate
        self._link = _Usb(self.usb_index, self.usb_backend, timeout=self.timeout_s)
        if self.simulate:
            if getattr(self, "_fake", None) is None:
                self._fake = _FakeAnc350()
            self._link._find = lambda: [self._fake]
        self._link.open()
        self._p = _Protocol(self._link)
        self._p.set(SYNC, 0, 0)
        self.state["hardware_id"] = self._p.get(HARDWARE_ID)
        self._p.set(UPDATES, 0, 0)  # no pushed values: everything is asked for
        self._stops, self._locks, self._counts = {}, {}, {}
        channels = []
        for i, c in enumerate(self.channels):
            kind, axis = c.get("type", "linear"), c["axis"]
            channel = {"type": kind, "unit": UNIT[kind], "mode": "closed_loop", "modes": ["closed_loop", "step"], "target_position": None,
                       "actual_position": None, "is_moving": False, "status": "ok", "is_referenced": False, "axis": axis,
                       "is_output_on": bool(self._p.get(OUTPUT, axis)), "amplitude": self._p.get(AMPLITUDE, axis) / 1000,
                       "frequency": float(self._p.get(FREQUENCY, axis)), "target_range": self._p.get(TARGET_RANGE, axis) / SCALE[kind],
                       "capacitance": None}
            self._stops[i], self._locks[i], self._counts[i] = threading.Event(), threading.Lock(), 0
            channels.append(channel)
        self.state["channels"] = channels
        for i in range(len(channels)):
            self._read(i)
            channels[i]["target_position"] = channels[i]["actual_position"]
            self.log.info("Channel %d: axis %d, %s", i, channels[i]["axis"], channels[i]["status"])

    # --- reading ---------------------------------------------------------------------------------
    def _channel(self, channel: int) -> dict:
        if not isinstance(channel, int) or isinstance(channel, bool) or not 0 <= channel < len(self.state["channels"]):
            raise ValueError(f"There is no channel {channel!r} (0 to {len(self.state['channels']) - 1})")
        return self.state["channels"][channel]

    def _read(self, channel: int) -> tuple[int, int]:
        """Reads position and status of a channel into the state; returns (status bits, position in counts)."""
        state = self.state["channels"][channel]
        axis = state["axis"]
        before = state["status"]
        if not self._p.get(CONNECTED, axis):
            state["status"], state["actual_position"], state["is_moving"] = "no positioner connected", None, False
            return 0, 0
        bits, counts = self._p.get(STATUS, axis), self._p.get(POSITION, axis)
        state["is_moving"] = bool(bits & RUNNING)
        state["is_referenced"] = bool(bits & REFERENCE_VALID)
        if bits & (SENSOR_ERROR | SENSOR_DISCONNECTED):
            state["status"] = "error: sensor disconnected" if bits & SENSOR_DISCONNECTED else "error: sensor error"
            if state["mode"] == "closed_loop":
                state["actual_position"] = None
        else:
            state["status"] = "ok"
            if state["mode"] == "closed_loop":
                state["actual_position"] = round(counts / SCALE[state["type"]], 6)
        if state["status"] != before and state["status"] != "ok":
            self.log.warning("Channel %d: %s", channel, state["status"])
        return bits, counts

    def _output_on(self, channel: int, state: dict) -> None:
        if not state["is_output_on"]:
            self._p.set(OUTPUT, state["axis"], 1)
            state["is_output_on"] = bool(self._p.get(OUTPUT, state["axis"]))
            if not state["is_output_on"]:
                raise ValueError(f"The ANC350 did not switch on the output of channel {channel} (is a positioner connected?)")

    # --- moves -----------------------------------------------------------------------------------
    @action
    def set_position(self, channel: int, position: float):
        """Closed loop: moves to a position (um or degrees) and returns when it is within the target range. Step mode: to a step count."""
        state = self._channel(channel)
        if state["mode"] == "step":
            if position != int(position):
                raise ValueError(f"A step count is a whole number, not {position}")
            return self._steps(channel, state, int(position) - self._counts[channel])
        self._approach(channel, state, position)

    @action
    def move_by(self, channel: int, distance: float):
        """Moves by a distance from the target (closed loop) or takes this many steps (step mode; negative: backwards)."""
        state = self._channel(channel)
        if state["mode"] == "step":
            if distance != int(distance):
                raise ValueError(f"A number of steps is a whole number, not {distance}")
            return self._steps(channel, state, int(distance))
        base = state["target_position"] if state["target_position"] is not None else state["actual_position"]
        if base is None:
            raise ValueError(f"The position of channel {channel} is not known ({state['status']})")
        self._approach(channel, state, base + distance)

    def _approach(self, channel: int, state: dict, position: float):
        scale, axis = SCALE[state["type"]], state["axis"]
        counts = round(position * scale)
        if not -2**31 <= counts < 2**31:
            raise ValueError(f"{position:g} {state['unit']} is beyond what the ANC350 can count")
        with self._locks[channel]:
            stop = self._stops[channel]
            stop.clear()
            self._output_on(channel, state)
            self._p.set(TARGET, axis, counts)
            self._p.set(RUN_TARGET, axis, 1)
            state["target_position"] = position
            state["is_moving"] = True
            arrived, end, near = False, time.monotonic() + self.move_timeout_s, 0
            try:
                while True:
                    if stop.wait(0.02) or not self.running:
                        raise InterruptedError(f"The move of channel {channel} was stopped")
                    bits, now = self._read(channel)
                    state["is_moving"] = True  # until this call returns
                    if state["status"] != "ok":
                        raise RuntimeError(f"Channel {channel}: {state['status']}")
                    # reached: the controller says so and the position agrees, twice in a row (right after a new target the flag may be old)
                    near = near + 1 if self._p.get(TARGET_REACHED, axis) and abs(now - counts) <= self._p.get(TARGET_RANGE, axis) else 0
                    if near >= 2:
                        arrived = True
                        return
                    if bits & LIMIT and not bits & RUNNING:
                        raise ValueError(f"Channel {channel} reached the end of its travel at {now / scale:g} {state['unit']}, before {position:g} {state['unit']}")
                    if time.monotonic() > end:
                        raise TimeoutError(f"Channel {channel} did not reach {position:g} {state['unit']} within {self.move_timeout_s:g} s; stopped")
            except (InterruptedError, ConnectionLost, ValueError):
                raise
            except Exception as e:
                state["status"] = f"error: {e}"
                raise
            finally:
                if self._link.is_open:
                    self._p.set(RUN_TARGET, axis, 0)  # the approach ends here; the axis does not keep correcting
                    self._read(channel)
                state["is_moving"] = False
                if not arrived and state["actual_position"] is not None:  # stopped on the way: the next move_by counts from where it is
                    state["target_position"] = state["actual_position"]

    def _steps(self, channel: int, state: dict, steps: int):
        with self._locks[channel]:
            stop = self._stops[channel]
            stop.clear()
            if steps == 0:
                return
            self._output_on(channel, state)
            address = STEP_UP if steps > 0 else STEP_DOWN
            interval = 1.0 / max(state["frequency"], 1.0)
            state["target_position"] = float(self._counts[channel] + steps)
            state["is_moving"] = True
            start, done = time.monotonic(), 0
            try:
                for k in range(abs(steps)):  # one telegram per step, at the step frequency
                    wait = start + k * interval - time.monotonic()
                    if (wait > 0 and stop.wait(wait)) or stop.is_set() or not self.running:
                        raise InterruptedError(f"The move of channel {channel} was stopped after {done} of {abs(steps)} steps")
                    self._p.set(address, state["axis"], 1)
                    done += 1
                    if done % 100 == 0:
                        state["actual_position"] = float(self._counts[channel] + (done if steps > 0 else -done))
            finally:
                self._counts[channel] += done if steps > 0 else -done
                state["actual_position"] = float(self._counts[channel])
                if done != abs(steps):
                    state["target_position"] = state["actual_position"]
                state["is_moving"] = False

    @action
    def stop(self, channel: int | None = None):
        """Stops the approach, continuous moves and single steps of a channel (or of all) and returns when the move has ended; the
        interrupted move fails with InterruptedError, and the channel's target is where it stopped."""
        channels = list(range(len(self.state["channels"]))) if channel is None else [channel]
        for i in channels:
            self._channel(i)
        for i in channels:
            self._stops[i].set()
            axis = self.state["channels"][i]["axis"]
            for address in (RUN_TARGET, CONTINUOUS_UP, CONTINUOUS_DOWN):  # pylablib stops with CONTINUOUS_UP = 0; the approach is ended too
                self._p.set(address, axis, 0)
        for i in channels:
            if self._locks[i].acquire(timeout=10):
                self._locks[i].release()

    # --- settings --------------------------------------------------------------------------------
    @action
    def set_mode(self, channel: int, mode: str):
        """"closed_loop" (positions from the sensor) or "step" (single steps, counted from 0 from now on)."""
        state = self._channel(channel)
        if mode not in state["modes"]:
            raise ValueError(f"Channel {channel} has the modes {state['modes']}, not {mode!r}")
        with self._locks[channel]:
            state["mode"] = mode
            if mode == "step":
                self._counts[channel] = 0
                state["unit"], state["target_position"], state["actual_position"] = "steps", 0.0, 0.0
                state["velocity"] = state["frequency"]
            else:
                state["unit"] = UNIT[state["type"]]
                state.pop("velocity", None)
                self._read(channel)
                state["target_position"] = state["actual_position"]

    @action
    def set_velocity(self, channel: int, velocity: float):
        """Step mode: steps per second (the step frequency, 1 to 5000). In closed loop use set_frequency: the speed in um/s is not known."""
        state = self._channel(channel)
        if state["mode"] != "step":
            raise ValueError(f"Channel {channel} is in closed loop: its speed follows set_frequency and set_amplitude")
        self.set_frequency(channel, velocity)

    @action
    def set_frequency(self, channel: int, frequency: float):
        """The step frequency in Hz, a whole number from 1 to 5000 (above 2000 Hz on one axis at a time only, says the manual); also the
        speed of the approach in closed loop."""
        state = self._channel(channel)
        if frequency != int(frequency) or not 1 <= frequency <= FREQUENCY_MAX:
            raise ValueError(f"The step frequency is a whole number from 1 to {FREQUENCY_MAX} Hz, not {frequency:g}")
        self._p.set(FREQUENCY, state["axis"], int(frequency))
        state["frequency"] = float(self._check(FREQUENCY, state, int(frequency), f"{frequency:g} Hz"))
        if state["mode"] == "step":
            state["velocity"] = state["frequency"]

    @action
    def set_amplitude(self, channel: int, voltage: float):
        """The step amplitude, 0 to 70 V: the size of a step (the positioner's manual gives its own limit, often lower when warm)."""
        state = self._channel(channel)
        if not 0 <= voltage <= AMPLITUDE_MAX:
            raise ValueError(f"The amplitude is 0 to {AMPLITUDE_MAX:g} V, not {voltage:g}")
        self._p.set(AMPLITUDE, state["axis"], round(voltage * 1000))
        state["amplitude"] = self._check(AMPLITUDE, state, round(voltage * 1000), f"{voltage:g} V") / 1000

    @action
    def set_target_range(self, channel: int, target_range: float):
        """How close to its target (um or degrees) an approach counts as arrived."""
        state = self._channel(channel)
        counts = round(target_range * SCALE[state["type"]])
        if counts < 1:
            raise ValueError(f"The target range is more than 0, not {target_range:g} {UNIT[state['type']]}")
        self._p.set(TARGET_RANGE, state["axis"], counts)
        state["target_range"] = self._check(TARGET_RANGE, state, counts, f"{target_range:g} {UNIT[state['type']]}") / SCALE[state["type"]]

    def _check(self, address: int, state: dict, wanted: int, text: str) -> int:
        """Sets are not acknowledged: read the value back; a value the controller kept as it was is a refusal."""
        value = self._p.get(address, state["axis"])
        if value != wanted:
            raise ValueError(f"The ANC350 did not take {text} for axis {state['axis']} (it has {value})")
        return value

    @action
    def set_output(self, channel: int, is_on: bool):
        """Switches the axis' output on or off (off: the piezo is grounded and cannot move). A move switches it on by itself."""
        state = self._channel(channel)
        with self._locks[channel]:
            self._p.set(OUTPUT, state["axis"], 1 if is_on else 0)
            state["is_output_on"] = bool(self._p.get(OUTPUT, state["axis"]))

    @action
    def measure_capacitance(self, channel: int) -> float:
        """Measures the piezo's capacitance in nF (a check of the cabling and the positioner; about a second)."""
        state = self._channel(channel)
        with self._locks[channel]:
            self._p.set(CAPACITANCE_START, state["axis"], 1)
            if self.sleep(1.0):
                raise InterruptedError("The device is stopping")
            state["capacitance"] = self._p.get(CAPACITANCE, state["axis"]) / 1000  # pF -> nF
        return state["capacitance"]

    # --- background ------------------------------------------------------------------------------
    def _poll(self):
        for i in range(len(self.state["channels"])):
            if self._locks[i].acquire(blocking=False):  # a move reads its own channel
                try:
                    self._read(i)
                finally:
                    self._locks[i].release()

    def run(self):
        while self.running:
            if self.sleep(self.poll_seconds):
                break
            self._poll()  # a lost USB connection raises here: the device goes offline and comes back by itself

    def close(self):
        link = getattr(self, "_link", None)
        if link:
            link.close()
