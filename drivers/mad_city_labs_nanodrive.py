# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
# title: Mad City Labs Nano-Drive nanopositioner
# maker: Mad City Labs
# category: motion
"""Nano-Drive piezo controllers with one to three axes (and an aux axis), over USB; needs Mad City Labs' Madlib installed.

Piezo nanopositioning stages (Nano-PDQ, Nano-LP, Nano-Z, ...) on a Mad City Labs Nano-Drive controller, through Mad City Labs' library
Madlib.

One channel per axis the controller has (X, Y, Z, aux, in that order; the axes come from the controller's product information, so a
Z-only stage has one channel). Every channel is linear, in micrometres, and in closed loop (the Nano-Drive always reads the stage's
sensor). Its range is 0 to the stage's calibration (`position_min`, `position_max`); `set_position` refuses a position outside it, it
never clamps. `move_by` moves from the target. A move is a new setpoint that the controller reaches within milliseconds, so there is no
`stop`: `set_position` writes the setpoint, waits `settle_seconds` and reads where the stage is (`actual_position`), then returns. The
setpoint is kept by the controller: after a restart of the device the target is read back where the firmware can (the "last commanded"
position), and nothing moves at the start.

`run_waveform(channel, points, interval_ms)` sends a list of positions to one axis, written one after the other by the controller every
`interval_ms` (Madlib's `MCL_LoadWaveFormN`; the stage stays at the last point). The controller decides which intervals and how many
points it takes (other programs name 1/6 to 5 ms and at most 6666 points) and refuses others.

**Connection:** USB. The library `Madlib.dll` (Windows, installed with the Nano-Drive software into `C:\\Program Files\\Mad City
Labs\\NanoDrive`; `libmadlib.so` where Mad City Labs ships one for Linux) is found there or on the system's search path, or set `library`
to its path. `serial` picks one of several Nano-Drives by its serial number (0: the first one free). A controller held by another program
(Mad City Labs' own software, another device) cannot be opened. A controller that is not there, or a lost USB link, makes the device
offline, and it connects again by itself.

`simulate = True` replaces the library with a stand-in that has the same functions and answers like it (a three-axis Nano-Drive with
100, 100 and 50 um of travel), so the driver's own calls and conversions run.

Function signatures, the product information structure and the error codes are those of Mad City Labs' header Madlib.h (BSD license,
as shipped with Micro-Manager's MCL_NanoDrive adapter). That a 20-bit controller can read slightly below 0 (so only a reading of -1 or
less is an error code), the axis bitmap (bit 0 = X) and the meaning of `MCL_GetHandleBySerial` (it searches the handles already held,
so all are grabbed first and the others released) are from Micro-Manager's adapter and the Madlib function descriptions quoted in
other open-source drivers; the waveform call from the author's earlier C# driver. Untested on hardware."""

import ctypes
import ctypes.util
import os
import sys
import threading
import time

from laborchestra import Device, action
from laborchestra.profiles import Positioner
from laborchestra.transport import ConnectionLost

# Madlib.h
ERRORS = {-1: "general error", -2: "error transferring data to the device", -3: "device not attached",
          -4: "function not supported by this device", -5: "device not ready", -6: "argument out of range", -7: "axis not supported by this device",
          -8: "handle not valid", -9: "invalid driver", -10: "sequence not valid", -11: "axis blocked by TIRF-Lock"}
LINK = {-2, -3, -5, -8}  # the USB link failed or the controller is gone: offline, connect again
REFUSED = {-4, -6, -7, -11}  # the call does not suit the controller: a ValueError for the caller
AXES = {1: "X", 2: "Y", 3: "Z", 4: "AUX"}  # Madlib's axis numbers; bit n-1 of axis_bitmap
SUPPORTS_LAST_COMMANDED = 0x0008  # PROFILE_BIT_SUPPORTS_LASTCOMMANDED of the firmware profile
WINDOWS_FOLDER = r"C:\Program Files\Mad City Labs\NanoDrive"


class ProductInformation(ctypes.Structure):
    _pack_, _layout_ = 1, "ms"  # #pragma pack(push, 1); "ms" keeps newer Pythons from warning (the same layout with packing 1)
    _fields_ = [("axis_bitmap", ctypes.c_ubyte), ("ADC_resolution", ctypes.c_short), ("DAC_resolution", ctypes.c_short),
                ("Product_id", ctypes.c_short), ("FirmwareVersion", ctypes.c_short), ("FirmwareProfile", ctypes.c_short)]


I, U, D, S = ctypes.c_int, ctypes.c_uint, ctypes.c_double, ctypes.c_short
SIGNATURES = {  # name: (argument types, result type)
    "MCL_InitHandle": ([], I), "MCL_GrabAllHandles": ([], I), "MCL_GetAllHandles": ([ctypes.POINTER(I), I], I),
    "MCL_GetHandleBySerial": ([S], I), "MCL_ReleaseHandle": ([I], None), "MCL_DLLVersion": ([ctypes.POINTER(S), ctypes.POINTER(S)], None),
    "MCL_GetSerialNumber": ([I], I), "MCL_GetProductInfo": ([ctypes.POINTER(ProductInformation), I], I),
    "MCL_GetCalibration": ([U, I], D), "MCL_SingleReadN": ([U, I], D), "MCL_SingleWriteN": ([D, U, I], I),
    "MCL_GetCommandedPosition": ([ctypes.POINTER(D), ctypes.POINTER(D), ctypes.POINTER(D), I], I),
    "MCL_LoadWaveFormN": ([U, U, D, ctypes.POINTER(D), I], I),
}


def load_library(path: str = ""):
    """Madlib with the argument types of its header (cdecl)."""
    if not path:
        installed = os.path.join(WINDOWS_FOLDER, "Madlib.dll")
        path = (installed if sys.platform == "win32" and os.path.exists(installed) else None) \
            or ctypes.util.find_library("Madlib") or ctypes.util.find_library("madlib")
    if not path:
        raise RuntimeError("Mad City Labs' library Madlib was not found: install the Nano-Drive software from Mad City Labs, or set the option "
                           "'library' to the path of " + ("Madlib.dll" if sys.platform == "win32" else "libmadlib.so"))
    try:
        lib = ctypes.CDLL(path)
    except OSError as e:
        raise RuntimeError(f"Mad City Labs' library {path} could not be loaded ({e}): check the option 'library', or install the Nano-Drive "
                           "software from Mad City Labs") from e
    for name, (args, result) in SIGNATURES.items():
        function = getattr(lib, name)
        function.argtypes, function.restype = args, result
    return lib


class MadlibError(RuntimeError):
    def __init__(self, function: str, code: int):
        self.code = code
        super().__init__(f"{function}: {ERRORS.get(code, 'unknown error')} ({code})")


class _Madlib:
    """The library's calls: one at a time (whether Madlib is thread-safe is not documented), the result checked. Functions that return a
    position return an error code in its place: a value of -1 or less (a 20-bit controller reads slightly below 0 at the bottom of its
    range, which is no error). Outputs are passed as ctypes pointers, so a stand-in written in Python can fill them in."""

    def __init__(self, lib):
        self.lib, self._mutex = lib, threading.Lock()

    def raw(self, name, *args):
        with self._mutex:
            return getattr(self.lib, name)(*args)

    @staticmethod
    def check(name, code):
        if code is not None and code <= -1:
            error = MadlibError(name, round(code))
            if error.code in LINK:
                raise ConnectionLost(str(error)) from error
            if error.code in REFUSED:
                raise ValueError(str(error)) from error
            raise error
        return code

    def call(self, name, *args):
        return self.check(name, self.raw(name, *args))

    def open(self, serial: int) -> int:
        """A handle of the Nano-Drive with this serial number (0: the first free one); ConnectionLost when there is none."""
        if not serial:
            handle = self.raw("MCL_InitHandle")
            if handle <= 0:
                raise ConnectionLost("No Mad City Labs Nano-Drive found on USB: is it connected and switched on, and not used by another program "
                                     "(Mad City Labs' own software, another device)?")
            return handle
        count = self.raw("MCL_GrabAllHandles")  # every Nano-Drive not held by another program: the number this process holds now
        handle = self.raw("MCL_GetHandleBySerial", serial)  # searches the handles held
        if count > 0:
            handles = (I * count)()
            for i in range(max(0, self.raw("MCL_GetAllHandles", handles, count))):
                if handles[i] != handle:
                    self.raw("MCL_ReleaseHandle", handles[i])  # the others stay free for other programs and devices
        if handle <= 0:
            raise ConnectionLost(f"No Mad City Labs Nano-Drive with the serial number {serial} found on USB: is it connected and switched on, "
                                 "and not used by another program (Mad City Labs' own software, another device)?")
        return handle

    def product_info(self, handle) -> ProductInformation:
        info = ProductInformation()
        self.call("MCL_GetProductInfo", ctypes.pointer(info), handle)
        return info

    def dll_version(self) -> str:
        version, revision = S(), S()
        self.raw("MCL_DLLVersion", ctypes.pointer(version), ctypes.pointer(revision))
        return f"{version.value}.{revision.value}"

    def commanded(self, handle) -> tuple[float, float, float]:
        x, y, z = D(), D(), D()
        self.call("MCL_GetCommandedPosition", ctypes.pointer(x), ctypes.pointer(y), ctypes.pointer(z), handle)
        return x.value, y.value, z.value


class _FakeMadlib:
    """Madlib that is not there, for `simulate`: one Nano-Drive (serial 2850, 20 bit, firmware that keeps the commanded position) with the
    axes of `bitmap` and their travel in `calibration` (um, per Madlib axis). The stage follows its setpoint within a few milliseconds and
    its sensor reads 0.4 nm low, so a 20-bit controller at 0 reads slightly below 0, as a real one may. Functions, arguments and result codes as the header
    has them; `unplugged` makes every call fail with "device not attached", as a pulled cable does."""

    def __init__(self, bitmap=0b0111, calibration=None, serial=2850):
        self.bitmap, self.serial = bitmap, serial
        self.calibration = calibration or {1: 100.0, 2: 100.0, 3: 50.0}
        self.setpoint = {axis: 0.0 for axis in AXES}
        self._from = {axis: (0.0, 0.0) for axis in AXES}  # (time of the last setpoint, position then)
        self.held, self.unplugged, self.calls, self.waveforms = False, False, [], []

    def _ok(self, name, handle=None, axis=None):
        self.calls.append(name)
        if self.unplugged:
            return -3
        if handle is not None and (handle != 1 or not self.held):
            return -8
        if axis is not None and not (axis in AXES and self.bitmap & (1 << (axis - 1))):
            return -7
        return 0

    def _where(self, axis):
        t0, start = self._from[axis]
        return self.setpoint[axis] + (start - self.setpoint[axis]) * pow(2.718281828, -(time.monotonic() - t0) / 0.001)  # about 10 ms to settle

    def _go(self, axis, position):
        self._from[axis] = (time.monotonic(), self._where(axis))
        self.setpoint[axis] = position

    # library functions
    def MCL_InitHandle(self):
        self.calls.append("MCL_InitHandle")
        if self.unplugged or self.held:
            return 0
        self.held = True
        return 1

    def MCL_GrabAllHandles(self):
        self.calls.append("MCL_GrabAllHandles")
        if not self.unplugged:
            self.held = True
        return int(self.held)

    def MCL_GetAllHandles(self, handles, size):
        self.calls.append("MCL_GetAllHandles")
        if self.held and size > 0:
            handles[0] = 1
        return int(self.held)

    def MCL_GetHandleBySerial(self, serial):
        self.calls.append("MCL_GetHandleBySerial")
        return 1 if self.held and serial == self.serial else 0

    def MCL_ReleaseHandle(self, handle):
        self.calls.append("MCL_ReleaseHandle")
        if handle == 1:
            self.held = False

    def MCL_DLLVersion(self, version, revision):
        version.contents.value, revision.contents.value = 2, 1

    def MCL_GetSerialNumber(self, handle):
        return self._ok("MCL_GetSerialNumber", handle) or self.serial

    def MCL_GetProductInfo(self, info, handle):
        code = self._ok("MCL_GetProductInfo", handle)
        if not code:
            p = info.contents
            p.axis_bitmap, p.ADC_resolution, p.DAC_resolution, p.Product_id, p.FirmwareVersion, p.FirmwareProfile = self.bitmap, 20, 20, 0x2503, 13, SUPPORTS_LAST_COMMANDED
        return code

    def MCL_GetCalibration(self, axis, handle):
        return self._ok("MCL_GetCalibration", handle, axis) or self.calibration[axis]

    def MCL_SingleReadN(self, axis, handle):
        return self._ok("MCL_SingleReadN", handle, axis) or round(self._where(axis) - 0.0004, 4)

    def MCL_SingleWriteN(self, position, axis, handle):
        code = self._ok("MCL_SingleWriteN", handle, axis)
        if not code and not 0 <= position <= self.calibration[axis]:
            return -6
        if not code:
            self._go(axis, position)
        return code

    def MCL_GetCommandedPosition(self, x, y, z, handle):
        code = self._ok("MCL_GetCommandedPosition", handle)
        if not code:
            x.contents.value, y.contents.value, z.contents.value = self.setpoint[1], self.setpoint[2], self.setpoint[3]
        return code

    def MCL_LoadWaveFormN(self, axis, points, milliseconds, waveform, handle):
        code = self._ok("MCL_LoadWaveFormN", handle, axis)
        values = [waveform[i] for i in range(points)]
        if not code and not (1 <= points <= 6666 and 1 / 6 <= milliseconds <= 5 and all(0 <= v <= self.calibration[axis] for v in values)):
            return -6
        if not code:
            self.waveforms.append((axis, values, milliseconds))
            time.sleep(points * milliseconds / 1000)  # the call returns when the controller has written every point
            self._go(axis, values[-1])
        return code


class MadCityLabsNanodrive(Device):
    """Axes of a Mad City Labs Nano-Drive: linear, in micrometres, closed loop, from 0 to the stage's calibrated range."""

    profiles = [Positioner]
    units = {"channels.*.position_min": "um", "channels.*.position_max": "um"}

    serial: int = 0  # the Nano-Drive's serial number when several are connected (on its label and in Mad City Labs' software); 0: the first one free
    library: str = ""  # path of Madlib.dll (libmadlib.so); empty: the Nano-Drive software's folder or the system's search path
    simulate = False  # no hardware: a stand-in for the library with a three-axis Nano-Drive
    poll_seconds = 0.5  # how often the positions are read
    settle_seconds = 0.05  # after a new setpoint, how long to wait before the position is read and the move returns

    state = {"simulated": False, "serial_number": None, "product_id": None, "firmware_version": None, "resolution_bits": None,
             "library_version": None, "channels": []}

    def connect(self):
        if not 0 <= self.serial <= 32767:
            raise ValueError(f"'serial' is the Nano-Drive's serial number (Madlib takes 1 to 32767), or 0 for the first one free, not {self.serial}")
        if self.simulate:
            if getattr(self, "_fake", None) is None:
                self._fake = _FakeMadlib()
            lib = self._fake
        else:
            lib = load_library(self.library)
        self._mcl = mcl = _Madlib(lib)
        self._handle = mcl.open(self.serial)
        info = mcl.product_info(self._handle)
        self.state["simulated"] = self.simulate
        self.state["serial_number"] = mcl.call("MCL_GetSerialNumber", self._handle)
        self.state["product_id"] = f"0x{info.Product_id & 0xFFFF:04X}"
        self.state["firmware_version"] = info.FirmwareVersion
        self.state["resolution_bits"] = info.DAC_resolution
        self.state["library_version"] = mcl.dll_version()
        self._axes = [axis for axis in AXES if info.axis_bitmap & (1 << (axis - 1))]
        if not self._axes:
            raise RuntimeError(f"The Nano-Drive {self.state['serial_number']} reports no axes (axis bitmap {info.axis_bitmap:#x})")
        commanded = None
        if info.FirmwareProfile & SUPPORTS_LAST_COMMANDED:
            try:
                commanded = mcl.commanded(self._handle)
            except (MadlibError, ValueError) as e:
                self.log.info("The last commanded positions could not be read (%s); targets start at the positions read", e)
        channels = []
        for axis in self._axes:
            here = self._read(axis)
            target = commanded[axis - 1] if commanded and axis <= 3 else here
            channels.append({"type": "linear", "unit": "um", "mode": "closed_loop", "modes": ["closed_loop"], "axis": AXES[axis],
                             "position_min": 0.0, "position_max": mcl.call("MCL_GetCalibration", axis, self._handle),
                             "target_position": round(target, 4), "actual_position": here, "status": "ok"})
        self.state["channels"] = channels
        self._locks = [threading.Lock() for _ in channels]
        self._failing = [False] * len(channels)

    def close(self):
        mcl, handle = getattr(self, "_mcl", None), getattr(self, "_handle", 0)
        if mcl is None:
            return
        try:
            if handle > 0:
                mcl.raw("MCL_ReleaseHandle", handle)
        except Exception:
            pass  # closing anyway: a gone link has nothing to release
        self._mcl, self._handle = None, 0

    # --- helpers -------------------------------------------------------------------------------------------------------------
    def _read(self, axis) -> float:
        return round(self._mcl.call("MCL_SingleReadN", axis, self._handle), 4)

    def _channel(self, channel):
        if not isinstance(channel, int) or isinstance(channel, bool) or not 0 <= channel < len(self.state["channels"]):
            raise ValueError(f"There is no channel {channel!r} (0 to {len(self.state['channels']) - 1})")
        return self.state["channels"][channel]

    def _in_range(self, channel, state, position, what="position"):
        if not state["position_min"] <= position <= state["position_max"]:
            raise ValueError(f"Channel {channel} ({state['axis']}) moves from {state['position_min']:g} to {state['position_max']:g} um, so the "
                             f"{what} {position:g} um is out of range")

    # --- actions -------------------------------------------------------------------------------------------------------------
    def _move(self, channel, state, position):
        self._in_range(channel, state, position)
        with self._locks[channel]:
            axis = self._axes[channel]
            self._mcl.call("MCL_SingleWriteN", position, axis, self._handle)
            state["target_position"] = position
            if self.settle_seconds > 0:
                time.sleep(self.settle_seconds)
            state["actual_position"] = self._read(axis)

    @action
    def set_position(self, channel: int, position: float):
        """Moves an axis to a position in micrometres (0 to its range, `position_max`) and returns once the stage has settled."""
        self._move(channel, self._channel(channel), float(position))

    @action
    def move_by(self, channel: int, distance: float):
        """Moves an axis by a distance in micrometres from its target (negative: towards 0); refused when that leaves the range."""
        state = self._channel(channel)
        self._move(channel, state, state["target_position"] + float(distance))

    @action
    def run_waveform(self, channel: int, points: list[float], interval_ms: float):
        """Moves an axis through a list of positions (micrometres), one every interval_ms milliseconds, timed by the controller, and returns
        when the last one is written; the stage stays there. The controller refuses intervals and lengths it cannot do (other programs
        name 1/6 to 5 ms and up to 6666 points)."""
        state = self._channel(channel)
        values = [float(p) for p in points]
        if not values:
            raise ValueError("The waveform has no points")
        if not interval_ms > 0:
            raise ValueError(f"The interval is a time in milliseconds greater than 0, not {interval_ms:g}")
        for p in values:
            self._in_range(channel, state, p, "point")
        with self._locks[channel]:
            axis = self._axes[channel]
            self._mcl.call("MCL_LoadWaveFormN", axis, len(values), float(interval_ms), (D * len(values))(*values), self._handle)
            state["target_position"] = values[-1]
            if self.settle_seconds > 0:
                time.sleep(self.settle_seconds)
            state["actual_position"] = self._read(axis)

    @action
    def simulate_unplug(self, seconds: float = 3.0):
        """Only when simulating: every call of the stand-in fails for a while, as with a pulled cable (to see the device go offline)."""
        if not self.simulate:
            raise ValueError("Only available with simulate = True")
        fake = self._fake
        fake.unplugged = True
        threading.Timer(seconds, lambda: setattr(fake, "unplugged", False)).start()

    # --- background ----------------------------------------------------------------------------------------------------------
    def run(self):
        while self.running:
            if self.sleep(self.poll_seconds):
                break
            self._poll()

    def _poll(self):
        """Reads every axis that is not being moved (a move reads its own). A lost link raises (offline, then connect again); another
        failure becomes the channel's status and is logged once."""
        for i, channel in enumerate(self.state["channels"]):
            if not self._locks[i].acquire(blocking=False):
                continue
            try:
                channel["actual_position"] = self._read(self._axes[i])
                if channel["status"] != "ok":
                    channel["status"] = "ok"
                    self.log.info("Channel %d can be read again", i)
                self._failing[i] = False
            except ConnectionLost:
                raise
            except (MadlibError, ValueError) as e:
                if not self._failing[i]:
                    self.log.warning("Channel %d: could not read it: %s", i, e)
                self._failing[i] = True
                channel["status"] = f"error: {e}"
                channel["actual_position"] = None
            finally:
                self._locks[i].release()
