# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
# title: SmarAct SCU positioner controller
# maker: SmarAct
# category: motion
"""SCU3D (three channels) and SCU1D; needs SmarAct's SCU3DControl library (Windows).

SmarAct positioners on an SCU controller (SCU3D with three channels, SCU1D with one), through SmarAct's library SCU3DControl.

Every channel can be driven in steps and by the piezo's voltage; one whose positioner has a sensor also in closed loop (the Positioner
profile's modes, per channel in `modes`):

* **step** (every channel): single stick-slip steps, unit "steps", counted by this driver from where the mode was set (there is no sensor
  in this mode). The steps' amplitude (`step_amplitude`, 15 to 100 V) and frequency (`step_frequency`, 1 to 18500 Hz, which is also the
  channel's `velocity` in steps per second) are sent with every move. If a step move is stopped, the count is estimated from the time it ran.
* **voltage** (every channel): the piezo's voltage, 0 to 100 V, for fine positioning within one step.
* **closed_loop** (a positioner with a sensor): micrometres, or degrees for a rotary sensor, read from the sensor. `home` finds the
  reference mark (`is_referenced`), `calibrate` is the one-time sensor calibration, `set_zero` makes the current position 0, and
  `set_max_frequency` limits the step frequency (50 to 18500 Hz) used to reach a target.

Whether a sensor is rotary is taken from its type (the header's sensor types: goniometers, rotary and tip-tilt sensors count as
"rotation"); set `type` in a `channels` entry when that is wrong (a reading then fails with "wrong sensor type").

`set_position` and `move_by` work in every mode, in its unit, and return when the channel stands; `stop` ends a move from any other
thread, and the interrupted call fails with InterruptedError. Channels move at the same time.

**Connection:** USB. The library `SCU3DControl.dll` (Windows; `libscu3dcontrol.so` where SmarAct ships a Linux build) comes with the
SCU's software and FTDI's D2XX USB driver; it is found on the system's search path, or set `library` to its path. `device_id` picks one
SCU when several are connected (0: the first). A lost USB link (the library's transmit, read, timeout and "not found" errors) makes the
device offline, and it connects again by itself. The library serves one program at a time: SmarAct's own software must be closed.

`simulate = True` replaces the library with a stand-in that has the same functions and answers like it (channel 0 linear with a sensor,
channel 1 without a sensor, channel 2 rotary with a sensor), so the driver's own calls and conversions run.

Function names, argument types, error codes, status codes and sensor types are those of SmarAct's header SCU3DControl.h as pylablib's
SmarAct.scu3d (Alexey Shkarin) describes them (ideas from it; no code taken). The units of positions (1/10 um, 1/10 millidegree) and
the ranges of amplitude and frequency are from scu-ioc (Graeme Winter), which was tried on an SCU3D; nothing of its code is in this
file either. Untested on hardware."""

import ctypes
import ctypes.util
import os
import sys
import threading
import time

from laborchestra import Device, action
from laborchestra.profiles import Positioner
from laborchestra.transport import ConnectionLost

# SCU3DControl.h: errors, channel status, sensor types
ERRORS = {1: "initialization error", 2: "not initialized", 3: "no devices found", 4: "too many devices", 5: "invalid device index",
          6: "invalid channel index", 7: "transmit error", 8: "write error", 9: "invalid parameter", 10: "read error", 12: "internal error",
          13: "wrong mode", 14: "protocol error", 15: "timeout", 16: "notification already set", 17: "ID list too small",
          18: "device already added", 19: "device not found", 128: "invalid command", 129: "command not supported",
          130: "no sensor present", 131: "wrong sensor type", 132: "end stop reached", 133: "command overridden", 255: "other error"}
LINK = {1, 2, 3, 7, 8, 10, 14, 15, 19}  # the USB link failed or the controller is gone: offline, connect again
REFUSED = {9, 129, 130, 131}  # the call does not suit the channel: a ValueError for the caller
STOPPED, SETTING_AMPLITUDE, MOVING, TARGETING, HOLDING, CALIBRATING, REFERENCING = range(7)
BUSY = {SETTING_AMPLITUDE, MOVING, TARGETING, CALIBRATING, REFERENCING}  # holding counts as arrived
SENSORS = {1: "M", 2: "GA", 3: "GB", 4: "GC", 5: "GD", 6: "GE", 7: "RA", 8: "GF", 9: "RB", 10: "SR36M", 11: "SR36ME", 12: "SR50M",
           13: "SR50ME", 14: "MM50", 15: "G935M", 16: "MD", 17: "TT254"}
LINEAR_SENSORS = {1, 14, 16}  # M, MM50, MD; the others are goniometers, rotary or tip-tilt sensors
SYNCHRONOUS = 0  # SA_SYNCHRONOUS_COMMUNICATION
PER_UM, PER_DEG, PER_TURN = 10, 10_000, 3_600_000  # positions in 1/10 um, angles in 1/10 millidegree (and whole revolutions)
AMPLITUDE_V, FREQUENCY_HZ, MAX_FREQUENCY_HZ = (15.0, 100.0), (1, 18500), (50, 18500)
MOST_STEPS = 29999  # per call: the controller takes up to +-30000 steps, and 30000 means "go on until stopped"

U, I = ctypes.c_uint, ctypes.c_int
SIGNATURES = {
    "SA_GetDLLVersion": [ctypes.POINTER(U)], "SA_ClearInitDevicesList": [], "SA_AddDeviceToInitDevicesList": [U], "SA_InitDevices": [U],
    "SA_ReleaseDevices": [], "SA_GetNumberOfDevices": [ctypes.POINTER(U)], "SA_GetDeviceID": [U, ctypes.POINTER(U)],
    "SA_GetDeviceFirmwareVersion": [U, ctypes.POINTER(U)], "SA_GetSensorPresent_S": [U, U, ctypes.POINTER(U)],
    "SA_GetSensorType_S": [U, U, ctypes.POINTER(U)], "SA_GetStatus_S": [U, U, ctypes.POINTER(U)], "SA_GetPosition_S": [U, U, ctypes.POINTER(I)],
    "SA_GetAngle_S": [U, U, ctypes.POINTER(I), ctypes.POINTER(I)], "SA_GetPhysicalPositionKnown_S": [U, U, ctypes.POINTER(U)],
    "SA_GetAmplitude_S": [U, U, ctypes.POINTER(U)], "SA_SetAmplitude_S": [U, U, U], "SA_MoveStep_S": [U, U, I, U, U],
    "SA_MovePositionAbsolute_S": [U, U, I, U], "SA_MoveAngleAbsolute_S": [U, U, I, I, U], "SA_MoveToReference_S": [U, U, U, U],
    "SA_CalibrateSensor_S": [U, U], "SA_SetZero_S": [U, U], "SA_Stop_S": [U, U],
    "SA_GetClosedLoopMaxFrequency_S": [U, U, ctypes.POINTER(U)], "SA_SetClosedLoopMaxFrequency_S": [U, U, U],
}


def load_library(path: str = ""):
    """SCU3DControl with the argument types of its header (cdecl: the header declares no calling convention)."""
    path = path or ctypes.util.find_library("SCU3DControl") or ctypes.util.find_library("scu3dcontrol")
    if not path:
        raise RuntimeError("SmarAct's library SCU3DControl was not found: install the SCU software (with its USB driver), or set the option "
                           "'library' to the path of " + ("SCU3DControl.dll" if sys.platform == "win32" else "libscu3dcontrol.so"))
    if sys.platform == "win32" and os.path.isdir(os.path.dirname(path)):  # a folder that is not there: CDLL says what is wrong
        os.add_dll_directory(os.path.dirname(path))  # FTDI's library beside it
    try:
        lib = ctypes.CDLL(path)
    except OSError as e:
        raise RuntimeError(f"SmarAct's library {path} could not be loaded ({e}): check the option 'library' and that FTDI's D2XX driver is installed") from e
    for name, args in SIGNATURES.items():
        function = getattr(lib, name)
        function.argtypes, function.restype = args, U
    return lib


class ScuError(RuntimeError):
    def __init__(self, function: str, code: int):
        self.code = code
        super().__init__(f"{function}: {ERRORS.get(code, 'unknown error')} ({code})")


class _Scu:
    """The library's calls: one at a time (whether the library is thread-safe is not documented), the result code checked. Outputs are
    passed as ctypes pointers, so a stand-in written in Python can fill them in."""

    def __init__(self, lib):
        self.lib, self._mutex = lib, threading.Lock()

    def call(self, name, *args):
        with self._mutex:
            code = getattr(self.lib, name)(*args)
        if code:
            error = ScuError(name, code)
            if code in LINK:
                raise ConnectionLost(str(error)) from error
            if code in REFUSED:
                raise ValueError(str(error)) from error
            raise error

    def get(self, name, *args, ctype=U):
        value = ctype()
        self.call(name, *args, ctypes.pointer(value))
        return value.value

    def angle(self, device, channel):
        angle, revolution = I(), I()
        self.call("SA_GetAngle_S", device, channel, ctypes.pointer(angle), ctypes.pointer(revolution))
        return angle.value, revolution.value


class _FakeScu:
    """SCU3DControl that is not there, for `simulate`: an SCU3D with a linear positioner with a sensor (channel 0), one without a sensor
    (1) and a rotary one with a sensor (2). Functions, arguments and result codes as the header has them; positions in 1/10 um or 1/10
    millidegree. A step at 100 V goes 1 um; closed loop moves 0.5 um (0.1 degree) per step at the maximum frequency. `unplugged` makes every call fail
    with a transmit error, as a pulled cable does."""

    def __init__(self, sensors=(1, 0, 10), device_id=1234):
        self.sensors, self.device_id = list(sensors), device_id
        n = len(self.sensors)
        self.position = [0.0] * n  # physical, in the sensor's units
        self.zero = [0.0] * n
        self.amplitude = [0] * n  # 1/10 V
        self.max_frequency = [18500] * n
        self.known = [False] * n
        self._move = [(0.0, 0.0, 0.0, 1.0, STOPPED)] * n  # (start, from, to, units per second, status while under way)
        self.initialized, self.unplugged, self.calls = False, False, []

    def _ok(self, name, channel=None, sensor=None):
        """0, or the code the library would give: link gone, not initialized, no such channel, no sensor, wrong sensor."""
        self.calls.append(name)
        if self.unplugged:
            return 7
        if not self.initialized and name.endswith("_S"):
            return 2
        if channel is not None and not 0 <= channel < len(self.sensors):
            return 6
        if sensor and not self.sensors[channel]:
            return 130
        if sensor in ("linear", "rotation") and (self.sensors[channel] in LINEAR_SENSORS) != (sensor == "linear"):
            return 131
        return 0

    def _where(self, i):
        t0, a, b, rate, _ = self._move[i]
        travelled = (time.monotonic() - t0) * rate
        here = b if travelled >= abs(b - a) else a + travelled * (1 if b > a else -1)
        if here == b and self._move[i][4] == REFERENCING:
            self.known[i] = True
        return here

    def _status(self, i):
        status = self._move[i][4]
        return status if self._where(i) != self._move[i][2] else STOPPED

    def _go(self, i, to, rate, status):
        self._move[i] = (time.monotonic(), self._where(i), float(to), max(float(rate), 1e-9), status)

    # library functions
    def SA_GetDLLVersion(self, version):
        version.contents.value = (1 << 24) | (4 << 16) | 6
        return self._ok("SA_GetDLLVersion")

    def SA_ClearInitDevicesList(self):
        return self._ok("SA_ClearInitDevicesList")

    def SA_AddDeviceToInitDevicesList(self, device_id):
        return self._ok("SA_AddDeviceToInitDevicesList") or (19 if device_id != self.device_id else 0)

    def SA_InitDevices(self, configuration):
        code = self._ok("SA_InitDevices")
        if code:
            return 3  # nothing on USB
        self.initialized = True
        return 0

    def SA_ReleaseDevices(self):
        self.initialized = False
        return self._ok("SA_ReleaseDevices")

    def SA_GetNumberOfDevices(self, number):
        number.contents.value = 1
        return self._ok("SA_GetNumberOfDevices")

    def SA_GetDeviceID(self, device, out):
        out.contents.value = self.device_id
        return self._ok("SA_GetDeviceID") or (5 if device else 0)

    def SA_GetDeviceFirmwareVersion(self, device, out):
        out.contents.value = (2 << 24) | (0 << 16) | 3
        return self._ok("SA_GetDeviceFirmwareVersion")

    def SA_GetSensorPresent_S(self, device, channel, out):
        code = self._ok("SA_GetSensorPresent_S", channel)
        if not code:
            out.contents.value = 1 if self.sensors[channel] else 0
        return code

    def SA_GetSensorType_S(self, device, channel, out):
        code = self._ok("SA_GetSensorType_S", channel)
        if not code:
            out.contents.value = self.sensors[channel]
        return code

    def SA_GetStatus_S(self, device, channel, out):
        code = self._ok("SA_GetStatus_S", channel)
        if not code:
            out.contents.value = self._status(channel)
        return code

    def SA_GetPosition_S(self, device, channel, out):
        code = self._ok("SA_GetPosition_S", channel, "linear")
        if not code:
            out.contents.value = round(self._where(channel) - self.zero[channel])
        return code

    def SA_GetAngle_S(self, device, channel, angle, revolution):
        code = self._ok("SA_GetAngle_S", channel, "rotation")
        if not code:
            revolution.contents.value, angle.contents.value = divmod(round(self._where(channel) - self.zero[channel]), PER_TURN)
        return code

    def SA_GetPhysicalPositionKnown_S(self, device, channel, out):
        code = self._ok("SA_GetPhysicalPositionKnown_S", channel, True)
        if not code:
            self._where(channel)
            out.contents.value = int(self.known[channel])
        return code

    def SA_GetAmplitude_S(self, device, channel, out):
        code = self._ok("SA_GetAmplitude_S", channel)
        if not code:
            out.contents.value = self.amplitude[channel]
        return code

    def SA_SetAmplitude_S(self, device, channel, amplitude):
        code = self._ok("SA_SetAmplitude_S", channel)
        if not code and not 0 <= amplitude <= 1000:
            return 9
        if not code:
            self.amplitude[channel] = amplitude
        return code

    def SA_MoveStep_S(self, device, channel, steps, amplitude, frequency):
        code = self._ok("SA_MoveStep_S", channel)
        if not code and not (abs(steps) <= 30000 and 0 <= amplitude <= 1000 and 1 <= frequency <= 18500):
            return 9
        if not code:
            size = amplitude / 1000 * PER_UM  # 1 um per step at 100 V
            self._go(channel, self._where(channel) + steps * size, frequency * size, MOVING)
        return code

    def _rate(self, channel):
        """Closed-loop speed at the maximum frequency: 0.5 um or 0.1 degree per step."""
        return self.max_frequency[channel] * (PER_UM / 2 if self.sensors[channel] in LINEAR_SENSORS else PER_DEG / 10)

    def _closed_loop(self, name, channel, target, kind):
        code = self._ok(name, channel, kind)
        if not code:
            self._go(channel, target + self.zero[channel], self._rate(channel), TARGETING)
        return code

    def SA_MovePositionAbsolute_S(self, device, channel, position, hold):
        return self._closed_loop("SA_MovePositionAbsolute_S", channel, position, "linear")

    def SA_MoveAngleAbsolute_S(self, device, channel, angle, revolution, hold):
        if not 0 <= angle < PER_TURN:
            return 9
        return self._closed_loop("SA_MoveAngleAbsolute_S", channel, revolution * PER_TURN + angle, "rotation")

    def SA_MoveToReference_S(self, device, channel, hold, auto_zero):
        code = self._ok("SA_MoveToReference_S", channel, True)
        if not code:  # the reference mark is at the physical 0, which becomes the position 0 (auto zero)
            if auto_zero:
                self.zero[channel] = 0.0
            self._go(channel, 0.0, self._rate(channel), REFERENCING)
        return code

    def SA_CalibrateSensor_S(self, device, channel):
        code = self._ok("SA_CalibrateSensor_S", channel, True)
        if not code:
            here = self._where(channel)
            self._move[channel] = (time.monotonic(), here + 1, here, 10.0, CALIBRATING)  # 0.1 s
        return code

    def SA_SetZero_S(self, device, channel):
        code = self._ok("SA_SetZero_S", channel, True)
        if not code:
            self.zero[channel] = self._where(channel)
        return code

    def SA_Stop_S(self, device, channel):
        code = self._ok("SA_Stop_S", channel)
        if not code:
            here = self._where(channel)
            self._move[channel] = (time.monotonic(), here, here, 1.0, STOPPED)
        return code

    def SA_GetClosedLoopMaxFrequency_S(self, device, channel, out):
        code = self._ok("SA_GetClosedLoopMaxFrequency_S", channel)
        if not code:
            out.contents.value = self.max_frequency[channel]
        return code

    def SA_SetClosedLoopMaxFrequency_S(self, device, channel, frequency):
        code = self._ok("SA_SetClosedLoopMaxFrequency_S", channel)
        if not code and not 50 <= frequency <= 18500:
            return 9
        if not code:
            self.max_frequency[channel] = frequency
        return code


def version(v: int) -> str:
    return f"{v >> 24}.{(v >> 16) & 0xFF}.{v & 0xFFFF}"


class SmaractScu3d(Device):
    """Positioners on a SmarAct SCU. Positions are in the unit of the channel's mode: steps, volts, or micrometres/degrees with a sensor."""

    profiles = [Positioner]
    units = {"channels.*.step_amplitude": "V", "channels.*.step_frequency": "Hz", "channels.*.max_frequency": "Hz"}

    device_id: int = 0  # the SCU's ID when several are connected (SmarAct's software shows it); 0: the first one found
    library: str = ""  # path of SCU3DControl.dll (libscu3dcontrol.so); empty: found on the system's search path
    channels: list = []  # optional, one entry per channel from 0: {"type": "linear"} or {"type": "rotation"} where the sensor's kind is guessed wrong
    step_amplitude = 100.0  # V (15 to 100): the amplitude of steps until set_step_amplitude changes it
    step_frequency = 1000  # Hz (1 to 18500): steps per second until set_velocity changes it
    simulate = False  # no hardware: a stand-in for the library with three positioners
    poll_s = 0.2  # how often positions and status are read
    move_timeout_s = 120.0  # a move that lasts longer is stopped and fails

    state = {"simulated": False, "device_id": None, "firmware": None, "library_version": None, "channels": []}

    def connect(self):
        if not AMPLITUDE_V[0] <= self.step_amplitude <= AMPLITUDE_V[1] or not FREQUENCY_HZ[0] <= self.step_frequency <= FREQUENCY_HZ[1]:
            raise ValueError(f"'step_amplitude' is {AMPLITUDE_V[0]:g} to {AMPLITUDE_V[1]:g} V and 'step_frequency' {FREQUENCY_HZ[0]} to {FREQUENCY_HZ[1]} Hz")
        if self.simulate:
            if getattr(self, "_fake", None) is None:
                self._fake = _FakeScu()
            lib = self._fake
        else:
            lib = load_library(self.library)
        self._scu = scu = _Scu(lib)
        scu.call("SA_ClearInitDevicesList")
        if self.device_id:
            scu.call("SA_AddDeviceToInitDevicesList", self.device_id)
        scu.call("SA_InitDevices", SYNCHRONOUS)
        if scu.get("SA_GetNumberOfDevices") < 1:
            raise ConnectionLost("No SmarAct SCU found on USB: is it connected and switched on, and SmarAct's own software closed?")
        self._dev = 0
        self.state["simulated"] = self.simulate
        self.state["device_id"] = scu.get("SA_GetDeviceID", 0)
        self.state["firmware"] = version(scu.get("SA_GetDeviceFirmwareVersion", 0))
        self.state["library_version"] = version(scu.get("SA_GetDLLVersion"))
        count = self._count()
        overrides = list(self.channels)
        if len(overrides) > count:
            raise ValueError(f"The SCU has {count} channel(s), but 'channels' lists {len(overrides)}")
        channels, self._steps_from = [], []
        for i in range(count):
            override = overrides[i] if i < len(overrides) else {}
            kind = override.get("type") if isinstance(override, dict) else None
            if kind not in (None, "linear", "rotation"):
                raise ValueError(f"Channel {i}: 'type' is \"linear\" or \"rotation\", not {kind!r}")
            sensor = scu.get("SA_GetSensorType_S", self._dev, i) if scu.get("SA_GetSensorPresent_S", self._dev, i) else 0
            if not kind:
                kind = "linear" if not sensor or sensor in LINEAR_SENSORS else "rotation"
            modes = (["closed_loop"] if sensor else []) + ["step", "voltage"]
            channel = {"type": kind, "sensor": SENSORS.get(sensor, f"type {sensor}") if sensor else None, "modes": modes, "mode": modes[0],
                       "is_moving": False, "status": "ok", "step_amplitude": float(self.step_amplitude), "step_frequency": int(self.step_frequency)}
            if sensor:
                channel["max_frequency"] = scu.get("SA_GetClosedLoopMaxFrequency_S", self._dev, i)
            channels.append(channel)
        self.state["channels"] = channels
        self._locks = [threading.Lock() for _ in channels]
        self._stops = [threading.Event() for _ in channels]
        self._failing = [False] * len(channels)
        for i, channel in enumerate(self.state["channels"]):
            try:
                self._enter_mode(i, channel)
            except (ScuError, ValueError) as e:  # e.g. a sensor read as the wrong kind: this channel says so, the others work
                self.log.warning("Channel %d: could not read it: %s", i, e)
                self._failing[i] = True
                channel["status"] = f"error: {e}"
                channel.setdefault("unit", "deg" if channel["type"] == "rotation" else "um")
                channel.setdefault("actual_position", None)
                channel.setdefault("target_position", None)

    def _count(self):
        """The SCU3D has three channels, the SCU1D one: the first channel the library calls invalid is the end."""
        for i in range(3):
            try:
                self._scu.get("SA_GetStatus_S", self._dev, i)
            except ScuError as e:
                if e.code == 6:
                    return i
                raise
            except ValueError:
                return i
        return 3

    def close(self):
        scu = getattr(self, "_scu", None)
        if scu is None:
            return
        for i in range(len(self.state["channels"])):
            try:
                scu.call("SA_Stop_S", self._dev, i)
            except Exception:
                pass  # closing anyway: a gone link has nothing to stop
        try:
            scu.call("SA_ReleaseDevices")
        except Exception:
            pass
        self._scu = None

    # --- reading -----------------------------------------------------------------------------------------------------------
    def _position(self, i, channel):
        """The channel's position in the unit of its mode (None in step mode: the count is the driver's)."""
        mode = channel["mode"]
        if mode == "voltage":
            return self._scu.get("SA_GetAmplitude_S", self._dev, i) / 10
        if mode == "closed_loop":
            if channel["type"] == "rotation":
                angle, revolution = self._scu.angle(self._dev, i)
                return round((revolution * PER_TURN + angle) / PER_DEG, 4)
            return round(self._scu.get("SA_GetPosition_S", self._dev, i, ctype=I) / PER_UM, 2)
        return None

    def _read(self, i, channel):
        status = self._scu.get("SA_GetStatus_S", self._dev, i)
        channel["is_moving"] = status in BUSY
        position = self._position(i, channel)
        if position is not None:
            channel["actual_position"] = position
        if channel["sensor"]:
            channel["is_referenced"] = bool(self._scu.get("SA_GetPhysicalPositionKnown_S", self._dev, i))
        return channel["is_moving"]

    def _enter_mode(self, i, channel):
        """Unit, target, position and velocity that go with the channel's mode; a step count starts at 0."""
        mode = channel["mode"]
        channel["unit"] = {"step": "steps", "voltage": "V"}.get(mode) or ("deg" if channel["type"] == "rotation" else "um")
        if mode == "step":
            channel["velocity"] = float(channel["step_frequency"])
            channel["actual_position"] = channel["target_position"] = 0.0
        else:
            channel.pop("velocity", None)  # closed loop has a maximum step frequency, not a speed in um/s
        self._read(i, channel)
        channel["target_position"] = channel["actual_position"]

    def _channel(self, channel):
        if not isinstance(channel, int) or isinstance(channel, bool) or not 0 <= channel < len(self.state["channels"]):
            raise ValueError(f"There is no channel {channel!r} (0 to {len(self.state['channels']) - 1})")
        return self.state["channels"][channel]

    def _sensor(self, i, what):
        channel = self._channel(i)
        if not channel["sensor"]:
            raise ValueError(f"Channel {i} has no sensor, so it cannot {what}")
        return channel

    # --- moves -------------------------------------------------------------------------------------------------------------
    def _wait(self, i, what, deadline):
        """Until the channel stands; a stop is an InterruptedError, a move that takes too long is stopped and fails."""
        channel = self.state["channels"][i]
        while True:
            moving = self._read(i, channel)
            if not moving:
                if self._stops[i].is_set():
                    raise InterruptedError(f"The {what} of channel {i} was stopped")
                return
            if time.monotonic() > deadline:
                self._scu.call("SA_Stop_S", self._dev, i)
                raise TimeoutError(f"Channel {i} did not finish its {what} within {self.move_timeout_s:g} s; stopped")
            if not self.running:
                raise RuntimeError("The device is shutting down")
            time.sleep(0.02)

    def _go(self, i, target):
        channel, mode = self.state["channels"][i], self.state["channels"][i]["mode"]
        if mode == "voltage" and not 0 <= target <= 100:
            raise ValueError(f"The piezo voltage of channel {i} is 0 to 100 V, not {target:g}")
        if mode == "step" and target != int(target):
            raise ValueError(f"Channel {i} moves in whole steps in step mode, not {target:g}")
        with self._locks[i]:
            self._stops[i].clear()
            deadline = time.monotonic() + self.move_timeout_s
            if mode == "step":
                return self._step(i, channel, int(target), deadline)
            if mode == "voltage":
                self._scu.call("SA_SetAmplitude_S", self._dev, i, round(target * 10))
            elif channel["type"] == "rotation":
                revolution, angle = divmod(round(target * PER_DEG), PER_TURN)
                self._scu.call("SA_MoveAngleAbsolute_S", self._dev, i, angle, revolution, 0)
            else:
                self._scu.call("SA_MovePositionAbsolute_S", self._dev, i, round(target * PER_UM), 0)
            channel["target_position"] = target
            try:
                self._wait(i, "move", deadline)
            except InterruptedError:
                channel["target_position"] = channel["actual_position"]
                raise

    def _step(self, i, channel, target, deadline):
        """Steps in pieces the library takes; the count follows each piece, and a stopped piece is counted by the time it ran."""
        amplitude, frequency = round(channel["step_amplitude"] * 10), int(channel["step_frequency"])
        channel["target_position"] = float(target)
        try:
            while True:
                left = target - round(channel["actual_position"])
                if not left:
                    return
                if self._stops[i].is_set():
                    raise InterruptedError(f"The move of channel {i} was stopped")
                piece = max(-MOST_STEPS, min(MOST_STEPS, left))
                started = time.monotonic()
                self._scu.call("SA_MoveStep_S", self._dev, i, piece, amplitude, frequency)
                try:
                    self._wait(i, "move", deadline)
                except InterruptedError:
                    done = min(abs(piece), round((time.monotonic() - started) * frequency))
                    channel["actual_position"] += done if piece > 0 else -done
                    raise
                channel["actual_position"] += piece
        except Exception:
            channel["target_position"] = channel["actual_position"]  # the next move_by counts from where it is
            raise

    @action
    def set_position(self, channel: int, position: float):
        """Moves to a position in the unit of the mode (step mode: a step count since the mode was set) and returns when the channel stands."""
        self._channel(channel)
        self._go(channel, position)

    @action
    def move_by(self, channel: int, distance: float):
        """Moves by a distance from the target (negative: backwards) and returns when the channel stands; step mode: a number of steps."""
        state = self._channel(channel)
        self._go(channel, state["target_position"] + distance)

    @action
    def stop(self, channel: int | None = None):
        """Stops one channel or all at once and returns when they stand; a move in progress there fails with InterruptedError."""
        channels = list(range(len(self.state["channels"]))) if channel is None else [channel]
        for i in channels:
            self._channel(i)
        for i in channels:
            self._stops[i].set()
            self._scu.call("SA_Stop_S", self._dev, i)
        for i in channels:
            if self._locks[i].acquire(timeout=self.move_timeout_s):
                self._locks[i].release()

    @action
    def set_mode(self, channel: int, mode: str):
        """closed_loop (micrometres or degrees, needs a sensor), voltage (the piezo, volts) or step (single steps): one of the channel's modes."""
        state = self._channel(channel)
        if mode not in state["modes"]:
            raise ValueError(f"Channel {channel} has the modes {', '.join(state['modes'])}, not {mode!r}")
        with self._locks[channel]:
            state["mode"] = mode
            self._enter_mode(channel, state)

    @action
    def set_velocity(self, channel: int, velocity: float):
        """Step mode: steps per second (the step frequency, 1 to 18500). In closed loop use set_max_frequency."""
        state = self._channel(channel)
        if state["mode"] != "step":
            raise ValueError(f"Channel {channel} is in {state['mode']} mode, which has no velocity: set_max_frequency limits closed-loop moves")
        if velocity != int(velocity) or not FREQUENCY_HZ[0] <= velocity <= FREQUENCY_HZ[1]:
            raise ValueError(f"The step frequency is a whole number from {FREQUENCY_HZ[0]} to {FREQUENCY_HZ[1]} steps per second, not {velocity:g}")
        state["step_frequency"] = int(velocity)
        state["velocity"] = float(velocity)

    @action
    def set_step_amplitude(self, channel: int, amplitude: float):
        """The voltage of the steps of step-mode moves, 15 to 100 V (smaller steps at lower voltage)."""
        state = self._channel(channel)
        if not AMPLITUDE_V[0] <= amplitude <= AMPLITUDE_V[1]:
            raise ValueError(f"The step amplitude is {AMPLITUDE_V[0]:g} to {AMPLITUDE_V[1]:g} V, not {amplitude:g}")
        state["step_amplitude"] = round(float(amplitude), 1)

    @action
    def set_max_frequency(self, channel: int, frequency: int):
        """The highest step frequency of closed-loop moves (and homing), 50 to 18500 Hz: lower is slower and gentler."""
        state = self._sensor(channel, "move in closed loop")
        if not MAX_FREQUENCY_HZ[0] <= frequency <= MAX_FREQUENCY_HZ[1]:
            raise ValueError(f"The maximum frequency is {MAX_FREQUENCY_HZ[0]} to {MAX_FREQUENCY_HZ[1]} Hz, not {frequency}")
        self._scu.call("SA_SetClosedLoopMaxFrequency_S", self._dev, channel, int(frequency))
        state["max_frequency"] = self._scu.get("SA_GetClosedLoopMaxFrequency_S", self._dev, channel)

    @action
    def home(self, channel: int):
        """Moves to the sensor's reference mark, makes that position 0 and returns when it is done; then is_referenced is true."""
        state = self._sensor(channel, "find a reference mark")
        self._run(channel, "homing", "SA_MoveToReference_S", 0, 1)
        if state["mode"] == "closed_loop":
            state["target_position"] = state["actual_position"]

    @action
    def calibrate(self, channel: int):
        """The one-time calibration of a positioner's sensor (after it was connected to this channel); the stage moves a little."""
        self._sensor(channel, "be calibrated")
        self._run(channel, "calibration", "SA_CalibrateSensor_S")

    @action
    def set_zero(self, channel: int):
        """From now on the position of this channel is 0 where it is (closed loop: the sensor's zero; step mode: the count)."""
        state = self._channel(channel)
        with self._locks[channel]:
            if state["mode"] == "closed_loop":
                self._scu.call("SA_SetZero_S", self._dev, channel)
                self._read(channel, state)
            elif state["mode"] == "step":
                state["actual_position"] = 0.0
            else:
                raise ValueError(f"Channel {channel} is in voltage mode: its position is the voltage, which has no zero to set")
            state["target_position"] = state["actual_position"]

    def _run(self, i, what, function, *args):
        with self._locks[i]:
            self._stops[i].clear()
            self._scu.call(function, self._dev, i, *args)
            self._wait(i, what, time.monotonic() + self.move_timeout_s)

    @action
    def simulate_unplug(self, seconds: float = 3.0):
        """Only when simulating: every call of the stand-in fails for a while, as with a pulled cable (to see the device go offline)."""
        if not self.simulate:
            raise ValueError("Only available with simulate = True")
        fake = self._fake
        fake.unplugged = True
        threading.Timer(seconds, lambda: setattr(fake, "unplugged", False)).start()

    # --- background ------------------------------------------------------------------------------------------------------
    def run(self):
        while self.running:
            if self.sleep(self.poll_s):
                break
            self.update()

    def update(self):
        """Reads every channel that is not moving (a move reads its own). A lost link raises (offline, then connect again); another
        failure becomes the channel's status and is logged once."""
        for i, channel in enumerate(self.state["channels"]):
            if not self._locks[i].acquire(blocking=False):
                continue
            try:
                self._read(i, channel)
                if channel["status"] != "ok":
                    channel["status"] = "ok"
                    self.log.info("Channel %d can be read again", i)
                self._failing[i] = False
            except ConnectionLost:
                raise
            except (ScuError, ValueError) as e:
                if not self._failing[i]:
                    self.log.warning("Channel %d: could not read it: %s", i, e)
                self._failing[i] = True
                channel["status"] = f"error: {e}"
            finally:
                self._locks[i].release()
