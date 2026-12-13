# /// script
# requires-python = ">=3.11"
# dependencies = ["labjack-ljm", "LabJackPython"]
# ///
# title: LabJack data acquisition (U6, T4, T7, T8)
# maker: LabJack
# category: io
"""Analog inputs and outputs of a LabJack U6 (USB) or T4, T7, T8 (USB, Ethernet, WiFi); needs LabJack's LJM library or, for the U6, the UD driver / Exodriver.

Reads the analog inputs named in `ains` (AIN numbers) every `poll_seconds` and sets the analog outputs named in `dacs` (DAC numbers).
The device has two parts: `inputs` (profile `AnalogInput`) and `outputs` (`AnalogOutput`), so the state is
`{"inputs": {"channels": [...]}, "outputs": {"channels": [...]}}` and a script reaches them as `lab.<device>.inputs[1]` and
`lab.<device>.outputs[0].set_voltage(1.5)` (an index counts in that part's list), or by the channels' names. Name the channels with
`channel_names = {"inputs.channels": ["Photodiode", ...], "outputs.channels": ["Piezo", ...]}` in devices.json.

**Models and libraries** (both MIT licensed, from LabJack, installed into the device's environment):
* T4, T7, T8 (and T7-Pro) through `labjack-ljm`, which needs LabJack's LJM library (the "LJM software" installer, Windows, macOS,
  Linux). `connection` is any, usb, ethernet or wifi; `identifier` a serial number, IP address or device name (empty: the first one).
  Registers `AIN#`, `AIN#_RANGE`, `DAC#`, read and written with `eReadNames`, `eReadName`, `eWriteName`.
* U6 (and U6-Pro) through `LabJackPython`, which needs LabJack's UD driver (Windows) or the Exodriver (macOS, Linux); USB only,
  `identifier` is its serial number. Inputs with `U6.getAIN` (calibrated, single-ended), outputs with the 16-bit DAC feedback command
  and LabJack's calibration (`voltageToDACBits`).
* `model = "any"` takes the first T-series device LJM finds, else the first U6.
* Not supported yet: the U3 (its FIO/EIO lines are analog or digital by configuration, which this driver would have to change, and it has
  no input ranges) and the UE9 (other ranges and resolutions in LabJackPython); both would be a backend like the U6's. The Digit has no
  analog I/O.

**Inputs:** single-ended or as configured on the device (a T-series input set to differential in LabJack's Kipling stays so; the driver
never writes `AIN#_NEGATIVE_CH`). Ranges (±V), `set_range`: U6 and T7 10, 1, 0.1, 0.01; T8 11, 9.6, 4.8, 2.4, 1.2, 0.6, 0.3, 0.15,
0.075, 0.036, 0.018; the T4 has fixed ranges (AIN0-3 ±10 V, AIN4-11 0 to 2.5 V, and those only where the line is configured as analog,
which the driver does not change), so its channels have no `range`. A T-series input shows the range the device has; a U6 input
±10 V. The range set last with `set_range` is remembered and set again at the next start (also after the LabJack was unplugged), which
changes an input's setting, never an output. A reading beyond 1.02 x the range is `None` with status `overrange` (a guess: the datasheets
do not say where the converter saturates); a failed read is `None` with status `error: ...`, logged once.

**Outputs:** DAC0 and DAC1 on every model: 0 to 5 V (U6: from about 0.02 V; T4, T7), T8 0 to 10 V (LabJack: about -0.1 to 10 V).
`output_limits` narrows them per output (`[[0, 2.5], [0, 5]]`, in the order of `dacs`), and `set_voltage` refuses a value outside,
it never clamps. **No (re)start writes an output:** a T-series DAC is read back at the start (a read of `DAC#` returns the last value
written, LabJack's T-series datasheet), so `target_voltage` is what the device puts out. A U6 cannot report its DACs through
LabJackPython: its `target_voltage` is the value this device set last (remembered over restarts) and `is_read_back` is false; before
anything was ever set it shows 0 (the factory power-up value, which another program or a changed power-up default would make wrong).

**Connection:** a LabJack that is not found at the start, or one that is unplugged or loses its network link, makes the device offline,
and it connects again by itself. A missing LJM library, UD driver or Exodriver is an error that says what to install.

`simulate = True` replaces the library with a stand-in that has the same calls (a T7, or the model named), so the driver's own code runs:
AIN0 and AIN1 read DAC0 and DAC1 (looped back), AIN2 a slow sine of 0.5 V, AIN3 2 V (overrange on the ±1 V range and below), the others a millivolt of noise.

Possible extras, not built: digital I/O (FIO/EIO/CIO), streaming (`eStreamStart`/`streamConfig`; a stream of samples would need a C#
plugin to reach a widget), resolution index and settling time, differential inputs on the U6, thermocouples, the T7's extended channels.

Function names and arguments are those of `labjack-ljm` 1.23 and `LabJackPython` 2.3 (read in their source), register names, ranges and
DAC limits from LabJack's T-series and U6 datasheets; the loop of the author's earlier C# U6 component. Untested on hardware."""

import math
import random
import threading
import time

from laborchestra import Device, Part, action
from laborchestra.profiles import AnalogInput, AnalogOutput
from laborchestra.transport import ConnectionLost

T7_RANGES = [10.0, 1.0, 0.1, 0.01]
MODELS = {  # name: (number of AIN, ranges ±V or None (fixed), DAC limits V)
    "T4": (12, None, (0.0, 5.0)),
    "T7": (14, T7_RANGES, (0.0, 5.0)),
    "T8": (8, [11.0, 9.6, 4.8, 2.4, 1.2, 0.6, 0.3, 0.15, 0.075, 0.036, 0.018], (0.0, 10.0)),
    "U6": (14, T7_RANGES, (0.0, 5.0)),  # gain index 0..3 = x1, x10, x100, x1000
}
def T4_FIXED(ain: int) -> float:
    """The T4's fixed input span in V (AIN0-3 ±10 V, AIN4-11 0 to 2.5 V), for the overrange check only."""
    return 10.0 if ain < 4 else 2.5


OVERRANGE = 1.02  # a reading beyond this times the range counts as overrange (a guess, see the docstring)
LJM_TYPES = {4: "T4", 7: "T7", 8: "T8"}  # labjack.ljm.constants.dtT4 ...
LJM_CONNECTIONS = {1: "usb", 2: "tcp", 3: "ethernet", 4: "wifi"}  # constants.ctUSB ...
# labjack.ljm.errorcodes that mean the device is gone or cannot be reached now: offline, connect again
LJM_LINK = {1223, 1224, 1226, 1227, 1230, 1231, 1233, 1236, 1238, 1239, 1240, 1241, 1261, 1262, 1263, 1264}
LJM_NOT_FOUND = 1227


class LabJackError(RuntimeError):
    """The LabJack refused a call or reported an error (not a lost link)."""


# --- backends: the same few operations over each library ------------------------------------------------------------------------
class _TSeries:
    """A T4, T7 or T8 through labjack.ljm (`ljm` is the module, or the stand-in)."""

    def __init__(self, ljm, model: str, connection: str, identifier: str):
        self.ljm = ljm
        self.handle = self._call(ljm.openS, model if model != "any" else "ANY", connection.upper(), identifier or "ANY")
        device_type, connection_type, serial, *_ = self._call(ljm.getHandleInfo, self.handle)
        if device_type not in LJM_TYPES:
            self.close()
            raise LabJackError(f"The LabJack found is of type {device_type}, which this driver does not read (T4, T7, T8)")
        self.model, self.serial, self.connection = LJM_TYPES[device_type], serial, LJM_CONNECTIONS.get(connection_type, str(connection_type))

    def _call(self, fn, *args):
        try:
            return fn(*args)
        except self.ljm.LJMError as e:
            code = getattr(e, "errorCode", None)
            if code in LJM_LINK:
                raise ConnectionLost(f"LabJack: {e}") from e
            raise LabJackError(str(e)) from e

    def read_inputs(self, ains: list[int]) -> list[float]:
        names = [f"AIN{a}" for a in ains]
        return self._call(self.ljm.eReadNames, self.handle, len(names), names) if names else []

    def read_input(self, ain: int) -> float:
        return self._call(self.ljm.eReadName, self.handle, f"AIN{ain}")

    def read_range(self, ain: int) -> float:
        return self._call(self.ljm.eReadName, self.handle, f"AIN{ain}_RANGE")

    def write_range(self, ain: int, value: float):
        self._call(self.ljm.eWriteName, self.handle, f"AIN{ain}_RANGE", value)

    def read_output(self, dac: int) -> float | None:
        return self._call(self.ljm.eReadName, self.handle, f"DAC{dac}")  # the last value written (T-series datasheet, DAC)

    def write_output(self, dac: int, volts: float):
        self._call(self.ljm.eWriteName, self.handle, f"DAC{dac}", volts)

    def close(self):
        try:
            self.ljm.close(self.handle)
        except Exception:
            pass  # closing anyway: a gone device has nothing to release


class _U6:
    """A U6 through LabJackPython's `u6` module (or the stand-in). The range is a gain index sent with every reading."""

    model, connection = "U6", "usb"

    def __init__(self, u6, identifier: str):
        self.u6 = u6
        if identifier and not identifier.isdigit():
            raise ValueError(f"A U6 is chosen by its serial number (digits), not {identifier!r}")
        self.gains: dict[int, int] = {}
        device = u6.U6(autoOpen=False)
        try:
            if identifier:
                device.open(firstFound=False, serial=int(identifier))  # also reads the calibration constants from flash
            else:
                device.open()
        except u6.LabJackException as e:
            what = f"with the serial number {identifier}" if identifier else ""
            raise ConnectionLost(f"No LabJack U6 {what} found on USB ({e}): is it connected, and not used by another program?".replace("  ", " ")) from e
        self.device, self.serial = device, getattr(device, "serialNumber", None)

    def _call(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except self.u6.LowlevelErrorException as e:  # the U6 answered with an error code: the command, not the link
            raise LabJackError(f"LabJack U6: {e}") from e
        except (self.u6.LabJackException, OSError) as e:  # no or a broken answer: unplugged
            raise ConnectionLost(f"LabJack U6: {e}") from e

    def read_input(self, ain: int) -> float:
        return self._call(self.device.getAIN, ain, resolutionIndex=0, gainIndex=self.gains.get(ain, 0), settlingFactor=0, differential=False)

    def read_inputs(self, ains: list[int]) -> list[float]:
        return [self.read_input(a) for a in ains]

    def read_range(self, ain: int) -> float:
        return T7_RANGES[self.gains.get(ain, 0)]

    def write_range(self, ain: int, value: float):
        self.gains[ain] = T7_RANGES.index(value)  # used from the next reading on

    def read_output(self, dac: int) -> float | None:
        return None  # LabJackPython has no read-back of the U6's DACs

    def write_output(self, dac: int, volts: float):
        bits = self._call(self.device.voltageToDACBits, volts, dacNumber=dac, is16Bits=True)
        self._call(self.device.getFeedback, self.u6.DAC16(dac, bits))

    def close(self):
        try:
            self.device.close()
        except Exception:
            pass


def _ljm_module():
    try:
        from labjack import ljm
    except ImportError as e:
        raise RuntimeError("The Python package labjack-ljm is missing from the device's environment (it is in the driver's header)") from e
    import sys
    if getattr(sys.modules.get("labjack.ljm.ljm"), "_staticLib", True) is None:
        raise RuntimeError("LabJack's LJM library was not found: install the LJM software from labjack.com (for T4, T7, T8)")
    return ljm


def _u6_module():
    try:
        import LabJackPython
        import u6
    except ImportError as e:
        raise RuntimeError("The Python package LabJackPython is missing from the device's environment (it is in the driver's header)") from e
    if LabJackPython.staticLib is None:
        raise RuntimeError("LabJack's driver for the U6 was not found: install the UD driver (Windows) or the Exodriver (macOS, Linux) "
                           "from labjack.com")
    return u6


# --- stand-ins for the libraries, for `simulate` -------------------------------------------------------------------------------------
class _FakeHardware:
    """The signals of the simulated LabJack: AIN0/1 read DAC0/1, AIN2 a sine, AIN3 2 V, the rest noise; a reading saturates at 1.06 x its
    range (a guess of what a converter does). `unplugged` makes every call fail as a pulled cable does."""

    def __init__(self, model: str):
        self.model = model
        count, ranges, _ = MODELS[model]
        self.ranges = {a: (ranges[0] if ranges else T4_FIXED(a)) for a in range(count)}
        self.dacs = [0.0, 0.0]
        self.unplugged, self.held, self.writes = False, False, []
        self._random = random.Random(7)

    def signal(self, ain: int, value_range: float) -> float:
        if ain < 2:
            v = self.dacs[ain]
        elif ain == 2:
            v = 0.5 * math.sin(2 * math.pi * 0.2 * time.monotonic())
        elif ain == 3:
            v = 2.0
        else:
            v = 0.0
        v += self._random.gauss(0, 0.0003)
        limit = 1.06 * value_range
        return max(-limit, min(limit, v))


class _FakeLjm:
    """labjack.ljm as far as the driver uses it."""

    class LJMError(Exception):
        def __init__(self, errorCode=None, errorString=""):
            self.errorCode, self.errorString = errorCode, errorString
            super().__init__(f"LJM library error code {errorCode} {errorString}")

    SERIALS = {"T4": 440012345, "T7": 470012345, "T8": 480012345}

    def __init__(self, hardware: _FakeHardware):
        self.hw = hardware

    def _check(self):
        if self.hw.unplugged:
            raise self.LJMError(1239, "LJME_RECONNECT_FAILED")

    def openS(self, deviceType="ANY", connectionType="ANY", identifier="ANY"):
        serial = self.SERIALS[self.hw.model]
        if self.hw.unplugged or deviceType.upper() not in ("ANY", self.hw.model) or identifier.upper() not in ("ANY", str(serial)):
            raise self.LJMError(1227, "LJME_DEVICE_NOT_FOUND")
        self.hw.held = True
        return 1

    def getHandleInfo(self, handle):
        self._check()
        return {"T4": 4, "T7": 7, "T8": 8}[self.hw.model], 1, self.SERIALS[self.hw.model], 0, 0, 64

    def _name(self, name):
        if name.startswith("DAC") and name[3:].isdigit() and int(name[3:]) < 2:
            return "DAC", int(name[3:])
        if name.startswith("AIN"):
            number, _, suffix = name[3:].partition("_")
            if number.isdigit() and int(number) in self.hw.ranges and suffix in ("", "RANGE") and not (suffix and self.hw.model == "T4"):
                return "AIN" + ("_RANGE" if suffix else ""), int(number)
        raise self.LJMError(1250, f"LJME_INVALID_ADDRESS ({name})")

    def eReadName(self, handle, name):
        self._check()
        kind, n = self._name(name)
        if kind == "DAC":
            return self.hw.dacs[n]
        if kind == "AIN_RANGE":
            return self.hw.ranges[n]
        return self.hw.signal(n, self.hw.ranges[n])

    def eReadNames(self, handle, numFrames, aNames):
        return [self.eReadName(handle, n) for n in aNames[:numFrames]]

    def eWriteName(self, handle, name, value):
        self._check()
        kind, n = self._name(name)
        self.hw.writes.append((name, value))
        if kind == "DAC":
            self.hw.dacs[n] = value
        elif kind == "AIN_RANGE":
            allowed = MODELS[self.hw.model][1]
            if value not in allowed:
                raise self.LJMError(2350, "INVALID_RANGE")  # a device error (2000s); the number is made up
            self.hw.ranges[n] = value
        else:
            raise self.LJMError(1252, "LJME_INVALID_DIRECTION")

    def close(self, handle):
        self.hw.held = False


class _FakeU6Module:
    """LabJackPython's u6 module as far as the driver uses it."""

    class LabJackException(Exception):
        pass

    class LowlevelErrorException(LabJackException):
        pass

    class DAC16:
        def __init__(self, Dac, Value):
            self.dac, self.value = Dac, Value

    def __init__(self, hardware: _FakeHardware):
        hw, module = hardware, self

        class U6:
            def __init__(self, debug=False, autoOpen=True, **kargs):
                self.handle, self.serialNumber = None, None
                if autoOpen:
                    self.open(**kargs)

            def _check(self):
                if hw.unplugged or self.handle is None:
                    raise module.LabJackException("Communication Failure: Low-level response has no bytes.")

            def open(self, localId=None, firstFound=True, serial=None, devNumber=None, handleOnly=False, LJSocket=None, loadCalibration=True):
                if hw.unplugged or (serial is not None and serial != 360012345):
                    raise module.LabJackException("Couldn't open device. Please check that the device you are trying to open is connected.")
                self.handle, self.serialNumber = 1, 360012345
                hw.held = True

            def getAIN(self, positiveChannel, resolutionIndex=0, gainIndex=0, settlingFactor=0, differential=False):
                self._check()
                if positiveChannel not in hw.ranges or gainIndex not in range(4):
                    raise module.LowlevelErrorException("AIN: invalid channel or gain")
                return hw.signal(positiveChannel, T7_RANGES[gainIndex])

            def voltageToDACBits(self, volts, dacNumber=0, is16Bits=False):
                return int(max(min(volts * 13200.0 + 30, 0xFFFF), 0))  # about LabJack's nominal 16-bit slope and offset

            def getFeedback(self, *commandlist):
                self._check()
                for c in commandlist:
                    hw.dacs[c.dac] = (c.value - 30) / 13200.0
                    hw.writes.append((f"DAC{c.dac}", c.value))
                return [None] * len(commandlist)

            def close(self):
                self.handle = None
                hw.held = False

        self.U6 = U6


# --- the device -------------------------------------------------------------------------------------------------------------------
class Inputs(Part):
    """The analog inputs (`ains`), as `lab.<device>.inputs[0]` or by name."""

    profiles = [AnalogInput]
    persist = ["channels.*.ain", "channels.*.range"]  # the range set with set_range, with its AIN number: kept when `ains` is reordered
    state = {"channels": []}

    @action
    def set_range(self, channel: int, range: float):
        """The range of an input in volts, ±; one of its `ranges`. Remembered over restarts."""
        device = self.device
        state = device._channel("inputs", channel)
        if "ranges" not in state:
            raise ValueError(f"The {device.state['model']} has fixed input ranges: AIN{state['ain']} cannot be set")
        wanted = next((r for r in state["ranges"] if math.isclose(r, float(range), rel_tol=1e-6)), None)
        if wanted is None:
            raise ValueError(f"AIN{state['ain']} takes the ranges {state['ranges']} (±V), not {range:g}")
        with self.lock:
            device._labjack.write_range(state["ain"], wanted)
            value = device._labjack.read_input(state["ain"])  # so that the reading in the state is one of the new range
        state["range"] = wanted
        device._store(state, value)


class Outputs(Part):
    """The analog outputs (`dacs`), as `lab.<device>.outputs[0]` or by name."""

    profiles = [AnalogOutput]
    persist = ["channels.*.dac", "channels.*.target_voltage"]  # the voltage set, with its DAC number; never written at a start
    state = {"channels": []}

    @action
    def set_voltage(self, channel: int, voltage: float):
        """Sets an output to a voltage in volts, within its voltage_min and voltage_max."""
        device = self.device
        state = device._channel("outputs", channel)
        voltage = float(voltage)
        if not state["voltage_min"] <= voltage <= state["voltage_max"]:
            raise ValueError(f"DAC{state['dac']} takes {state['voltage_min']:g} to {state['voltage_max']:g} V, so {voltage:g} V is out of range")
        with self.lock:
            device._labjack.write_output(state["dac"], voltage)
        state["target_voltage"] = voltage


class Labjack(Device):
    """Analog inputs and outputs of a LabJack U6, T4, T7 or T8."""

    inputs = Inputs()
    outputs = Outputs()
    option_choices = {"model": "models", "identifier": "find_devices"}

    model: str = "any"  # U6, T4, T7, T8, or any (the first T-series device LJM finds, else the first U6)
    connection: str = "any"  # T-series: any, usb, ethernet or wifi; a U6 is always usb
    identifier: str = ""  # serial number, IP address or device name (T-series), serial number (U6); empty: the first one found
    ains: list = [0, 1, 2, 3]  # AIN numbers to read, in this order (the channels of `inputs`)
    dacs: list = [0, 1]  # DAC numbers (0, 1), in this order (the channels of `outputs`)
    output_limits: list = []  # [[min, max], ...] in V per output, within the model's range; empty: the model's range
    poll_seconds = 0.5  # how often the inputs are read
    simulate = False  # no hardware: a stand-in for the library (a T7, or the model named)

    state = {"simulated": False, "model": None, "serial_number": None, "connection": None}

    @staticmethod
    def models():
        return [("any", "Any (first found)"), "U6", "T4", "T7", "T8"]

    @staticmethod
    def find_devices():
        """The T-series devices LJM can open (a U6 is typed: listing it would open it)."""
        ljm = _ljm_module()
        found, types, connections, serials, _ = ljm.listAllS("ANY", "ANY")
        return [(str(s), f"{LJM_TYPES.get(t, t)} · {s} · {LJM_CONNECTIONS.get(c, c)}") for t, c, s in zip(types, connections, serials)]

    def connect(self):
        model = self.model.strip().upper() if self.model.strip().lower() != "any" else "any"
        if model != "any" and model not in MODELS:
            raise ValueError(f"'model' is one of U6, T4, T7, T8 or any, not {self.model!r}")
        connection = self.connection.strip().lower()
        if connection not in ("any", "usb", "ethernet", "wifi"):
            raise ValueError(f"'connection' is any, usb, ethernet or wifi, not {self.connection!r}")
        identifier = str(self.identifier).strip()
        lj = self._labjack = self._open(model, connection, identifier)
        self._failing = {}
        try:
            self._prepare(lj)
            self._poll()
        except BaseException:
            self.close()
            raise

    def _prepare(self, lj):
        """Checks the options against the model found and reads what the LabJack has; writes nothing to an output."""
        count, ranges, (dac_low, dac_high) = MODELS[lj.model]
        for name, numbers, top in (("ains", self.ains, count - 1), ("dacs", self.dacs, 1)):
            bad = [n for n in numbers if isinstance(n, bool) or not isinstance(n, int) or not 0 <= n <= top]
            if bad or len(set(numbers)) != len(numbers):
                raise ValueError(f"'{name}' lists {'AIN' if name == 'ains' else 'DAC'} numbers of the {lj.model}, 0 to {top}, each once, not {numbers}")
        limits = self._limits(lj.model, dac_low, dac_high)
        # what is in the lists now: the saved ranges and voltages before the first connect, the current ones at a reconnect
        saved_ranges = {c["ain"]: c.get("range") for c in self.state["inputs"]["channels"] if "ain" in c}
        saved_outputs = {c["dac"]: c.get("target_voltage") for c in self.state["outputs"]["channels"] if "dac" in c}
        self.state.update(simulated=self.simulate, model=lj.model, serial_number=lj.serial, connection=lj.connection)
        with self.lock:
            channels = []
            for ain in self.ains:
                channel = {"ain": ain, "voltage": None, "status": "starting"}
                if ranges:
                    saved, there = saved_ranges.get(ain), float(lj.read_range(ain))
                    if saved in ranges and saved != there:
                        lj.write_range(ain, saved)  # an input's setting, never an output; only when the LabJack lost it (a power cycle)
                    channel["range"] = float(saved) if saved in ranges else there
                    channel["ranges"] = list(ranges)
                channels.append(channel)
            outputs = []
            for i, dac in enumerate(self.dacs):
                here = lj.read_output(dac)  # nothing is written to an output here
                saved = saved_outputs.get(dac)
                target = here if here is not None else (saved if saved is not None else 0.0)
                outputs.append({"dac": dac, "target_voltage": round(float(target), 6), "voltage_min": limits[i][0], "voltage_max": limits[i][1],
                                "is_read_back": here is not None})
        self.state["inputs"]["channels"] = channels
        self.state["outputs"]["channels"] = outputs

    def _open(self, model, connection, identifier):
        if self.simulate:
            if getattr(self, "_hardware", None) is None:  # kept over restarts of the device, like a real LabJack
                self._hardware = _FakeHardware("T7" if model == "any" else model)
            hw = self._hardware
            return _U6(_FakeU6Module(hw), identifier) if hw.model == "U6" else _TSeries(_FakeLjm(hw), model, connection, identifier)
        if model == "U6":
            if connection not in ("any", "usb"):
                raise ValueError("A U6 is connected by USB: set 'connection' to usb or any")
            return _U6(_u6_module(), identifier)
        if model != "any":
            return _TSeries(_ljm_module(), model, connection, identifier)
        missing, not_found = [], []  # any: the T-series first, then a U6
        try:
            return _TSeries(_ljm_module(), "any", connection, identifier)
        except ConnectionLost as e:
            if getattr(e.__cause__, "errorCode", None) != LJM_NOT_FOUND:
                raise
            not_found.append(str(e))
        except RuntimeError as e:
            missing.append(str(e))
        if connection in ("any", "usb") and (not identifier or identifier.isdigit()):
            try:
                return _U6(_u6_module(), identifier)
            except ConnectionLost as e:
                not_found.append(str(e))
            except RuntimeError as e:
                missing.append(str(e))
        if not not_found:
            raise RuntimeError("; ".join(missing))
        raise ConnectionLost("No LabJack found (" + "; ".join(not_found + missing) + ")")

    def _limits(self, model, low, high):
        given = self.output_limits
        if not given:
            return [(low, high)] * len(self.dacs)
        if len(given) != len(self.dacs) or not all(isinstance(p, list) and len(p) == 2 for p in given):
            raise ValueError(f"'output_limits' is a [min, max] pair per output ({len(self.dacs)}), not {given}")
        pairs = [(float(a), float(b)) for a, b in given]
        for dac, (a, b) in zip(self.dacs, pairs):
            if not low <= a < b <= high:
                raise ValueError(f"'output_limits' of DAC{dac}: [{a:g}, {b:g}] V is not within what the {model} puts out, {low:g} to {high:g} V")
        return pairs

    def close(self):
        lj = getattr(self, "_labjack", None)
        if lj is not None:
            lj.close()
        self._labjack = None

    # --- reading -------------------------------------------------------------------------------------------------------------
    def run(self):
        while self.running:
            if self.sleep(self.poll_seconds):
                break
            self._poll()

    def _poll(self):
        """Reads every input in one call (T-series: one request); if that fails for another reason than a lost link, each on its own, so
        one bad input does not hide the others. A lost link raises (offline, then connect again)."""
        channels = self.state["inputs"]["channels"]
        with self.lock:
            try:
                values = self._labjack.read_inputs([c["ain"] for c in channels])
            except LabJackError:
                values = []
                for c in channels:
                    try:
                        values.append(self._labjack.read_input(c["ain"]))
                    except LabJackError as e:
                        values.append(e)
        for channel, value in zip(channels, values):
            self._store(channel, value)

    def _store(self, channel, value):
        ain = channel["ain"]
        if isinstance(value, Exception):
            voltage, status = None, f"error: {value}"
        else:
            limit = channel.get("range") or T4_FIXED(ain)
            voltage, status = (None, "overrange") if abs(value) > OVERRANGE * limit else (round(float(value), 7), "ok")
        if status.startswith("error") and not self._failing.get(ain):
            self.log.warning("AIN%d: could not read it: %s", ain, value)
        elif status == "ok" and self._failing.get(ain):
            self.log.info("AIN%d can be read again", ain)
        self._failing[ain] = status.startswith("error")
        channel["voltage"], channel["status"] = voltage, status

    # --- actions -------------------------------------------------------------------------------------------------------------
    def _channel(self, profile: str, channel):
        channels = self.state[profile]["channels"]
        if isinstance(channel, bool) or not isinstance(channel, int) or not 0 <= channel < len(channels):
            raise ValueError(f"There is no {profile[:-1]} channel {channel!r} (0 to {len(channels) - 1})")
        return channels[channel]

    @action
    def simulate_unplug(self, seconds: float = 3.0):
        """Only when simulating: every call of the stand-in fails for a while, as with a pulled cable (to see the device go offline)."""
        if not self.simulate:
            raise ValueError("Only available with simulate = True")
        hw = self._hardware
        hw.unplugged = True
        threading.Timer(seconds, lambda: setattr(hw, "unplugged", False)).start()
