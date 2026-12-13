# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
# title: EKSPLA pulsed laser (REMOTECONTROL; CPU8000 controller, OPO systems)
# maker: EKSPLA
# category: optics
"""EKSPLA pulsed lasers with a CPU8000 controller (and the tunable OPO systems built on them), over USB, RS-232 or TCP; needs EKSPLA's REMOTECONTROL library (Windows).

**Connection:** EKSPLA's library `REMOTECONTROL64.dll` (`REMOTECONTROL.dll` for a 32-bit Python), with its helper libraries
(`usbcand64.dll`, `canrs23264.dll`, `cantcp64.dll`), comes with EKSPLA's software for the laser and is not shipped. It reads the laser's
configuration file `REMOTECONTROL.CSV` (also from EKSPLA, one per laser: the devices and registers of that laser) from the current folder
when it connects, so `config_folder` names the folder that holds it (empty: the folder of the library); the driver switches to that
folder for the connect only. `library` is the path of the DLL (empty: in `config_folder`, else on the system's search path).
`connection` is `usb`, `rs232` (then `port`, e.g. `COM3`) or `tcp` (the address is not an argument of the library's connect: it comes
from EKSPLA's own configuration, how exactly is not known). The library holds one connection per process; every LabOrchestra device runs
in its own process, but two devices (or EKSPLA's own program) on one laser will fight over it. A laser that does not answer (switched
off, chiller off, cable out) makes the device offline, and it connects again by itself.

**Models:** the library addresses registers by device and register name (`CPU8000:16` / `Frequency divider`), and the names differ between
lasers, so `model` picks a preset of names. `opo` (the only one so far) is the author's tunable OPO system: pump controller `CPU8000:16`
(`Power` OFF/ON/FAULT, `Continuous / Burst mode / Trigger burst`, `Burst length`, `Frequency divider`, `Fault source`, `Output Energy
level`) and the OPO `PG_CAN:31` (`WaveLength` in nm, `Status`, `OPO`: the pulse energy in mJ). For another laser look at its
`REMOTECONTROL.CSV` (column "Name" is the register; the device is the first column without its spaces, a colon and the decimal value of
the column "ID": `CPU8000 ;$10` is `CPU8000:16`) and change what differs with `preset`, a JSON object over the preset
(`{"device": "CPU8000:17", "tuning": null}`; `null` leaves a part out).

**State:** one channel (never named by the driver). `is_on` is the `Power` register (FAULT is off, with the fault in `status`);
`pulses.mode` is continuous or burst (`modes`; the register has no external trigger mode), `divider` the frequency divider,
`burst.size` the burst length (a burst of 1 is a single pulse). `repetition_rate` is `base_repetition_rate` / divider: the laser does not
report its own rate, so set `base_repetition_rate` (Hz, from its data sheet), else it is `None`. `fire_burst` writes "Trigger" into the
mode register (in burst mode only) and returns at once; a register that still says "Trigger" from the burst before is set back to "Burst"
first (as the author's earlier driver did when it read "Trigger"). The power is a fixed 100 %: REMOTECONTROL has no power setting for
these lasers (the `Output Energy level` OFF/Adjust/MAX is shown as `energy_level`, set on the laser), so `set_power` takes only 100.
An OPO adds `tuning` (`set_wavelength` returns once the OPO's status is "Ok."; `actual_wavelength` is `None` while it tunes) and
`pulses.pulse_energy` (J). Connecting and restarts only read: nothing is switched on and no pulse setting is changed. A value the laser
refuses (out of its limits, a register it does not let a user write) is a `ValueError` with the library's reason; `set_on` is refused
while the controller reports a fault, and when the laser does not stay on.

`simulate = True` replaces the library with a stand-in that has the same functions, return codes and the registers of the `opo` preset
(a 50 Hz pump unless `base_repetition_rate` says otherwise), so the driver's own register code runs.

**Sources:** EKSPLA's documentation of REMOTECONTROL was not found online. Function names come from the DLL's exports; the signatures,
the connection types (USB 0, RS-232 1, TCP 2), the return codes, the register names and values and the device name format from the
author's earlier C# driver (experiment-components, `EKSPLA/`) and the `REMOTECONTROL.CSV` of the author's laser. Guesses: the calling
convention of the 32-bit DLL (stdcall, as .NET used it), that numeric registers such as the divider are read and written as plain numbers,
that `OPO` is the measured pulse energy, the OPO's range (3 to 2600 nm, the register's limits in that CSV; the laser's own range is
narrower), and how "Trigger" behaves after a burst. Untested on hardware."""

import ctypes
import ctypes.util
import os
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

PRESETS = {
    "opo": {
        "title": "Tunable OPO system (CPU8000 pump controller, PG_CAN OPO)",
        "device": "CPU8000:16",
        "power": {"register": "Power", "off": "OFF", "on": "ON", "fault": "FAULT"},
        "mode": {"register": "Continuous / Burst mode / Trigger burst", "continuous": "Continuous", "burst": "Burst", "trigger": "Trigger"},
        "burst_size": {"register": "Burst length", "max": 50000},
        "divider": {"register": "Frequency divider"},
        "fault": {"register": "Fault source", "none": "NONE", "interlock": "INTERLOCK"},
        "energy_level": {"register": "Output Energy level"},
        "tuning": {"device": "PG_CAN:31", "wavelength": "WaveLength", "status": "Status", "ready": "Ok.", "pulse_energy": "OPO",
                   "wavelength_min": 3.0, "wavelength_max": 2600.0},
    },
}


def merge(preset: dict, changes: dict) -> dict:
    """The preset with the user's changes: a dict merges one level down, None leaves the part out."""
    unknown = sorted(set(changes) - set(preset) - {"title"})
    if unknown:
        raise ValueError(f"'preset' has unknown keys {unknown}; it may change {sorted(k for k in preset if k != 'title')}")
    merged = {}
    for key, value in preset.items():
        new = changes.get(key, value)
        if key in changes and isinstance(value, dict) and isinstance(new, dict):
            new = {**value, **new}
        if new is not None:
            merged[key] = new
    return merged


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
    if sys.platform == "win32":  # the helper libraries (usbcand64.dll, ...) are loaded by REMOTECONTROL later, by name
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


class _FakeRemoteControl:
    """REMOTECONTROL that is not there, for `simulate`: the registers of the `opo` preset with the limits and values of the author's
    REMOTECONTROL.CSV, the library's return codes, and a laser that follows what is written (a fault makes `Power` read FAULT; tuning
    takes a moment). `unplugged` makes every call time out, as a laser that is switched off does; `writes` lists what was written."""

    def __init__(self):
        cpu, opo = "CPU8000:16", "PG_CAN:31"
        self.registers = {  # (device, register): [value, allowed values or (min, max), writable]
            (cpu, "Power"): ["OFF", ("OFF", "ON", "FAULT"), True],
            (cpu, "Continuous / Burst mode / Trigger burst"): ["Continuous", ("Continuous", "Burst", "Trigger"), True],
            (cpu, "Burst length"): [1.0, (1, 50000), True],
            (cpu, "Frequency divider"): [1.0, (1, 5000), True],
            (cpu, "Fault source"): ["NONE", ("NONE", "DRIVER", "COOLING", "INTERLOCK"), False],
            (cpu, "Output Energy level"): ["MAX", ("OFF", "Adjust", "MAX"), False],
            (opo, "WaveLength"): [450.0, (3, 2600), True],
            (opo, "Status"): ["Ok.", ("Off", "Initiation", "Tuning...", "Ok."), False],
            (opo, "OPO"): [37.6, (0, 55), False],
        }
        self.connected, self.unplugged, self.writes, self.bursts, self._tuned_at = False, False, [], [], 0.0
        self._devices, self._next = [cpu, "CPU8000:17", opo], 0

    def _check(self, device, register):
        if self.unplugged:
            return 8
        if not self.connected:
            return 18
        if device.decode() not in self._devices:
            return 5
        if (device.decode(), register.decode()) not in self.registers:
            return 6
        return 0

    def _value(self, key):
        if key == ("PG_CAN:31", "Status") and time.monotonic() < self._tuned_at:
            return "Tuning..."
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
        mode_key = ("CPU8000:16", "Continuous / Burst mode / Trigger burst")
        if key == ("CPU8000:16", "Power") and value == "ON" and self.registers[("CPU8000:16", "Fault source")][0] != "NONE":
            value = "FAULT"
        if key == mode_key and value == "Trigger":
            if entry[0] != "Burst":
                return 13  # only from burst mode (it stays "Trigger" afterwards)
            self.bursts.append(int(self.registers[("CPU8000:16", "Burst length")][0]))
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
        if self._next >= len(self._devices):
            return 1
        buffer.value, self._next = self._devices[self._next].encode(), self._next + 1
        return 0

    def rcGetRegAsString(self, device, register, buffer, size, timeout, stamp):
        code = self._check(device, register)
        if not code:
            value = self._value((device.decode(), register.decode()))
            buffer.value = (value if isinstance(value, str) else f"{value:g}").encode()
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
    and the wavelength of an OPO."""

    profiles = [Laser]

    model = "opo"  # the preset of device and register names (see the module's description)
    preset: dict = {}  # changes to the preset as JSON ({"device": "CPU8000:17", "tuning": null}); {}: the preset as it is
    connection = "usb"  # usb, rs232 or tcp
    port: str = ""  # with rs232: the COM port, e.g. "COM3"
    option_choices = {"model": "models", "connection": "connections", "port": "serial_ports"}
    config_folder: str = ""  # the folder with the laser's REMOTECONTROL.CSV (from EKSPLA); empty: the folder of the library
    library: str = ""  # path of REMOTECONTROL64.dll; empty: in config_folder, else the system's search path
    base_repetition_rate: float = 0.0  # Hz, the laser's own pulse rate before the divider (data sheet); 0: unknown, so repetition_rate is None
    timeout_ms = 100  # how long the library waits for the laser's answer to a read (the old driver's value)
    poll_seconds = 1.0  # how often the registers are read
    tuning_timeout_s = 60.0  # set_wavelength gives up when the OPO is not "Ok." after this long
    simulate = False  # no hardware: a stand-in for the library with the registers of the opo preset

    state = {"simulated": False, "model": None, "channels": []}

    @staticmethod
    def models():
        return [(name, f"{name}: {p['title']}") for name, p in PRESETS.items()]

    @staticmethod
    def connections():
        return [("usb", "USB"), ("rs232", "RS-232 (set port)"), ("tcp", "TCP/IP (address from EKSPLA's configuration)")]

    def connect(self):
        if self.model not in PRESETS:
            raise ValueError(f"'model' is one of {sorted(PRESETS)}, not {self.model!r}")
        self._preset = p = merge(PRESETS[self.model], self.preset or {})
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
            self._rc = _RemoteControl(self._fake, self.timeout_ms)
            self._rc.connect(CONNECTIONS[self.connection], com)
        else:
            lib = load_library(self.library, self.config_folder)
            folder = self.config_folder or os.path.dirname(os.path.abspath(self.library or lib._name))
            if not os.path.exists(os.path.join(folder, "REMOTECONTROL.CSV")):
                raise RuntimeError(f"There is no REMOTECONTROL.CSV in {folder}: set 'config_folder' to the folder of EKSPLA's software that holds "
                                   "the laser's REMOTECONTROL.CSV")
            self._rc = _RemoteControl(lib, self.timeout_ms)
            here = os.getcwd()
            os.chdir(folder)  # the library reads REMOTECONTROL.CSV from the current folder when it connects
            try:
                self._rc.connect(CONNECTIONS[self.connection], com)
            finally:
                os.chdir(here)
        self.state["simulated"], self.state["model"] = self.simulate, self.model
        try:
            self._probe(p)
            self.state["channels"] = [self._read_channel()]
        except Exception:
            self._rc.disconnect()
            raise

    def _probe(self, p):
        """Which optional parts this laser answers to (a register the configuration does not know leaves its part out)."""
        rc, device = self._rc, p["device"]
        try:
            rc.get_string(device, p["power"]["register"])  # the laser answers at all (the old driver: else the chiller may be off)
        except RemoteControlError as e:
            if e.code in (5, 6):
                names = rc.device_names()
                raise RuntimeError(f"{e}: the laser's configuration has the devices {names}; change 'device' (or the register) with the "
                                   f"option 'preset'") from e
            raise
        for part, read in (("fault", lambda q: rc.get_string(device, q["register"])), ("energy_level", lambda q: rc.get_string(device, q["register"])),
                           ("tuning", lambda q: rc.get_number(q["device"], q["wavelength"]))):
            if part in p:
                try:
                    read(p[part])
                except RemoteControlError as e:
                    self.log.warning("Leaving out %s: %s (change it with the option 'preset', or set it to null)", part, e)
                    p.pop(part)

    def close(self):
        rc = getattr(self, "_rc", None)
        if rc is not None:
            try:
                rc.disconnect()
            except Exception:
                pass  # closing anyway: a laser that is gone has nothing to disconnect
            self._rc = None

    # --- reading -----------------------------------------------------------------------------------------------------------
    def _mode(self, value: str) -> str:
        m = self._preset["mode"]
        if value in (m["burst"], m["trigger"]):
            return "burst"
        if value == m["continuous"]:
            return "continuous"
        raise RuntimeError(f"The register '{m['register']}' says {value!r}, which this preset does not know ({m['continuous']}, {m['burst']}, {m['trigger']})")

    def _read_channel(self) -> dict:
        p, rc = self._preset, self._rc
        device = p["device"]
        with self.lock:
            power = rc.get_string(device, p["power"]["register"])
            mode = rc.get_string(device, p["mode"]["register"])
            divider = round(rc.get_number(device, p["divider"]["register"]))
            size = round(rc.get_number(device, p["burst_size"]["register"]))
            fault = rc.get_string(device, p["fault"]["register"]) if "fault" in p else None
            energy = rc.get_string(device, p["energy_level"]["register"]) if "energy_level" in p else None
            if "tuning" in p:
                t = p["tuning"]
                wavelength = rc.get_number(t["device"], t["wavelength"])
                opo_status = rc.get_string(t["device"], t["status"])
                pulse_energy = rc.get_number(t["device"], t["pulse_energy"]) if t.get("pulse_energy") else None
        status = "ok"
        if fault is not None and fault != p["fault"]["none"]:
            status = f"fault: {fault}"
        elif power == p["power"]["fault"]:
            status = "fault"
        channel = {
            "is_on": power == p["power"]["on"], "target_power": 100.0, "power_unit": "%", "power_min": 100.0, "power_max": 100.0,
            "status": status,
            "pulses": {"repetition_rate": self.base_repetition_rate / divider if self.base_repetition_rate > 0 and divider > 0 else None,
                       "mode": self._mode(mode), "modes": ["continuous", "burst"], "divider": divider,
                       "burst": {"size": size, **({"size_max": p["burst_size"]["max"]} if p["burst_size"].get("max") else {})}},
        }
        if fault is not None:
            channel["is_interlock_ok"] = fault != p["fault"]["interlock"]
        if energy is not None:
            channel["energy_level"] = energy
        if "tuning" in p:
            t = p["tuning"]
            channel["tuning"] = {"target_wavelength": wavelength, "actual_wavelength": wavelength if opo_status == t["ready"] else None,
                                 "wavelength_min": float(t["wavelength_min"]), "wavelength_max": float(t["wavelength_max"])}
            channel["opo_status"] = opo_status
            if t.get("pulse_energy"):
                channel["pulses"]["pulse_energy"] = pulse_energy / 1000  # mJ -> J
        return channel

    def _refresh(self):
        self.state["channels"][0].update(self._read_channel())

    def _channel(self, channel):
        if channel != 0 or isinstance(channel, bool):
            raise ValueError(f"The laser has one channel, 0, not {channel!r}")
        return self.state["channels"][0]

    # --- actions -----------------------------------------------------------------------------------------------------------
    @action
    def set_on(self, channel: int, is_on: bool):
        """Switches emission on or off (the register Power). Refused while the controller reports a fault, and when the laser does not
        stay on (its status says why)."""
        self._channel(channel)
        p = self._preset
        with self.lock:
            if is_on and "fault" in p:
                fault = self._rc.get_string(p["device"], p["fault"]["register"])
                if fault != p["fault"]["none"]:
                    self._refresh()  # the state shows the fault the caller is told about
                    raise ValueError(f"The laser reports a fault ({fault}): clear it on the laser first")
            self._rc.set_string(p["device"], p["power"]["register"], p["power"]["on"] if is_on else p["power"]["off"])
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
        """continuous (free running) or burst (pulses only on fire_burst)."""
        self._channel(channel)
        m = self._preset["mode"]
        if mode not in ("continuous", "burst"):
            raise ValueError(f"The mode is continuous or burst, not {mode!r} (this laser's register has no external trigger mode)")
        with self.lock:
            self._rc.set_string(self._preset["device"], m["register"], m[mode])
            self._refresh()

    @action
    def set_divider(self, channel: int, divider: int):
        """The frequency divider: the laser passes every n-th pulse (1: all); the repetition rate follows."""
        self._channel(channel)
        if int(divider) != divider or divider < 1:
            raise ValueError(f"The divider is a whole number of at least 1, not {divider!r}")
        with self.lock:
            self._rc.set_number(self._preset["device"], self._preset["divider"]["register"], int(divider))
            self._refresh()

    @action
    def set_burst_size(self, channel: int, size: int):
        """The burst length: the pulses one fire_burst releases (1: a single pulse)."""
        self._channel(channel)
        if int(size) != size or size < 1:
            raise ValueError(f"The burst size is a whole number of at least 1, not {size!r}")
        with self.lock:
            self._rc.set_number(self._preset["device"], self._preset["burst_size"]["register"], int(size))
            self._refresh()

    @action
    def fire_burst(self, channel: int):
        """Releases pulses.burst.size pulses (burst mode only); returns once the laser has the command, not when the burst has ended."""
        state = self._channel(channel)
        m, device = self._preset["mode"], self._preset["device"]
        with self.lock:
            current = self._rc.get_string(device, m["register"])
            if self._mode(current) != "burst":
                raise ValueError("fire_burst needs burst mode: the laser runs continuously (set_pulse_mode(0, 'burst') first)")
            if current == m["trigger"]:  # still says "Trigger" from the burst before: armed again first
                self._rc.set_string(device, m["register"], m["burst"])
            self._rc.set_string(device, m["register"], m["trigger"])
            self._refresh()
        return state["pulses"]["burst"]["size"]

    @action
    def set_wavelength(self, channel: int, wavelength: float):
        """The OPO's wavelength in nanometres; returns once the OPO reports "Ok." (tuning_timeout_s at most)."""
        state = self._channel(channel)
        t = self._preset.get("tuning")
        if t is None:
            raise ValueError("This laser has no tunable OPO (the preset has no 'tuning')")
        if not t["wavelength_min"] <= wavelength <= t["wavelength_max"]:
            raise ValueError(f"The wavelength is {t['wavelength_min']:g} to {t['wavelength_max']:g} nm, not {wavelength:g}")
        with self.lock:
            self._rc.set_number(t["device"], t["wavelength"], float(wavelength))
            self._refresh()  # the register holds the new target; actual_wavelength is None while the OPO tunes
        try:
            deadline = time.monotonic() + self.tuning_timeout_s
            while True:
                time.sleep(0.1)
                with self.lock:
                    status = self._rc.get_string(t["device"], t["status"])
                if status == t["ready"]:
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
            if self.sleep(self.poll_seconds):
                break
            with self.lock:
                self._refresh()
