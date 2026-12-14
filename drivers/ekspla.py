# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
# title: EKSPLA pulsed laser (REMOTECONTROL; CPU8000 pump controller, OPO/OPG)
# maker: EKSPLA
# category: optics
"""EKSPLA pulsed lasers with a CPU8000 pump controller (and their OPO/OPG), over USB, RS-232 or TCP; needs EKSPLA's REMOTECONTROL library (Windows).

**Connection:** EKSPLA's library `REMOTECONTROL64.dll` (`REMOTECONTROL.dll` for a 32-bit Python), with its helper libraries
(`usbcand64.dll`, `canrs23264.dll`, `cantcp64.dll`), comes with EKSPLA's software for the laser and is not shipped. It reads the laser's
configuration file `REMOTECONTROL.CSV` (one per laser: its devices and registers) from the current folder when it connects, so
`config_folder` names the folder that holds it (empty: the folder of the library); the driver switches to that folder for the connect
only. `library` is the path of the DLL (empty: in `config_folder`, else on the system's search path). `connection` is `usb`, `rs232`
(then `port`, e.g. `COM3`) or `tcp` (the address is not an argument of the library's connect: it comes from EKSPLA's own configuration,
how exactly is not known). The library holds one connection per process; every LabOrchestra device runs in its own process, but two
devices (or EKSPLA's own program) on one laser will fight over it, so one device serves the whole laser. A laser that does not answer
(switched off, chiller off, cable out) makes the device offline, and it connects again by itself.

**Registers:** the library addresses a register by device and name: the device is the first column of `REMOTECONTROL.CSV` without
its trailing spaces, a colon and the decimal value of the column "ID" (`CPU8000 ;$10` is `CPU8000:16`), the register is the last
"Name" column (`Frequency divider`). `controller` is the pump controller the driver switches and sets (`CPU8000:16`; a laser with two,
like the author's, has a second one at `CPU8000:17`, synchronised to the first: only its faults are read). The driver uses `Power`
(OFF/ON/FAULT), `Continuous / Burst mode / Trigger burst` (Continuous/Burst/Trigger), `Burst length` (1 to 50000), `Frequency divider`
(1 to 5000), and reads, where the laser's `REMOTECONTROL.CSV` has them (an older or shorter one lacks some; each is checked at the
connect, and one that is missing is left out with one INFO line): `Repetition rate`, `Synchronization mode`, `Burst pulses to go`,
`Fault source`, the five interlock states, `Diode current ON`, `Display Current`, `Output Energy level` of the controller, the
`Fault source` of the other CPU8000 controllers, the OPO's `PG_CAN:31` `Status` (and `WaveLength`), and `Display temperature` and
`Stable` of the crystal ovens (devices `TK6 ...`). A laser whose names differ changes them with `preset`, a JSON object over `PRESET`
(`{"opo": {"device": "PG_CAN:32"}}`; a dict merges one level down, `null` leaves a part out).

**State:** one channel (never named by the driver; the channel is addressed on the device: `lab.laser.set_on(True)`). `is_on` is
`Power` (FAULT is off, with the fault in `status`). `status` is "ok", the fault of this or another controller (`fault: COOLING`,
`fault on CPU8000:17: DRIVER`), `interlock open: flow, cooling 2`, or `diode current off` (`Power` ON with `Diode current ON` OFF);
`is_interlock_ok` is False when an interlock state says NOT OK or a controller's fault is INTERLOCK; `actual_current` is the pump
diode current (A). `pulses.repetition_rate` is `Repetition rate` / divider (the controller's own rate before the divider); with
`Synchronization mode` External the pulses follow the trigger input, so the mode is `external` instead of `continuous` (`modes` is
`["external", "burst"]`) and the rate is `None`. The synchronization mode is set in EKSPLA's software (the register is writable only
with administrator rights), never by the driver. `pulses.burst` has `size` (a burst of 1 is a single pulse) and `remaining` (`Burst
pulses to go`). `fire_burst` writes "Trigger" into the mode register (in burst mode only, refused while a burst still has pulses to go)
and returns at once; a register that still says "Trigger" from the burst before is set back to "Burst" first (as the author's earlier
driver did). The power is a fixed 100 %: REMOTECONTROL has no power setting for these lasers (`Output Energy level` OFF/Adjust/MAX is
shown as `energy_level`; a user cannot write it), so `set_power` takes only 100. The `Repetition rate` is not offered as a setting
(writable only with administrator or service rights). `opo_status` is the OPO's status (Off, Initiation, Tuning..., Ok.); `ovens` the
crystal ovens' temperature and whether they are stable (`{"sh": {"temperature": 48.66, "is_stable": true}}`). **Tuning** (`tuning`,
`set_wavelength`) only where the configuration has a `WaveLength` register on the OPO (an EKSPLA configuration of 2013 had one, 3 to 2600
nm; the author's laser of today has none, so it has no tuning); `set_wavelength` returns once the OPO's status is "Ok."
(`actual_wavelength` is `None` while it tunes). There is no pulse energy: the OPO's `Raw data OPO` is a detector count, not joules (a
register in mJ can be named with `{"opo": {"pulse_energy": "<name>"}}`). Connecting and restarts only read: nothing is switched on and
no pulse setting is changed. A value the laser refuses (out of its limits, a register a user may not write) is a `ValueError` with the
library's reason; `set_on` is refused while a controller reports a fault or an interlock is open, and when the laser does not stay on.

`simulate = True` replaces the library with a stand-in that has the same functions, return codes and the registers, values, value lists,
limits and user rights of the author's laser (two CPU8000, an OPO without `WaveLength`, two ovens), so the driver's own register code runs.

**Sources:** EKSPLA's documentation of REMOTECONTROL was not found online. Function names come from the DLL's exports; the signatures,
the connection types (USB 0, RS-232 1, TCP 2) and the return codes from the author's earlier C# driver (experiment-components,
`EKSPLA/`); the register names, value lists, limits, formats and user rights from the `REMOTECONTROL.CSV` export of the author's laser
(2026: CPU8000 at 16 and 17, LDCO48BP TEC modules 24 and 25, PG_CAN 31, HV40W 40, TK6 SH 44 and TK6 TH 45) and the shorter
configuration of 2013 that came with the earlier driver. Still guessed: the calling convention of the 32-bit DLL (stdcall, as .NET used
it); that the library's text of a register is the number without its unit (as the export's "Value" column shows: `100.5` for `%.1fHz`;
a unit after it is ignored), which is why scaled registers (rate, current, temperatures) are read as text and only plain counts (divider,
burst length, pulses to go) as numbers; that a device name keeps a space inside it (`TK6 SH:44`: the ovens are found among the library's
device names by their prefix, so that does not matter for them); that the rate applies before the divider; what the controller does
when the user role may not read a register (it is then left out like a missing one); and how "Trigger" behaves after a burst.
Untested on hardware."""

import copy
import ctypes
import ctypes.util
import os
import re
import struct
import sys
import threading
import time

from laborchestra import Device, action
from laborchestra.profiles import Laser
from laborchestra.transport import ConnectionLost

CONNECTIONS = {"usb": 0, "rs232": 1, "tcp": 2}  # the library's ConnectionType (3 is its own simulation, not used)
ERRORS = {1: "no more data", 2: "no configuration file REMOTECONTROL.CSV found", 3: "wrong configuration file",
          4: "buffer too short", 5: "no such device", 6: "no such register", 7: "cannot connect", 8: "timeout waiting for the laser's answer",
          9: "the register is read only", 10: "the register is not non-volatile", 11: "value above the upper limit",
          12: "value below the lower limit", 13: "value not allowed", 14: "register is not being logged", 15: "not enough memory",
          16: "log is empty", 17: "already connected", 18: "not connected"}
NO_MORE_DATA, NO_CONFIG, ALREADY_CONNECTED = 1, 2, 17
LINK = {7, 8, 18}  # the laser does not answer: offline, connect again
REFUSED = {9, 11, 12, 13}  # the laser (or its configuration) refuses the value: a ValueError for the caller
LOG_OVERFLOW = 0x80000000  # a flag on a successful result, not an error

PRESET = {  # register names of the author's laser (REMOTECONTROL.CSV); parts after "divider" are optional and checked at the connect
    "power": {"register": "Power", "off": "OFF", "on": "ON", "fault": "FAULT"},
    "mode": {"register": "Continuous / Burst mode / Trigger burst", "continuous": "Continuous", "burst": "Burst", "trigger": "Trigger"},
    "burst_size": {"register": "Burst length", "max": 50000},
    "divider": {"register": "Frequency divider"},
    "burst_remaining": {"register": "Burst pulses to go"},
    "repetition_rate": {"register": "Repetition rate"},  # Hz, before the divider
    "sync": {"register": "Synchronization mode", "internal": "Internal", "external": "External"},
    "fault": {"register": "Fault source", "none": "NONE", "interlock": "INTERLOCK"},
    "interlocks": {"open": "NOT OK", "registers": {"External interlock state": "external", "Cooling interlock state": "cooling",
                                                   "Cooling interlock 2 state": "cooling 2", "Cooling interlock 3 state": "cooling 3",
                                                   "Flow interlock state": "flow"}},
    "diode": {"register": "Diode current ON", "off": "OFF"},
    "current": {"register": "Display Current"},  # A
    "energy_level": {"register": "Output Energy level"},
    "controllers": {"prefix": "CPU8000"},  # the other pump controllers: their Fault source
    "opo": {"device": "PG_CAN:31", "status": "Status", "ready": "Ok.", "wavelength": "WaveLength", "wavelength_min": 3.0,
            "wavelength_max": 2600.0, "pulse_energy": None},  # pulse_energy: a register in mJ, where a laser has one
    "ovens": {"prefix": "TK6", "temperature": "Display temperature", "stable": "Stable", "is_stable": "Stable"},
}
REQUIRED = ("power", "mode", "burst_size", "divider")


def merge(preset: dict, changes: dict) -> dict:
    """The preset with the user's changes: a dict merges one level down, None leaves the part out."""
    unknown = sorted(set(changes) - set(preset))
    if unknown:
        raise ValueError(f"'preset' has unknown keys {unknown}; it may change {sorted(preset)}")
    merged = {}
    for key, value in preset.items():
        new = changes.get(key, value)
        if key in changes and isinstance(value, dict) and isinstance(new, dict):
            new = {**value, **new}
        if new is None and key in REQUIRED:
            raise ValueError(f"'preset' cannot leave out '{key}': the driver needs it")
        if new is not None:
            merged[key] = copy.deepcopy(new)  # the connect changes its own copy (parts this laser lacks)
    return merged


def number(text: str) -> float | None:
    """The number at the start of a register's text ("100.5", or "100.5Hz" if the library adds the unit); None for anything else."""
    match = re.match(r"\s*[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?", text)
    return float(match.group(0)) if match else None


# --- the library ------------------------------------------------------------------------------------------------------------
P, I, U, D = ctypes.c_char_p, ctypes.c_int, ctypes.c_uint, ctypes.c_double
SIGNATURES = {  # name: (argument types, result type); strings are ANSI, results an RmtCtrlErr (unsigned)
    "rcConnect": ([I, I], U), "rcDisconnect": ([], U),
    "rcGetFirstDeviceName": ([P, I], U), "rcGetNextDeviceName": ([P, I], U),
    "rcGetRegAsString": ([P, P, P, I, I, ctypes.POINTER(I)], U), "rcSetRegFromString": ([P, P, P], U),
    "rcGetRegAsDouble": ([P, P, ctypes.POINTER(D), I, ctypes.POINTER(I)], U), "rcSetRegFromDouble": ([P, P, D], U),
}


def library_name() -> str:
    return "REMOTECONTROL.dll" if struct.calcsize("P") == 4 else "REMOTECONTROL64.dll"


def load_library(path: str = "", config_folder: str = ""):
    """REMOTECONTROL with the argument types of the old driver's declarations."""
    if not path:
        if sys.platform != "win32":
            raise RuntimeError("EKSPLA's REMOTECONTROL library exists for Windows only: run this device on the Windows computer the laser is "
                               "connected to (a remote worker), or set simulate = true")
        beside = os.path.join(config_folder, library_name()) if config_folder else ""
        path = (beside if beside and os.path.exists(beside) else None) or ctypes.util.find_library(library_name()[:-4])
    if not path:
        raise RuntimeError(f"EKSPLA's library {library_name()} was not found: install EKSPLA's software for the laser, and set the option "
                           f"'library' to the path of {library_name()} (or 'config_folder' to the folder that holds it and REMOTECONTROL.CSV)")
    folder = os.path.dirname(os.path.abspath(path))
    if sys.platform == "win32" and os.path.isdir(folder):  # the helper libraries (usbcand64.dll, ...) are loaded by REMOTECONTROL later, by name
        os.environ["PATH"] = folder + os.pathsep + os.environ.get("PATH", "")
        os.add_dll_directory(folder)
    try:
        lib = ctypes.WinDLL(path) if sys.platform == "win32" and struct.calcsize("P") == 4 else ctypes.CDLL(path)
    except OSError as e:
        raise RuntimeError(f"EKSPLA's library {path} could not be loaded ({e}): check the option 'library' (a 64-bit Python needs "
                           "REMOTECONTROL64.dll, a 32-bit one REMOTECONTROL.dll)") from e
    for name, (args, result) in SIGNATURES.items():
        function = getattr(lib, name)
        function.argtypes, function.restype = args, result
    return lib


class RemoteControlError(RuntimeError):
    def __init__(self, what: str, code: int):
        self.code = code
        super().__init__(f"{what}: {ERRORS.get(code, 'unknown error')} ({code})")


def _bytes(text: str) -> bytes:
    return text.encode("latin-1")


class _RemoteControl:
    """The library's calls, one at a time, with the result checked. Outputs are ctypes buffers and pointers, so a stand-in written in
    Python can fill them in."""

    def __init__(self, lib, timeout_ms: int):
        self.lib, self.timeout_ms, self._mutex = lib, timeout_ms, threading.Lock()

    def raw(self, name, *args) -> int:
        with self._mutex:
            return getattr(self.lib, name)(*args) & ~LOG_OVERFLOW

    def call(self, what: str, name, *args):
        code = self.raw(name, *args)
        if code:
            error = RemoteControlError(what, code)
            if code in LINK:
                raise ConnectionLost(str(error)) from error
            if code in REFUSED:
                raise ValueError(str(error)) from error
            raise error

    def connect(self, connection: int, com: int):
        code = self.raw("rcConnect", connection, com)
        if code == ALREADY_CONNECTED:  # left over from a connection of this process that was not closed
            self.raw("rcDisconnect")
            code = self.raw("rcConnect", connection, com)
        if code:
            error = RemoteControlError("Connecting to the laser", code)
            if code in LINK:
                raise ConnectionLost(f"{error}: is the laser switched on and connected, and not used by EKSPLA's own program?") from error
            raise error

    def disconnect(self):
        self.raw("rcDisconnect")

    def device_names(self) -> list[str]:
        names, buffer = [], ctypes.create_string_buffer(256)
        code = self.raw("rcGetFirstDeviceName", buffer, len(buffer))
        while code == 0 and len(names) < 100:
            names.append(buffer.value.decode("latin-1"))
            code = self.raw("rcGetNextDeviceName", buffer, len(buffer))
        return names

    def get_string(self, device: str, register: str) -> str:
        buffer, stamp = ctypes.create_string_buffer(256), I()
        self.call(f"{device} / {register}", "rcGetRegAsString", _bytes(device), _bytes(register), buffer, len(buffer), self.timeout_ms, ctypes.pointer(stamp))
        return buffer.value.decode("latin-1").strip()

    def get_number(self, device: str, register: str) -> float:
        value, stamp = D(), I()
        self.call(f"{device} / {register}", "rcGetRegAsDouble", _bytes(device), _bytes(register), ctypes.pointer(value), self.timeout_ms, ctypes.pointer(stamp))
        return value.value

    def set_string(self, device: str, register: str, value: str):
        self.call(f"{device} / {register} = {value}", "rcSetRegFromString", _bytes(device), _bytes(register), _bytes(value))

    def set_number(self, device: str, register: str, value: float):
        self.call(f"{device} / {register} = {value:g}", "rcSetRegFromDouble", _bytes(device), _bytes(register), float(value))


MODE_REGISTER = "Continuous / Burst mode / Trigger burst"


def _laser_registers(tuning: bool = False) -> dict:
    """The registers the driver touches, as in the REMOTECONTROL.CSV export of the author's laser: (device, register): [value, allowed
    values or (min, max), writable by a user (rights with "U" and without "Ur"), text format]. `tuning` adds the `WaveLength` of the
    configuration of 2013."""
    interlock = ("OK", "NOT OK", "Defeated")
    registers = {}
    for address, sync, rate, external, current in ((16, "Internal", 100.5, "OK", 145.3), (17, "External", 101.2, "Defeated", 141.2)):
        d = f"CPU8000:{address}"
        registers.update({
            (d, "Power"): ["OFF" if address == 16 else "ON", ("OFF", "ON", "FAULT"), True, None],  # AUS
            (d, "Diode current ON"): ["ON", ("OFF", "ON"), True, None],  # AUS
            (d, "Display Current"): [current, (0, 130.0), False, "%.1f"],  # ArUrSr, A
            (d, "Fault source"): ["NONE", ("NONE", "DRIVER", "COOLING", "INTERLOCK"), False, None],  # ArUrSr
            (d, "Synchronization mode"): [sync, ("Internal", "External"), False, None],  # ASr: the administrator writes it
            (d, "Repetition rate"): [rate, (0.1, 1100.0), False, "%.1f"],  # AS: administrator and service; Hz
            (d, "Output Energy level"): ["MAX", ("OFF", "Adjust", "MAX"), False, None],  # AUrS
            (d, "Frequency divider"): [1, (1, 5000), True, "%d"],  # AUS
            (d, "Burst length"): [1, (1, 50000), True, "%d"],  # AUS
            (d, "Burst pulses to go"): [0, (1, 50000), False, "%d"],  # ArUrSr
            (d, MODE_REGISTER): ["Continuous", ("Continuous", "Burst", "Trigger"), True, None],  # AUS
            (d, "External interlock state"): [external, interlock, False, None],  # ArUrSr, all five
            (d, "Cooling interlock state"): ["OK", interlock, False, None],
            (d, "Cooling interlock 2 state"): ["Defeated", interlock, False, None],
            (d, "Cooling interlock 3 state"): ["OK", interlock, False, None],
            (d, "Flow interlock state"): ["OK", interlock, False, None],
        })
    registers[("PG_CAN:31", "Status")] = ["Ok.", ("Off", "Initiation", "Tuning...", "Ok."), False, None]  # ArUrSr
    registers[("PG_CAN:31", "OPG locked")] = [0, (0, 65535), True, "%d"]  # AUS
    for name, temperature in (("TK6 SH:44", 48.66), ("TK6 TH:45", 57.11)):
        registers[(name, "Power")] = ["ON", ("OFF", "ON"), True, None]  # AUS
        registers[(name, "Display temperature")] = [temperature, (-2.56, 256.84), False, "%.2f"]  # ArUrSr, degC
        registers[(name, "Stable")] = ["Stable", ("Not Stable", "Stable"), False, None]  # ArUrSr
    if tuning:
        registers[("PG_CAN:31", "WaveLength")] = [450.0, (3, 2600), True, "%.0f"]  # AUS, nm (the configuration of 2013)
    return registers


class _FakeRemoteControl:
    """REMOTECONTROL that is not there, for `simulate`: the registers of the author's laser (`_laser_registers`) with their limits, value
    lists and user rights, the library's return codes, and a laser that follows what is written (a fault or an open interlock makes `Power`
    read FAULT; a burst counts its pulses down at the repetition rate; tuning takes a moment). `unplugged` makes every call time out, as a
    laser that is switched off does; `writes` lists what was written, `bursts` the bursts fired."""

    DEVICES = ["UCP:4", "CPU8000:16", "CPU8000:17", "LDCO48BP:24", "LDCO48BP:25", "PG_CAN:31", "HV40W:40", "TK6 SH:44", "TK6 TH:45"]

    def __init__(self, tuning: bool = False):
        self.registers = _laser_registers(tuning)
        self.connected, self.unplugged, self.writes, self.bursts, self._tuned_at = False, False, [], [], 0.0
        self._running = {}  # controller: (start, size) of the burst it fires
        self._next = 0

    def _check(self, device, register):
        if self.unplugged:
            return 8
        if not self.connected:
            return 18
        if device.decode() not in self.DEVICES:
            return 5
        if (device.decode(), register.decode()) not in self.registers:
            return 6
        return 0

    def _value(self, key):
        device, register = key
        if key == ("PG_CAN:31", "Status") and time.monotonic() < self._tuned_at:
            return "Tuning..."
        if register == "Burst pulses to go" and device in self._running:
            start, size = self._running[device]
            rate = self.registers[(device, "Repetition rate")][0] / self.registers[(device, "Frequency divider")][0]
            return max(0, size - int((time.monotonic() - start) * rate))
        return self.registers[key][0]

    def _write(self, device, register, value):
        code = self._check(device, register)
        if code:
            return code
        key = (device.decode(), register.decode())
        entry = self.registers[key]
        if not entry[2]:
            return 9
        allowed = entry[1]
        if isinstance(allowed[0], str):
            if value not in allowed:
                return 13
        elif value > allowed[1]:
            return 11
        elif value < allowed[0]:
            return 12
        self.writes.append((key[1], value))
        controller = key[0]
        if key[1] == "Power" and value == "ON" and controller.startswith("CPU8000"):
            if self.registers[(controller, "Fault source")][0] != "NONE":
                value = "FAULT"
            elif any(v[0] == "NOT OK" for (d, r), v in self.registers.items() if d == controller and r.endswith("interlock state")):
                self.registers[(controller, "Fault source")][0], value = "INTERLOCK", "FAULT"
        if key[1] == MODE_REGISTER and value == "Trigger":
            if entry[0] != "Burst":
                return 13  # only from burst mode (it stays "Trigger" afterwards)
            if self._value((controller, "Burst pulses to go")):
                return 13
            size = int(self.registers[(controller, "Burst length")][0])
            self.bursts.append(size)
            self._running[controller] = (time.monotonic(), size)
        if key == ("PG_CAN:31", "WaveLength"):
            self._tuned_at = time.monotonic() + 0.2
        entry[0] = value
        return 0

    # library functions
    def rcConnect(self, connection, com):
        if self.connected:
            return 17
        if self.unplugged:
            return 7
        self.connected = True
        return 0

    def rcDisconnect(self):
        self.connected = False
        return 0

    def rcGetFirstDeviceName(self, buffer, size):
        self._next = 0
        return self.rcGetNextDeviceName(buffer, size)

    def rcGetNextDeviceName(self, buffer, size):
        if self.unplugged:
            return 8
        if self._next >= len(self.DEVICES):
            return 1
        buffer.value, self._next = self.DEVICES[self._next].encode(), self._next + 1
        return 0

    def rcGetRegAsString(self, device, register, buffer, size, timeout, stamp):
        code = self._check(device, register)
        if not code:
            key = (device.decode(), register.decode())
            value = self._value(key)
            buffer.value = (value if isinstance(value, str) else (self.registers[key][3] or "%g") % value).encode()
        return code

    def rcGetRegAsDouble(self, device, register, value, timeout, stamp):
        code = self._check(device, register)
        if not code:
            v = self._value((device.decode(), register.decode()))
            if isinstance(v, str):
                return 13  # a text register (whether the real library gives its index is not known)
            value.contents.value = float(v)
        return code

    def rcSetRegFromString(self, device, register, value):
        return self._write(device, register, value.decode())

    def rcSetRegFromDouble(self, device, register, value):
        return self._write(device, register, value)


# --- the device --------------------------------------------------------------------------------------------------------------
class Ekspla(Device):
    """An EKSPLA pulsed laser through EKSPLA's REMOTECONTROL library: emission, continuous or burst mode, frequency divider, burst length,
    faults and interlocks, the crystal ovens, and the wavelength of an OPO that has a WaveLength register."""

    profiles = [Laser]
    units = {"channels.*.ovens.*.temperature": "degC"}

    controller = "CPU8000:16"  # the pump controller that is switched and set (device name: see the module's description)
    preset: dict = {}  # changes to the register names as JSON ({"opo": {"device": "PG_CAN:32"}}, {"ovens": null}); {}: as they are
    connection = "usb"  # usb, rs232 or tcp
    port: str = ""  # with rs232: the COM port, e.g. "COM3"
    option_choices = {"connection": "connections", "port": "serial_ports"}
    config_folder: str = ""  # the folder with the laser's REMOTECONTROL.CSV (from EKSPLA); empty: the folder of the library
    library: str = ""  # path of REMOTECONTROL64.dll; empty: in config_folder, else the system's search path
    timeout_s = 0.1  # how long the library waits for the laser's answer to a read (the old driver's value)
    poll_s = 1.0  # how often the registers are read
    tuning_timeout_s = 60.0  # set_wavelength gives up when the OPO is not "Ok." after this long
    simulate = False  # no hardware: a stand-in for the library with the registers of the author's laser

    state = {"simulated": False, "channels": []}

    @staticmethod
    def connections():
        return [("usb", "USB"), ("rs232", "RS-232 (set port)"), ("tcp", "TCP/IP (address from EKSPLA's configuration)")]

    def connect(self):
        self._preset = merge(PRESET, self.preset or {})
        if self.connection not in CONNECTIONS:
            raise ValueError(f"'connection' is one of {sorted(CONNECTIONS)}, not {self.connection!r}")
        com = 0
        if self.connection == "rs232":
            digits = self.port.upper().removeprefix("COM")
            if not digits.isdigit():
                raise ValueError(f"With connection rs232, set 'port' to the laser's COM port (e.g. COM3), not {self.port!r}")
            com = int(digits)
        if self.simulate:
            if getattr(self, "_fake", None) is None:
                self._fake = _FakeRemoteControl()
            self._rc = _RemoteControl(self._fake, int(round(self.timeout_s * 1000)))
            self._rc.connect(CONNECTIONS[self.connection], com)
        else:
            lib = load_library(self.library, self.config_folder)
            folder = self.config_folder or os.path.dirname(os.path.abspath(self.library or lib._name))
            if not os.path.exists(os.path.join(folder, "REMOTECONTROL.CSV")):
                raise RuntimeError(f"There is no REMOTECONTROL.CSV in {folder}: set 'config_folder' to the folder of EKSPLA's software that holds "
                                   "the laser's REMOTECONTROL.CSV")
            self._rc = _RemoteControl(lib, int(round(self.timeout_s * 1000)))
            here = os.getcwd()
            os.chdir(folder)  # the library reads REMOTECONTROL.CSV from the current folder when it connects
            try:
                self._rc.connect(CONNECTIONS[self.connection], com)
            finally:
                os.chdir(here)
        self.state["simulated"] = self.simulate
        try:
            self._probe()
            self.state["channels"] = [self._read_channel()]
        except Exception:
            self._rc.disconnect()
            raise

    def _has(self, device: str, register: str) -> bool:
        """Whether the library answers for this register (no: not in this laser's REMOTECONTROL.CSV, or not readable for this user)."""
        try:
            self._rc.get_string(device, register)
            return True
        except (RemoteControlError, ValueError):
            return False

    def _probe(self):
        """Which optional registers this laser's configuration has (each one that is missing leaves its part out)."""
        p, rc, device = self._preset, self._rc, self.controller
        try:
            rc.get_string(device, p["power"]["register"])  # the laser answers at all (the old driver: else the chiller may be off)
        except RemoteControlError as e:
            if e.code in (5, 6):
                raise RuntimeError(f"{e}: the laser's configuration has the devices {rc.device_names()}; set 'controller' to its pump "
                                   f"controller (or change the register names with the option 'preset')") from e
            raise
        try:
            names = rc.device_names()
        except RemoteControlError:
            names = []
        missing = []
        for part in ("burst_remaining", "repetition_rate", "sync", "fault", "diode", "current", "energy_level"):
            if part in p and not self._has(device, p[part]["register"]):
                missing.append(p.pop(part)["register"])
        self._interlocks = {}
        if "interlocks" in p:
            for register, label in p["interlocks"]["registers"].items():
                if self._has(device, register):
                    self._interlocks[register] = label
                else:
                    missing.append(register)
        self._others = []
        if "controllers" in p and "fault" in p:
            self._others = [n for n in names if n.startswith(p["controllers"]["prefix"]) and n != device and self._has(n, p["fault"]["register"])]
        if "opo" in p:
            o = p["opo"]
            if not self._has(o["device"], o["status"]):
                missing.append(f"{o['device']} / {o['status']}")
                p.pop("opo")
            else:
                for key in ("wavelength", "pulse_energy"):
                    if o.get(key) and not self._has(o["device"], o[key]):
                        missing.append(f"{o['device']} / {o[key]}")
                        o[key] = None
        self._ovens = {}
        if "ovens" in p:
            o = p["ovens"]
            for name in names:
                if name.startswith(o["prefix"]) and self._has(name, o["temperature"]):
                    key = name.split(":")[0][len(o["prefix"]):].strip().lower().replace(" ", "_") or name.split(":")[-1]
                    self._ovens[key] = name
        if missing:
            self.log.info("Not in this laser's REMOTECONTROL.CSV, so not shown: %s", ", ".join(missing))

    def close(self):
        rc = getattr(self, "_rc", None)
        if rc is not None:
            try:
                rc.disconnect()
            except Exception:
                pass  # closing anyway: a laser that is gone has nothing to disconnect
            self._rc = None

    # --- reading -----------------------------------------------------------------------------------------------------------
    def _mode(self, value: str, external: bool = False) -> str:
        m = self._preset["mode"]
        if value in (m["burst"], m["trigger"]):
            return "burst"
        if value == m["continuous"]:
            return "external" if external else "continuous"
        raise RuntimeError(f"The register '{m['register']}' says {value!r}, which the driver does not know ({m['continuous']}, {m['burst']}, {m['trigger']})")

    def _read_channel(self) -> dict:
        p, rc, device = self._preset, self._rc, self.controller

        def text(part, register_device=device):
            return rc.get_string(register_device, p[part]["register"])

        with self.lock:
            power, mode = text("power"), text("mode")
            divider = round(rc.get_number(device, p["divider"]["register"]))
            size = round(rc.get_number(device, p["burst_size"]["register"]))
            remaining = round(rc.get_number(device, p["burst_remaining"]["register"])) if "burst_remaining" in p else None
            rate = number(text("repetition_rate")) if "repetition_rate" in p else None
            sync = text("sync") if "sync" in p else None
            fault = text("fault") if "fault" in p else None
            others = {name: text("fault", name) for name in self._others}
            open_interlocks = [label for register, label in self._interlocks.items() if rc.get_string(device, register) == p["interlocks"]["open"]]
            diode = text("diode") if "diode" in p else None
            current = number(text("current")) if "current" in p else None
            energy = text("energy_level") if "energy_level" in p else None
            if "opo" in p:
                o = p["opo"]
                opo_status = rc.get_string(o["device"], o["status"])
                wavelength = rc.get_number(o["device"], o["wavelength"]) if o.get("wavelength") else None
                pulse_energy = number(rc.get_string(o["device"], o["pulse_energy"])) if o.get("pulse_energy") else None
            ovens = {}
            if self._ovens:
                o = p["ovens"]
                ovens = {key: {"temperature": number(rc.get_string(name, o["temperature"])),
                               "is_stable": rc.get_string(name, o["stable"]) == o["is_stable"]} for key, name in self._ovens.items()}
        none = p["fault"]["none"] if "fault" in p else None
        faults = ([f"fault: {fault}"] if fault is not None and fault != none else []) + [
            f"fault on {name}: {value}" for name, value in others.items() if value != none]
        self._blocking = "; ".join(faults) or (f"interlock open: {', '.join(open_interlocks)}" if open_interlocks else None)
        if self._blocking:
            status = self._blocking
        elif power == p["power"]["fault"]:
            status = "fault"
        elif diode is not None and power == p["power"]["on"] and diode == p["diode"]["off"]:
            status = "diode current off"
        else:
            status = "ok"
        external = sync is not None and sync == p["sync"]["external"]
        burst = {"size": size, **({"size_max": p["burst_size"]["max"]} if p["burst_size"].get("max") else {}),
                 **({"remaining": remaining} if remaining is not None else {})}
        channel = {
            "is_on": power == p["power"]["on"], "target_power": 100.0, "power_unit": "%", "power_min": 100.0, "power_max": 100.0,
            "status": status,
            "pulses": {"repetition_rate": rate / divider if rate is not None and divider > 0 and not external else None,
                       "mode": self._mode(mode, external), "modes": ["external" if external else "continuous", "burst"], "divider": divider,
                       "burst": burst},
        }
        if fault is not None or self._interlocks:
            interlock = p["fault"]["interlock"] if "fault" in p else None
            channel["is_interlock_ok"] = not open_interlocks and interlock not in (fault, *others.values())
        if current is not None:
            channel["actual_current"] = current
        if energy is not None:
            channel["energy_level"] = energy
        if "opo" in p:
            o = p["opo"]
            channel["opo_status"] = opo_status
            if o.get("wavelength"):
                channel["tuning"] = {"target_wavelength": wavelength, "actual_wavelength": wavelength if opo_status == o["ready"] else None,
                                     "wavelength_min": float(o["wavelength_min"]), "wavelength_max": float(o["wavelength_max"])}
            if o.get("pulse_energy"):
                channel["pulses"]["pulse_energy"] = pulse_energy / 1000 if pulse_energy is not None else None  # mJ -> J
        if ovens:
            channel["ovens"] = ovens
        return channel

    def _refresh(self):
        channel = self.state["channels"][0]
        new = self._read_channel()
        for key in set(channel) - set(new) - {"name", "label"}:
            del channel[key]  # a part the laser no longer reports
        channel.update(new)

    def _channel(self, channel):
        if channel != 0 or isinstance(channel, bool):
            raise ValueError(f"The laser has one channel, 0, not {channel!r}")
        return self.state["channels"][0]

    # --- actions -----------------------------------------------------------------------------------------------------------
    @action
    def set_on(self, channel: int, is_on: bool):
        """Switches emission on or off (the register Power). Refused while a controller reports a fault or an interlock is open, and when
        the laser does not stay on (its status says why)."""
        self._channel(channel)
        p = self._preset
        with self.lock:
            if is_on:
                self._refresh()  # the state shows the fault the caller is told about
                if self._blocking:
                    raise ValueError(f"The laser cannot switch on: {self._blocking} (clear it on the laser first)")
            self._rc.set_string(self.controller, p["power"]["register"], p["power"]["on"] if is_on else p["power"]["off"])
            self._refresh()
        state = self.state["channels"][0]
        if is_on and not state["is_on"]:
            raise ValueError(f"The laser did not switch on: {state['status']}")

    @action
    def set_power(self, channel: int, power: float):
        """Only 100 %: REMOTECONTROL has no power setting for these lasers (the output energy level is set on the laser)."""
        state = self._channel(channel)
        if power != 100:
            raise ValueError(f"This laser has no power setting through REMOTECONTROL (its output energy level is {state.get('energy_level', 'set on the laser')}), "
                             "so the power is a fixed 100 %")

    @action
    def set_pulse_mode(self, channel: int, mode: str):
        """continuous (free running) or burst (pulses only on fire_burst); external instead of continuous where the controller is synchronised
        to its trigger input (set in EKSPLA's software)."""
        state = self._channel(channel)
        modes = state["pulses"]["modes"]
        if mode not in modes:
            if mode in ("continuous", "external"):
                raise ValueError(f"The controller's synchronization is {'external' if 'external' in modes else 'internal'} (set in EKSPLA's "
                                 f"software, not by LabOrchestra), so the mode is one of {modes}, not {mode!r}")
            raise ValueError(f"The mode is one of {modes}, not {mode!r}")
        m = self._preset["mode"]
        with self.lock:
            self._rc.set_string(self.controller, m["register"], m["burst"] if mode == "burst" else m["continuous"])
            self._refresh()

    @action
    def set_divider(self, channel: int, divider: int):
        """The frequency divider: the laser passes every n-th pulse (1: all); the repetition rate follows."""
        self._channel(channel)
        if int(divider) != divider or divider < 1:
            raise ValueError(f"The divider is a whole number of at least 1, not {divider!r}")
        with self.lock:
            self._rc.set_number(self.controller, self._preset["divider"]["register"], int(divider))
            self._refresh()

    @action
    def set_burst_size(self, channel: int, size: int):
        """The burst length: the pulses one fire_burst releases (1: a single pulse)."""
        self._channel(channel)
        if int(size) != size or size < 1:
            raise ValueError(f"The burst size is a whole number of at least 1, not {size!r}")
        with self.lock:
            self._rc.set_number(self.controller, self._preset["burst_size"]["register"], int(size))
            self._refresh()

    @action
    def fire_burst(self, channel: int):
        """Releases pulses.burst.size pulses (burst mode only); returns once the laser has the command, not when the burst has ended
        (pulses.burst.remaining counts down). Refused while the burst before still has pulses to go."""
        state = self._channel(channel)
        p, device = self._preset, self.controller
        m = p["mode"]
        with self.lock:
            current = self._rc.get_string(device, m["register"])
            if self._mode(current) != "burst":
                raise ValueError("fire_burst needs burst mode: the laser runs continuously (set_pulse_mode('burst') first)")
            if "burst_remaining" in p:
                remaining = round(self._rc.get_number(device, p["burst_remaining"]["register"]))
                if remaining > 0:
                    self._refresh()
                    raise ValueError(f"The burst before is still running ({remaining} pulses to go)")
            if current == m["trigger"]:  # still says "Trigger" from the burst before: armed again first
                self._rc.set_string(device, m["register"], m["burst"])
            self._rc.set_string(device, m["register"], m["trigger"])
            self._refresh()
        return state["pulses"]["burst"]["size"]

    @action
    def set_wavelength(self, channel: int, wavelength: float):
        """The OPO's wavelength in nanometres; returns once the OPO reports "Ok." (tuning_timeout_s at most). Only for a laser whose
        configuration has the OPO's WaveLength register."""
        state = self._channel(channel)
        o = self._preset.get("opo")
        if o is None or not o.get("wavelength"):
            raise ValueError("This laser has no tunable OPO: its REMOTECONTROL.CSV has no WaveLength register on the OPO (another name: the option preset)")
        if not o["wavelength_min"] <= wavelength <= o["wavelength_max"]:
            raise ValueError(f"The wavelength is {o['wavelength_min']:g} to {o['wavelength_max']:g} nm, not {wavelength:g}")
        with self.lock:
            self._rc.set_number(o["device"], o["wavelength"], float(wavelength))
            self._refresh()  # the register holds the new target; actual_wavelength is None while the OPO tunes
        try:
            deadline = time.monotonic() + self.tuning_timeout_s
            while True:
                time.sleep(0.1)
                with self.lock:
                    status = self._rc.get_string(o["device"], o["status"])
                if status == o["ready"]:
                    break
                if time.monotonic() > deadline:
                    raise TimeoutError(f"The OPO did not reach {wavelength:g} nm within {self.tuning_timeout_s:g} s (status {status!r})")
        finally:
            with self.lock:
                self._refresh()
        return state["tuning"]["actual_wavelength"]

    @action
    def simulate_unplug(self, seconds: float = 3.0):
        """Only when simulating: every call of the stand-in times out for a while, as with a laser switched off (to see it go offline)."""
        if not self.simulate:
            raise ValueError("Only available with simulate = True")
        fake = self._fake
        fake.unplugged = True
        threading.Timer(seconds, lambda: setattr(fake, "unplugged", False)).start()

    # --- background --------------------------------------------------------------------------------------------------------
    def run(self):
        while self.running:
            if self.sleep(self.poll_s):
                break
            with self.lock:
                self._refresh()
