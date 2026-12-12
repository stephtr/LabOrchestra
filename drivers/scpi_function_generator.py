# /// script
# requires-python = ">=3.11"
# dependencies = ["pyserial", "pyvisa", "pyvisa-py"]  # serial for GW Instek's USB port, VISA for USB-TMC; the network needs neither
# ///
# title: SCPI function generator
# category: source
"""Keysight 33500 and 33200, Rigol DG, Tektronix AFG, GW Instek AFG, Siglent SDG; network, USB or serial.

Function generators of the common makes over SCPI: standard waveforms with frequency, amplitude, offset, phase, duty cycle and the
load the output is set for, on one or two outputs. Which instrument it is comes from ``*IDN?``; the option ``family`` forces one.

| Family (``family``) | Models | Connection |
|---|---|---|
| ``keysight_33500`` | Keysight/Agilent 33500B (33509B to 33522B) and 33600A (33611A to 33622A); one or two outputs | LAN (port 5025), USB (VISA) |
| ``keysight_33200`` | Agilent/Keysight 33210A, 33220A, 33250A; one output | LAN (port 5025), USB or GPIB (VISA) |
| ``rigol_dg1000z`` | Rigol DG1000Z, DG800, DG900 (also the Pro models); one or two outputs | LAN (port **5555**), USB (VISA) |
| ``rigol_dg1000`` | Rigol DG1022, DG1022A (the older DG1000 without Z); two outputs | USB (VISA) |
| ``tektronix_afg3000`` | Tektronix AFG3000 (B and C) and AFG31000; one or two outputs | LAN (set ``tcp_port`` to the instrument's socket port), USB (VISA) |
| ``tektronix_afg1000`` | Tektronix AFG1022, AFG1062; two outputs | USB (VISA) |
| ``gw_instek_afg2225`` | GW Instek AFG-2225; two outputs | USB: a virtual serial port (``port``) |
| ``gw_instek_afg2000`` | GW Instek AFG-2005/2012/2025/2105/2112/2125; one output | USB: a virtual serial port (``port``) |
| ``siglent_sdg`` | Siglent SDG1000X (also Plus), SDG2000X, SDG6000X; two outputs | LAN (port 5025), USB (VISA) |

Give one of ``host`` (and ``tcp_port``), ``resource`` (a VISA address such as ``USB0::0x0957::0x2C07::MY52800000::INSTR``; needs a VISA
library such as NI-VISA or Keysight IO Libraries, or pyvisa-py with libusb) or ``port`` (a serial port). Channels are counted from 0:
channel 0 is the output marked CH1 on the front panel.

Units: frequency Hz, amplitude **volts peak to peak into the load the output is set for** (``load``: 50 ohm, another value, or None for
high impedance), offset V, phase degrees, duty cycle percent. The driver sets the amplitude unit of each output to Vpp where the instrument
has a unit setting (the front panel may show Vrms or dBm), and Keysight's angle unit to degrees; Tektronix reports the phase in radians,
which is converted. A changed load changes what the instrument shows (50 ohm to high impedance doubles amplitude and offset), as it says
in every manual; the state follows. ``duty_cycle`` is the pulse's while the function is ``pulse``, else the square's (Tektronix: always the
pulse's, its square wave is fixed at 50 %; Siglent has one duty cycle for both).

* Everything is read back from the instrument at the start and every ``poll_s``, so changes at its front panel show up. ``waveform`` is
  the instrument's own name for its function (``function`` is ``arb`` for every waveform that is none of the standard ones).
* **No (re)start switches an output on, and none switches one off either:** connecting only reads, apart from the display units above.
  Nothing is remembered across restarts: the instrument keeps its own settings.
* A value the instrument refuses or corrects is a ``ValueError`` that names the value: from its error queue (``SYST:ERR?``) where it has
  one (not Siglent and the GW Instek AFG-2000, whose manuals have none), and from the read-back for all (a corrected value is in the
  state, the error says what the instrument made of it). Frequency and amplitude are checked first against what the manual or data
  sheet gives for the model (``frequency_max`` is the sine's; other waveforms go less high, which the instrument then refuses).
* If the instrument cannot be reached the device goes **offline** and reconnects by itself; the values keep what they were.
* ``simulate = True`` runs a simulated Keysight 33522B (two outputs) on a real socket inside the driver, answering the SCPI commands of
  its manual (clipping out-of-range values with error -222, Vrms on the second output at start); the same code path as to the hardware.

Written from the manuals: Agilent 33500 Series Operating and Service Guide (2012), Agilent 33220A User's Guide, Rigol DG1000Z
Programming Guide (Oct. 2016), Rigol DG800 Programming Guide (Jul. 2018), Rigol DG1000 Programming Guide (Jan. 2014), Tektronix AFG3000
Series Reference Manual (077-0743), AFG31000 Series Programmer's Manual (077-1488-03, Nov. 2020), AFG1000 Series Programmer Manual
(077-1129-01), GW Instek AFG-2225 and AFG-2000 user manuals (remote interface chapters), Siglent SDG Programming Guide (2016) and SDG1000X
Plus Programming Guide (EN01A, 2024); model frequency limits not in those manuals from the makers' data sheets. Ideas from pylablib's
``devices.AWG`` (``generic.py``, ``specific.py``; Alexey Shkarin): one generic class with a table of differences per family, waiting with
``*OPC?`` after an amplitude on the GW Instek AFG-2225, the ``CH1:`` reply prefix of the old Rigol DG1000; no code taken. **Untested on
hardware.**
"""
import math
import re

from laborchestra import Device, action
from laborchestra.profiles import FunctionGenerator
from laborchestra.testing import FakeScpiServer
from laborchestra.transport import Scpi, Tcp, open_transport

FUNCTIONS = ("sine", "square", "ramp", "pulse", "noise", "dc", "arb")  # the profile's, in its order

# the instruments' names for their functions (replies of every family): everything else is "arb"
_READ_FUNCTION = {"SIN": "sine", "SINE": "sine", "SINUSOID": "sine", "SQU": "square", "SQUARE": "square", "RAMP": "ramp", "TRI": "ramp",
                  "TRIANGLE": "ramp", "PULS": "pulse", "PULSE": "pulse", "NOIS": "noise", "NOISE": "noise", "PRN": "noise", "PRNOISE": "noise",
                  "DC": "dc"}


def _text(reply: str) -> str:
    """A reply without quotes, the ``>`` prompt GW Instek's manual shows, and the ``CH1:`` prefix of the old Rigol DG1000."""
    return re.sub(r"^\s*>?\s*(CH\d\s*:)?\s*", "", reply.strip().strip('"'), flags=re.I).strip().strip('"')


def _number(reply: str) -> float:
    """The first number of a reply (``+1.000000E+03``, ``CH2:1.0e-06``, ``100HZ``, ``2V``)."""
    m = re.search(r"[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?", _text(reply))
    if not m:
        raise ValueError(f"the generator answered {reply!r}, which is not a number")
    return float(m.group(0))


def _load(reply: str) -> float | None:
    """Ohms, or None for high impedance (``INF``, ``Infinity``, ``HZ``, ``9.9E+37``)."""
    word = _text(reply).upper()
    if word.startswith(("INF", "HZ")):
        return None
    if word.startswith("DEF"):
        return 50.0
    ohms = _number(word)
    return None if ohms >= 1e30 else ohms


def _on(reply: str) -> bool:
    word = _text(reply).upper()
    if word in ("1", "ON"):
        return True
    if word in ("0", "OFF"):
        return False
    raise ValueError(f"the generator answered {reply!r} for its output, which is neither on nor off")


def _num(value: float) -> str:
    return f"{value:.10g}"


def _si(value: float, unit: str) -> str:
    """For messages: 30 MHz, 1 mVpp, -0.5 V."""
    if value == 0 or unit in ("%", "deg") or not math.isfinite(value):
        return f"{value:g} {unit}"
    exponent = max(-12, min(9, 3 * math.floor(math.log10(abs(value)) / 3)))
    prefix = {-12: "p", -9: "n", -6: "µ", -3: "m", 0: "", 3: "k", 6: "M", 9: "G"}[exponent]
    return f"{value / 10 ** exponent:.6g} {prefix}{unit}"


class Family:
    """What differs between makes. ``read`` and ``send`` talk to ``io`` (an ``Scpi``: ``write(cmd, wait=False)``, ``query(cmd)``) for output
    ``n`` (1 or 2, as on the front panel)."""

    key = ""
    words: dict = {}  # function -> what is sent; also the functions the family offers
    f_min = 1e-6  # Hz
    load_range: tuple | None = (1.0, 10_000.0)  # ohms that may be set besides high impedance; None: no load setting
    phase_range: tuple | None = (-360.0, 360.0)  # degrees; None: no phase setting
    phase_not_for: frozenset = frozenset()  # functions whose phase cannot be read or set
    has_error_queue = True  # SYST:ERR?
    default_channels = 1
    models: dict = {}  # model -> (outputs, sine frequency max in Hz, (amplitude min, max) in Vpp into 50 ohm, or None)

    def limits(self, model: str) -> tuple:
        """(outputs, frequency max or None, amplitude range into 50 ohm or None) for a model."""
        return self.models.get(model.upper().replace(" ", ""), (self.default_channels, None, None))

    def setup(self, io) -> None:
        """Settings of the display that make the replies what this driver expects (units); called once after connecting."""

    def read(self, io, n: int) -> dict:
        raise NotImplementedError

    def send(self, io, n: int, what: str, value, function: str) -> None:
        raise NotImplementedError

    def phase_to_range(self, degrees: float) -> float:
        """The same phase within the family's range (-90 is 270 on a generator that takes 0 to 360)."""
        low, high = self.phase_range
        if low <= degrees <= high:
            return degrees
        if low >= 0:
            return degrees % 360.0
        return (degrees + 180.0) % 360.0 - 180.0


class ScpiFamily(Family):
    """A family with one SCPI command per setting. ``cmd`` holds templates: ``{n}`` is the output number, ``{ch}`` is ``""`` for output 1
    and ``":CH2"`` for output 2 (the old Rigol DG1000). The query is the command with ``?``, a setting the command, a space and the value."""

    cmd: dict = {}  # function, frequency, amplitude, offset, unit, phase, square_duty, pulse_duty, output, load
    amplitude_suffix = ""  # sent after the number where the unit cannot be set (Tektronix AFG1000: "VPP")
    phase_scale = 1.0  # degrees per unit of the instrument (Tektronix: radians)
    high_impedance = "INF"
    fifty_ohm = None  # a word for 50 ohm where only 50 ohm or high impedance exist (GW Instek: "DEF")
    wait_after: frozenset = frozenset()  # settings confirmed with *OPC? before the next command

    def c(self, key: str, n: int) -> str | None:
        template = self.cmd.get(key)
        return template.format(n=n, ch="" if n == 1 else f":CH{n}") if template else None

    def duty_key(self, function: str) -> str | None:
        if function == "pulse":
            return "pulse_duty" if self.cmd.get("pulse_duty") else None
        return "square_duty" if self.cmd.get("square_duty") else ("pulse_duty" if self.cmd.get("pulse_duty") else None)

    def read(self, io, n):
        out = {}
        unit = self.c("unit", n)
        if unit:  # the front panel may have chosen Vrms or dBm: the profile's amplitude is Vpp
            shown = _text(io.query(unit + "?")).upper()
            if not shown.startswith("VPP"):
                io.write(unit + " VPP")
                shown = _text(io.query(unit + "?")).upper()
                if not shown.startswith("VPP"):
                    raise ValueError(f"the amplitude unit of output {n} is {shown} and the generator does not take VPP: set Vpp at its front panel")
        raw = _text(io.query(self.c("function", n) + "?"))
        function = _READ_FUNCTION.get(raw.split(",")[0].strip().upper(), "arb")
        out.update(function=function, waveform=raw)
        out["frequency"] = _number(io.query(self.c("frequency", n) + "?"))
        out["amplitude"] = _number(io.query(self.c("amplitude", n) + "?"))
        out["offset"] = _number(io.query(self.c("offset", n) + "?"))
        if self.c("phase", n) and function not in self.phase_not_for:
            out["phase"] = _number(io.query(self.c("phase", n) + "?")) * self.phase_scale
        duty = self.duty_key(function)
        if duty:
            out["duty_cycle"] = _number(io.query(self.c(duty, n) + "?"))
        out["is_on"] = _on(io.query(self.c("output", n) + "?"))
        if self.c("load", n):
            out["load"] = _load(io.query(self.c("load", n) + "?"))
        return out

    def send(self, io, n, what, value, function):
        if what == "function":
            command = f"{self.c('function', n)} {self.words[value]}"
        elif what == "amplitude":
            command = f"{self.c('amplitude', n)} {_num(value)}{self.amplitude_suffix}"
        elif what in ("frequency", "offset"):
            command = f"{self.c(what, n)} {_num(value)}"
        elif what == "phase":
            command = f"{self.c('phase', n)} {_num(value / self.phase_scale)}"
        elif what == "duty_cycle":
            command = f"{self.c(self.duty_key(function), n)} {_num(value)}"
        elif what == "is_on":
            command = f"{self.c('output', n)} {'ON' if value else 'OFF'}"
        elif what == "load":
            word = self.high_impedance if value is None else (self.fifty_ohm or _num(value))
            command = f"{self.c('load', n)} {word}"
        else:
            raise ValueError(f"unknown setting {what}")
        io.write(command, wait=what in self.wait_after)


class Keysight33500(ScpiFamily):
    key = "keysight_33500"
    words = {"sine": "SIN", "square": "SQU", "ramp": "RAMP", "pulse": "PULS", "noise": "NOIS", "dc": "DC", "arb": "ARB"}
    cmd = {"function": "SOUR{n}:FUNC", "frequency": "SOUR{n}:FREQ", "amplitude": "SOUR{n}:VOLT", "offset": "SOUR{n}:VOLT:OFFS",
           "unit": "SOUR{n}:VOLT:UNIT", "phase": "SOUR{n}:PHAS", "square_duty": "SOUR{n}:FUNC:SQU:DCYC", "pulse_duty": "SOUR{n}:FUNC:PULS:DCYC",
           "output": "OUTP{n}", "load": "OUTP{n}:LOAD"}
    # an even model number has two outputs; the guide: 1 mVpp to 10 Vpp into 50 ohm, twice that into an open circuit
    models = {**{f"335{m}B": (2 - int(m) % 2, 20e6, (1e-3, 10.0)) for m in ("09", "10", "11", "12")},
              **{f"335{m}B": (2 - int(m) % 2, 30e6, (1e-3, 10.0)) for m in ("19", "20", "21", "22")},
              **{f"335{m}A": (2 - int(m) % 2, 30e6, (1e-3, 10.0)) for m in ("21", "22")},
              **{f"336{m}A": (2 - int(m) % 2, 80e6, (1e-3, 10.0)) for m in ("11", "12")},
              **{f"336{m}A": (2 - int(m) % 2, 120e6, (1e-3, 10.0)) for m in ("21", "22")}}

    def setup(self, io):
        io.write("UNIT:ANGL DEG")  # the phase in degrees (the angle unit is shared by both outputs)


class Keysight33200(Keysight33500):
    key = "keysight_33200"
    words = {"sine": "SIN", "square": "SQU", "ramp": "RAMP", "pulse": "PULS", "noise": "NOIS", "dc": "DC", "arb": "USER"}
    cmd = {"function": "FUNC", "frequency": "FREQ", "amplitude": "VOLT", "offset": "VOLT:OFFS", "unit": "VOLT:UNIT", "phase": "PHAS",
           "square_duty": "FUNC:SQU:DCYC", "pulse_duty": "FUNC:PULS:DCYC", "output": "OUTP", "load": "OUTP:LOAD"}
    # 33220A from its guide (10 mVpp to 10 Vpp into 50 ohm); the 33210A and 33250A from their data sheets, amplitudes not checked
    models = {"33210A": (1, 10e6, None), "33220A": (1, 20e6, (10e-3, 10.0)), "33250A": (1, 80e6, None)}


class RigolDG1000Z(ScpiFamily):
    key = "rigol_dg1000z"
    words = {"sine": "SIN", "square": "SQU", "ramp": "RAMP", "pulse": "PULS", "noise": "NOIS", "dc": "DC", "arb": "USER"}
    cmd = {"function": ":SOUR{n}:FUNC", "frequency": ":SOUR{n}:FREQ", "amplitude": ":SOUR{n}:VOLT", "offset": ":SOUR{n}:VOLT:OFFS",
           "unit": ":SOUR{n}:VOLT:UNIT", "phase": ":SOUR{n}:PHAS", "square_duty": ":SOUR{n}:FUNC:SQU:DCYC",
           "pulse_duty": ":SOUR{n}:FUNC:PULS:DCYC", "output": ":OUTP{n}", "load": ":OUTP{n}:LOAD"}
    phase_range = (0.0, 360.0)
    default_channels = 2
    # the programming guides' tables (DG1000Z, DG800); the DG900 from its data sheet. Amplitude limits are not in the guides.
    models = {"DG1022Z": (2, 25e6, None), "DG1032Z": (2, 30e6, None), "DG1062Z": (2, 60e6, None),
              "DG811": (1, 10e6, None), "DG812": (2, 10e6, None), "DG821": (1, 25e6, None), "DG822": (2, 25e6, None),
              "DG831": (1, 35e6, None), "DG832": (2, 35e6, None), "DG952": (2, 50e6, None), "DG972": (2, 70e6, None), "DG992": (2, 100e6, None)}

    def limits(self, model):
        return super().limits(re.sub(r"PRO$", "", model.upper().replace(" ", "")))


class RigolDG1000(ScpiFamily):
    key = "rigol_dg1000"
    words = {"sine": "SIN", "square": "SQU", "ramp": "RAMP", "pulse": "PULS", "noise": "NOIS", "dc": "DC", "arb": "USER"}
    # output 2 is a suffix (FREQ:CH2), replies of output 2 start with CH2: (and FUNC? of output 1 with CH1:); the guide: FUNC? says ARB
    # after FUNC DC, so dc reads back as arb
    cmd = {"function": "FUNC{ch}", "frequency": "FREQ{ch}", "amplitude": "VOLT{ch}", "offset": "VOLT:OFFS{ch}", "unit": "VOLT:UNIT{ch}",
           "phase": "PHAS{ch}", "square_duty": "FUNC:SQU:DCYC{ch}", "pulse_duty": "PULS:DCYC{ch}", "output": "OUTP{ch}", "load": "OUTP:LOAD{ch}"}
    phase_range = (-180.0, 180.0)
    default_channels = 2
    models = {"DG1022": (2, None, None), "DG1022A": (2, None, None), "DG1022U": (2, None, None)}  # limits differ per output: left to the instrument


class TektronixAFG3000(ScpiFamily):
    key = "tektronix_afg3000"
    words = {"sine": "SIN", "square": "SQU", "ramp": "RAMP", "pulse": "PULS", "noise": "PRN", "dc": "DC", "arb": "EMEM"}
    cmd = {"function": "SOUR{n}:FUNC", "frequency": "SOUR{n}:FREQ", "amplitude": "SOUR{n}:VOLT", "offset": "SOUR{n}:VOLT:OFFS",
           "unit": "SOUR{n}:VOLT:UNIT", "phase": "SOUR{n}:PHAS", "pulse_duty": "SOUR{n}:PULS:DCYC", "output": "OUTP{n}:STAT",
           "load": "OUTP{n}:IMP"}
    phase_scale = 180.0 / math.pi  # the query returns radians, a number without unit is taken as radians
    phase_range = (-180.0, 180.0)
    phase_not_for = frozenset({"dc", "noise", "pulse"})  # "supported when you select a waveform other than DC, Noise, and Pulse"
    # AFG31000 from its programmer's manual; AFG3000 from the data sheets; the last digit is the number of outputs
    models = {**{f"AFG310{m}{c}": (c, f, None) for m, f in (("2", 25e6), ("5", 50e6)) for c in (1, 2)},
              **{f"AFG311{m}{c}": (c, f, None) for m, f in (("0", 100e6), ("5", 150e6)) for c in (1, 2)},
              **{f"AFG3125{c}": (c, 250e6, None) for c in (1, 2)},
              **{f"AFG30{m}{c}{s}": (c, f, None) for m, f in (("1", 10e6), ("2", 25e6), ("5", 50e6)) for c in (1, 2) for s in ("", "B", "C")},
              **{f"AFG3{m}{c}{s}": (c, f, None) for m, f in (("10", 100e6), ("25", 240e6)) for c in (1, 2) for s in ("", "C")}}


class TektronixAFG1000(TektronixAFG3000):
    key = "tektronix_afg1000"
    # its manual has no VOLT:UNIT ("set the units of output amplitude by using the bezel menu"): the amplitude is sent with VPP
    words = {"sine": "SIN", "square": "SQU", "ramp": "RAMP", "pulse": "PULS", "noise": "PRN", "dc": "DC", "arb": "EMEM"}
    cmd = {k: v for k, v in TektronixAFG3000.cmd.items() if k != "unit"}
    amplitude_suffix = "VPP"
    phase_not_for = frozenset({"dc", "noise"})
    default_channels = 2
    models = {"AFG1022": (2, 25e6, None), "AFG1062": (2, 60e6, None)}


class GwInstekAFG2225(ScpiFamily):
    key = "gw_instek_afg2225"
    words = {"sine": "SIN", "square": "SQU", "ramp": "RAMP", "pulse": "PULS", "noise": "NOIS", "arb": "USER"}  # no DC
    cmd = {"function": "SOUR{n}:FUNC", "frequency": "SOUR{n}:FREQ", "amplitude": "SOUR{n}:AMP", "offset": "SOUR{n}:DCO",
           "unit": "SOUR{n}:VOLT:UNIT", "phase": "SOUR{n}:PHAS", "square_duty": "SOUR{n}:SQU:DCYC", "output": "OUTP{n}", "load": "OUTP{n}:LOAD"}
    load_range = (50.0, 50.0)  # DEFault (50 ohm) or INFinity only
    fifty_ohm = "DEF"
    phase_range = (-180.0, 180.0)
    wait_after = frozenset({"amplitude", "offset"})  # as pylablib does for this model
    default_channels = 2
    models = {"AFG-2225": (2, 25e6, (1e-3, 10.0))}


class GwInstekAFG2000(GwInstekAFG2225):
    key = "gw_instek_afg2000"
    words = {"sine": "SIN", "square": "SQU", "ramp": "RAMP", "noise": "NOIS", "arb": "USER"}  # no pulse, no DC
    cmd = {"function": "SOUR1:FUNC", "frequency": "SOUR1:FREQ", "amplitude": "SOUR1:AMPL", "offset": "SOUR1:DCO", "unit": "SOUR1:VOLT:UNIT",
           "square_duty": "SOUR1:SQU:DCYC", "output": "OUTP"}  # no load and no phase in its manual
    load_range = None
    phase_range = None
    has_error_queue = False  # its command list has *IDN?, *RST and *CLS only
    wait_after = frozenset()
    f_min = 0.1
    default_channels = 1
    # its manual: 1 mVpp to 10 Vpp into 50 ohm up to 20 MHz (5 Vpp above)
    models = {f"AFG-2{s}{m}": (1, f, (1e-3, 10.0)) for s in ("0", "1") for m, f in (("05", 5e6), ("12", 12e6), ("25", 25e6))}


class SiglentSDG(Family):
    """Siglent's own syntax: ``C1:BSWV WVTP,SINE``, ``C1:BSWV FRQ,1000``, ``C1:OUTP ON``, ``C1:OUTP LOAD,50``; the reply to ``C1:BSWV?`` has
    every parameter of the waveform with its unit (``FRQ,100HZ,AMP,2V``), PHSE only where it applies, DUTY only for a square or pulse."""

    key = "siglent_sdg"
    words = {"sine": "SINE", "square": "SQUARE", "ramp": "RAMP", "pulse": "PULSE", "noise": "NOISE", "dc": "DC", "arb": "ARB"}
    load_range = (50.0, 100_000.0)
    phase_range = (0.0, 360.0)
    phase_not_for = frozenset({"noise", "pulse", "dc"})
    has_error_queue = False  # the programming guides list no SYST:ERR? and no CMR for the X series: the read-back tells
    default_channels = 2
    models = {"SDG1032X": (2, 30e6, None), "SDG1062X": (2, 60e6, None), "SDG2042X": (2, 40e6, None), "SDG2082X": (2, 80e6, None),
              "SDG2122X": (2, 120e6, None), "SDG6022X": (2, 200e6, None), "SDG6032X": (2, 350e6, None), "SDG6052X": (2, 500e6, None)}

    def limits(self, model):
        return super().limits(re.sub(r"(PLUS|-E)$", "", model.upper().replace(" ", "")))

    def read(self, io, n):
        reply = io.query(f"C{n}:BSWV?")
        start = reply.upper().find("WVTP")
        if start < 0:
            raise ValueError(f"C{n}:BSWV? answered {reply!r}, which has no waveform type")
        parts = [p.strip() for p in reply[start:].split(",")]
        values = {parts[i].upper(): parts[i + 1] for i in range(0, len(parts) - 1, 2)}
        raw = values["WVTP"].upper()
        function = _READ_FUNCTION.get(raw, "arb")
        out = {"function": function, "waveform": raw}
        for key, field in (("FRQ", "frequency"), ("AMP", "amplitude"), ("OFST", "offset"), ("PHSE", "phase"), ("DUTY", "duty_cycle")):
            if key in values:  # noise and DC have no frequency, amplitude or phase: those keep what they were
                out[field] = _number(values[key])
        state = io.query(f"C{n}:OUTP?")
        m = re.search(r"OUTP\s+(.*)", state, re.I)
        words = [w.strip().upper() for w in (m.group(1) if m else state).split(",")]
        out["is_on"] = _on(words[0])
        if "LOAD" in words[:-1]:
            out["load"] = _load(words[words.index("LOAD") + 1])
        return out

    def send(self, io, n, what, value, function):
        if what == "is_on":
            io.write(f"C{n}:OUTP {'ON' if value else 'OFF'}")
        elif what == "load":
            io.write(f"C{n}:OUTP LOAD,{'HZ' if value is None else _num(value)}")
        else:
            key = {"function": "WVTP", "frequency": "FRQ", "amplitude": "AMP", "offset": "OFST", "phase": "PHSE", "duty_cycle": "DUTY"}[what]
            io.write(f"C{n}:BSWV {key},{self.words[value] if what == 'function' else _num(value)}")


FAMILIES = {f.key: f for f in (Keysight33500(), Keysight33200(), RigolDG1000Z(), RigolDG1000(), TektronixAFG3000(), TektronixAFG1000(),
                               GwInstekAFG2225(), GwInstekAFG2000(), SiglentSDG())}


def family_of(idn: str) -> str | None:
    """The family of an instrument from its ``*IDN?`` (maker, model, serial number, firmware), or None."""
    model = (idn.split(",") + [""])[1].strip().upper()
    rules = ((r"33[56]\d\d[AB]", "keysight_33500"), (r"33(210|220|250)A", "keysight_33200"), (r"DG1\d{3}Z|DG[89]\d\d(\s*PRO)?", "rigol_dg1000z"),
             (r"DG1022[AU]?", "rigol_dg1000"), (r"AFG31\d{3}|AFG3\d{3}[BC]?", "tektronix_afg3000"), (r"AFG1\d{3}", "tektronix_afg1000"),
             (r"AFG-2225", "gw_instek_afg2225"), (r"AFG-2[01]\d\d", "gw_instek_afg2000"), (r"SDG\d{4}X.*", "siglent_sdg"))
    for pattern, key in rules:
        if re.fullmatch(pattern, model):
            return key
    return None


class _SimulatedKeysight:
    """A Keysight 33522B (two outputs) on a real socket, answering the commands of its guide: values out of range are clipped and give
    error -222, a changed load rescales amplitude and offset, the amplitude is in the unit set with VOLT:UNIT (Vrms = Vpp / 2.828)."""

    IDN = "Keysight Technologies,33522B,MY00000001,4.00-1.19-2.00-58-00"

    def __init__(self):
        self.outputs = {n: {"function": "SIN", "frequency": 1e3, "amplitude": 0.1, "offset": 0.0, "phase": 0.0, "square_duty": 50.0,
                            "pulse_duty": 10.0, "on": False, "load": 50.0, "unit": "VPP"} for n in (1, 2)}
        self.outputs[2]["unit"] = "VRMS"  # as somebody left it at the front panel
        self.angle = "RAD"
        self.server = FakeScpiServer(self.handle, idn=self.IDN)

    @staticmethod
    def _scale(load):  # what the output shows relative to 50 ohm: 2 R / (R + 50), 2 for high impedance
        return 2.0 if load is None else 2 * load / (load + 50)

    def _clip(self, value, low, high):
        if value < low or value > high:
            self.server.push_error(-222, f"Data out of range;value clipped to {'lower' if value < low else 'upper'} limit")
        return min(max(value, low), high)

    def handle(self, command):
        c = command.strip()
        if m := re.fullmatch(r"UNIT:ANGL(?:E)?(\?|\s+(\w+))", c, re.I):
            if m.group(1) == "?":
                return self.angle
            self.angle = m.group(2).upper()[:3]
            return None
        if m := re.fullmatch(r"OUTP([12])(:LOAD)?(\?|\s+(\S+))", c, re.I):
            out, is_load, value = self.outputs[int(m.group(1))], m.group(2), m.group(4)
            if not is_load:
                if value is None:
                    return "1" if out["on"] else "0"
                out["on"] = value.upper() in ("ON", "1")
                return None
            if value is None:
                return "9.9E+37" if out["load"] is None else f"{out['load']:+.15E}"
            new = None if value.upper().startswith("INF") else self._clip(float(value), 1.0, 10_000.0)
            ratio = self._scale(new) / self._scale(out["load"])
            out["load"], out["amplitude"], out["offset"] = new, out["amplitude"] * ratio, out["offset"] * ratio
            return None
        m = re.fullmatch(r"SOUR([12]):(FUNC:SQU:DCYC|FUNC:PULS:DCYC|FUNC|FREQ|VOLT:OFFS|VOLT:UNIT|VOLT|PHAS)(\?|\s+(\S+))", c, re.I)
        if not m:
            self.server.push_error(-113, "Undefined header")
            return None
        out, what, value = self.outputs[int(m.group(1))], m.group(2).upper(), m.group(4)
        key = {"FUNC:SQU:DCYC": "square_duty", "FUNC:PULS:DCYC": "pulse_duty", "FUNC": "function", "FREQ": "frequency",
               "VOLT:OFFS": "offset", "VOLT:UNIT": "unit", "VOLT": "amplitude", "PHAS": "phase"}[what]
        factor = 2 * math.sqrt(2) if out["unit"] == "VRMS" else 1.0  # Vpp per unit shown
        if value is None:
            if key in ("function", "unit"):
                return out[key]
            shown = out[key] / factor if key == "amplitude" else out[key]
            if key == "phase" and self.angle == "RAD":
                shown = math.radians(shown)
            return f"{shown:+.15E}"
        if key == "function":
            names = {"SIN": "SIN", "SQU": "SQU", "RAMP": "RAMP", "PULS": "PULS", "NOIS": "NOIS", "DC": "DC", "ARB": "ARB", "TRI": "TRI", "PRBS": "PRBS"}
            name = next((v for k, v in names.items() if value.upper().startswith(k)), None)
            if name is None:
                self.server.push_error(-224, "Illegal parameter value")
            else:
                out["function"] = name
            return None
        if key == "unit":
            out["unit"] = value.upper()
            return None
        number = float(value)
        scale = self._scale(out["load"])
        if key == "frequency":
            out[key] = self._clip(number, 1e-6, 30e6)
        elif key == "amplitude":
            out[key] = self._clip(number * factor, 1e-3 * scale, 10.0 * scale)
        elif key == "offset":
            limit = 5.0 * scale - out["amplitude"] / 2
            out[key] = self._clip(number, -limit, limit)
        elif key == "phase":
            out[key] = self._clip(math.degrees(number) if self.angle == "RAD" else number, -360.0, 360.0)
        else:
            out[key] = self._clip(number, 0.01, 99.99)
        return None


class ScpiFunctionGenerator(Device):
    profiles = [FunctionGenerator]

    host: str = ""  # network address of the generator
    tcp_port: int = 5025  # its socket port: 5025 for Keysight and Siglent, 5555 for Rigol; Tektronix: as set at the instrument
    resource: str = ""  # or a VISA address (USB-TMC, GPIB): USB0::0x0957::0x2C07::MY52800000::INSTR
    port: str = ""  # or a serial port (GW Instek: the virtual COM port of its USB connection)
    baudrate: int = 115200
    family: str = ""  # empty: from *IDN?; or one of keysight_33500, keysight_33200, rigol_dg1000z, rigol_dg1000, tektronix_afg3000,
    #                    tektronix_afg1000, gw_instek_afg2225, gw_instek_afg2000, siglent_sdg
    channel_count: int = 0  # 0: from the model; set it for a model the driver does not know
    simulate = False  # a simulated Keysight 33522B
    poll_s = 2.0  # how often the instrument is read back
    timeout_s = 2.0
    option_choices = {"port": "serial_ports", "family": "families"}

    state = {"simulated": False, "identity": None, "family": None, "model": None, "channels": []}

    _fake = None  # the simulated instrument, kept across restarts of the device in the same worker

    @staticmethod
    def families():
        return [("", "From *IDN? (automatic)")] + [(key, key) for key in FAMILIES]

    def connect(self):
        self.state["simulated"] = self.simulate
        if self.simulate:
            if ScpiFunctionGenerator._fake is None:
                ScpiFunctionGenerator._fake = _SimulatedKeysight()
            fake = ScpiFunctionGenerator._fake.server
            transport = Tcp(fake.host, fake.port, timeout=self.timeout_s)
        else:
            if not (self.host or self.resource or self.port):
                raise ValueError("Set the option 'host' (network), 'resource' (VISA) or 'port' (serial) of the generator, or 'simulate' to run "
                                 "without hardware")
            transport = open_transport(host=self.host, tcp_port=self.tcp_port, resource=self.resource, port=self.port, baudrate=self.baudrate,
                                       timeout=self.timeout_s, min_interval=0.01)  # pylablib waits 10 ms between writes too
        self._scpi = Scpi(transport)
        self._scpi.open()
        identity = self._scpi.idn().strip()
        key = self.family or family_of(identity)
        if key not in FAMILIES:
            said = f"The option family is {self.family!r}" if self.family else f"The generator says it is {identity!r}, which this driver does not know"
            raise ValueError(said + f": set the option 'family' to one of {', '.join(FAMILIES)} if it speaks the commands of one of them")
        self._family = FAMILIES[key]
        model = (identity.split(",") + [""])[1].strip()
        outputs, self._f_max, self._amplitude_50 = self._family.limits(model)
        count = self.channel_count or outputs
        self.state.update(identity=identity, family=key, model=model)
        if len(self.state["channels"]) != count:
            self.state["channels"] = [{"function": "sine", "frequency": 0.0, "amplitude": 0.0, "offset": 0.0, "is_on": False} for _ in range(count)]
        self._failing = [None] * count
        with self.lock:
            self._family.setup(self._scpi)
        self._read_all()

    def run(self):
        while self.running:
            if self.sleep(self.poll_s):
                break
            self._read_all()  # a lost connection raises here: the device goes offline and comes back by itself

    def close(self):
        scpi = getattr(self, "_scpi", None)
        if scpi:
            scpi.close()
        if ScpiFunctionGenerator._fake is not None and not self.running:
            ScpiFunctionGenerator._fake.server.stop()
            ScpiFunctionGenerator._fake = None

    # --- reading ----------------------------------------------------------------------------------------------------------
    def _read_all(self):
        for channel in range(len(self.state["channels"])):
            try:
                self._read_channel(channel)
            except ValueError as e:  # a reply that makes no sense: this output, not the connection (timeouts and lost links go on up)
                if self._failing[channel] != str(e):
                    self.log.warning("Could not read output %d: %s", channel + 1, e)
                self._failing[channel] = str(e)
                self.state["channels"][channel]["status"] = f"error: {e}"

    def _read_channel(self, channel: int):
        family = self._family
        with self.lock:
            values = family.read(self._scpi, channel + 1)
        c = self.state["channels"][channel]
        c.update(values)
        c["functions"] = list(family.words)
        c["frequency_min"] = family.f_min
        if self._f_max:
            c["frequency_max"] = self._f_max
        if self._amplitude_50:  # the manuals give the range into 50 ohm; the output shows 2 R / (R + 50) times it into R
            load = c.get("load", 50.0)
            scale = 2.0 if load is None else 2 * load / (load + 50)
            c["amplitude_min"], c["amplitude_max"] = self._amplitude_50[0] * scale, self._amplitude_50[1] * scale
        if self._failing[channel]:
            self.log.info("Output %d can be read again", channel + 1)
            self._failing[channel] = None
        c["status"] = "ok"

    # --- setting ----------------------------------------------------------------------------------------------------------
    def _check(self, channel: int):
        count = len(self.state["channels"])
        if not isinstance(channel, int) or not 0 <= channel < count:
            raise ValueError(f"There is no channel {channel!r}: this generator has the channels 0 to {count - 1} (CH1 is channel 0)")
        return self.state["channels"][channel]

    def _set(self, channel: int, what: str, value, label: str, unit: str = ""):
        c = self._check(channel)
        shown = _si(value, unit) if isinstance(value, float) else str(value)
        with self.lock:
            if self._family.has_error_queue:
                self._scpi.clear()  # an older error (from the front panel) is not blamed on this setting
            self._family.send(self._scpi, channel + 1, what, value, c["function"])
            refused = self._scpi.errors() if self._family.has_error_queue else []
            self._read_channel(channel)
        got = self.state["channels"][channel].get(what)
        if refused:
            raise ValueError(f"The generator refused {label} {shown} on channel {channel}: {'; '.join(refused)}"
                             + (f" (it is at {_si(got, unit)} now)" if isinstance(got, float) else ""))
        if not _agrees(what, value, got):
            now = _si(got, unit) if isinstance(got, float) else repr(got)
            raise ValueError(f"The generator did not take {label} {shown} on channel {channel}: it is at {now}"
                             + (f" (with the function {c['function']} it may not use it)" if what not in ("load", "is_on") else ""))

    @action
    def set_function(self, channel: int, function: str):
        """sine, square, ramp, pulse, noise, dc or arb (the waveform stored in the instrument); one of the channel's ``functions``."""
        self._check(channel)
        if function not in self._family.words:
            raise ValueError(f"Function {function!r} is not one of this generator's: {', '.join(self._family.words)}")
        self._set(channel, "function", function, "the function")

    @action
    def set_frequency(self, channel: int, frequency: float):
        """Hz."""
        c = self._check(channel)
        low, high = c.get("frequency_min", 0.0), c.get("frequency_max", math.inf)
        if not frequency > 0 or not low <= frequency <= high:
            raise ValueError(f"Frequency {_si(frequency, 'Hz')} is outside {_si(low, 'Hz')} to {_si(high, 'Hz')}" if high < math.inf else
                             f"Frequency {_si(frequency, 'Hz')} is below {_si(low, 'Hz')}")
        self._set(channel, "frequency", float(frequency), "the frequency", "Hz")

    @action
    def set_amplitude(self, channel: int, amplitude: float):
        """Volts peak to peak, into the load the output is set for (``load``)."""
        c = self._check(channel)
        low, high = c.get("amplitude_min", 0.0), c.get("amplitude_max", math.inf)
        if not amplitude > 0 or not low <= amplitude <= high:
            raise ValueError(f"Amplitude {_si(amplitude, 'Vpp')} is outside {_si(low, 'Vpp')} to {_si(high, 'Vpp')} (into {_load_text(c.get('load', 50.0))})"
                             if high < math.inf else f"Amplitude {_si(amplitude, 'Vpp')} must be positive")
        self._set(channel, "amplitude", float(amplitude), "the amplitude", "Vpp")

    @action
    def set_offset(self, channel: int, offset: float):
        """Volts."""
        self._set(channel, "offset", float(offset), "the offset", "V")

    @action
    def set_on(self, channel: int, is_on: bool):
        """Switches the output on or off."""
        self._set(channel, "is_on", bool(is_on), "switching on" if is_on else "switching off")

    @action
    def set_phase(self, channel: int, phase: float):
        """Degrees (-90 and 270 are the same)."""
        c = self._check(channel)
        if self._family.phase_range is None:
            raise ValueError("This generator has no phase setting")
        if c["function"] in self._family.phase_not_for:
            raise ValueError(f"This generator has no phase for the function {c['function']}")
        self._set(channel, "phase", self._family.phase_to_range(float(phase)), "the phase", "deg")

    @action
    def set_duty_cycle(self, channel: int, duty_cycle: float):
        """Percent: of the pulse while the function is pulse, else of the square (Tektronix: always the pulse's)."""
        c = self._check(channel)
        if not 0 < duty_cycle < 100:
            raise ValueError(f"Duty cycle {duty_cycle:g} % is outside 0 to 100 %")
        family = self._family
        if isinstance(family, ScpiFamily) and family.duty_key(c["function"]) is None:
            raise ValueError(f"This generator has no duty cycle for the function {c['function']}")
        self._set(channel, "duty_cycle", float(duty_cycle), "the duty cycle", "%")

    @action
    def set_load(self, channel: int, load: float | None):
        """The load the output is set for, in ohms (50); None: high impedance. The amplitude the instrument shows follows it."""
        self._check(channel)
        limits = self._family.load_range
        if limits is None:
            raise ValueError("This generator has no load setting")
        if load is not None and not limits[0] <= load <= limits[1]:
            raise ValueError(f"Load {load:g} ohm: this generator takes {limits[0]:g} ohm or high impedance (None)" if limits[0] == limits[1]
                             else f"Load {load:g} ohm is outside {limits[0]:g} to {limits[1]:g} ohm (None: high impedance)")
        self._set(channel, "load", None if load is None else float(load), "the load", "ohm")

    @action
    def simulate_connection_loss(self, seconds: float = 3.0):
        """Only when simulating: the simulated instrument drops the connection and refuses new ones for a while."""
        if not self.simulate:
            raise ValueError("Only available with simulate = True")
        ScpiFunctionGenerator._fake.server.refuse_for(seconds)
        ScpiFunctionGenerator._fake.server.drop()


def _load_text(load):
    return "high impedance" if load is None else f"{load:g} ohm"


def _agrees(what: str, asked, got) -> bool:
    """Whether the read-back is what was asked for, within the instrument's resolution (four to seven digits)."""
    if what in ("function",):
        return True  # a refused function is in the error queue; the old Rigol DG1000 reads DC back as ARB
    if what in ("is_on", "load"):
        return asked == got or (asked is not None and got is not None and abs(asked - got) <= 1e-3 * abs(asked))
    if not isinstance(got, float):
        return False
    difference = abs(got - asked)
    if what == "phase":
        difference = abs((got - asked + 180.0) % 360.0 - 180.0)
    floor = {"frequency": 1e-6, "amplitude": 1e-3, "offset": 1e-3, "phase": 0.1, "duty_cycle": 0.01}[what]
    return difference <= max(1e-3 * abs(asked), floor)
