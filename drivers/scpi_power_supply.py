# /// script
# requires-python = ">=3.11"
# dependencies = ["pyserial"]
# ///
# title: SCPI DC power supply
# category: power
"""Rigol DP800, Keysight E3631A and E36xxx, R&S HMC804x and NGE100, Siglent SPD3303X, Aim-TTi CPX, QL and MX; network, USB or serial.

Bench DC power supplies that are programmed with SCPI or a SCPI-like language, one driver for the common makes. The family is
taken from the instrument's `*IDN?` (the option `family` forces one):

| family | models | how a channel is chosen | output | protection, mode |
|---|---|---|---|---|
| `rigol_dp800` | DP811(A), DP821(A), DP831(A), DP832(A) | argument `CH1` (`:OUTP CH1,ON`), `:SOUR1:VOLT` | per channel | OVP and OCP trip (`:OUTP:OVP:QUES?`), `:OUTP:MODE?` |
| `rigol_dp1116a` | DP1116A | one output | `OUTP ON` | OVP (no trip query), no mode query |
| `keysight_e3631a` | E3631A (and an E36300 in E3631A persona) | `INST:NSEL 1` | **all three together** | none; mode from `STAT:QUES:INST:ISUM<n>:COND?` |
| `keysight_e36300` | E36311A, E36312A, E36313A | channel list `(@1)` | per channel | OVP always on (level only), trips, ISUM mode |
| `keysight_e36100` | E36102A/B to E36106A/B | one output | `OUTP ON` | OVP, trips, mode from `STAT:OPER:COND?` |
| `rs_hmc804x` | R&S HMC8041, HMC8042, HMC8043 | `INST:NSEL 1` | channel and master switch | OVP, mode from `STAT:QUES:INST:ISUM<n>:COND?` |
| `rs_nge100` | R&S NGE102(B), NGE103(B) | `INST:NSEL 1` | channel and master switch | OVP, `OUTP:MODE?` |
| `siglent_spd3303x` | SPD3303X, SPD3303X-E (CH1, CH2; CH3 is set by its switch) | `CH1:VOLT` | `OUTP CH1,ON` | none; mode from `SYST:STAT?` |
| `aim_tti` | Aim-TTi CPX400SP/DP, QL355P/TP, QL564P/TP, MX100TP, MX180TP | `V1`, `I1`, `OP1` | per output | OVP, trips (`LSR1?`, latched until `clear_trip`); no mode query |

The limits of each channel (`voltage_max`, `current_max`) are the highest values the manual says the model takes; a value outside them
is refused with a ValueError before anything is sent. A negative output (DP831 CH3, E3631A -25 V) takes negative voltages and has a
`voltage_min` as well. A model the table does not know is an error unless the option `limits` gives them: `[[30, 3], [30, 3], [5, 3]]`
(voltage max, current max per channel; three numbers for a negative output: `[-25, 0, 1]`). Where the range is switched at the
instrument (DP811, DP1116A, the ranges of the Aim-TTi models), the DP811 and DP1116A are asked for it at every poll; the Aim-TTi limits
are those of its widest range, and the instrument refuses what the range set at it does not allow.

* **No restart switches an output on, and connect never switches one off either:** connecting only reads; the outputs stay as they are.
* Every `poll_seconds` the measured voltage and current, the set values, the output, the protection and the mode are read, so changes
  at the front panel show. `mode` is None while the output is off.
* After every setting the instrument's error queue is read (`SYST:ERR?`, Aim-TTi `EER?`); an error is a ValueError with its text.
* `clear_trip` switches the output off first and then clears the protection, so it never comes back on by itself (some families restore
  the output on a clear).
* The E3631A switches its three outputs together: `set_on` of any channel switches all of them, and every channel's `is_on` says so.
* HMC804x and NGE100: an output delivers only when its channel and the master switch are on. `set_on(channel, True)` switches the
  channel and the master on; channels that were armed but not delivering (master off) are disarmed first, so nothing else comes on.

Connection: `host` (raw socket; `tcp_port` 0 tries 5025, 5555 and 9221 in turn: Rigol answers on 5555, Aim-TTi on 9221, the others on
5025), a VISA `resource` (USB-TMC, `pip install pyvisa` and a VISA library), or a serial `port` (`baudrate`, `stopbits`: the E3631A wants
9600 baud and 2 stop bits, and DTR on; the driver sends it `SYST:REM` and gives it back with `SYST:LOC` at close). Lines end with LF;
replies with LF or CR LF.

`simulate = True` runs a fake Rigol DP832 on a real socket (the same code path as an instrument): each output drives a resistor
(10 ohm; `simulate_load` changes it), so an output goes into constant current when the load would draw more than the limit; the
over-voltage protection trips and switches the output off.

Written from the manufacturers' programming manuals: Rigol DP800 Programming Guide (PGH03105-1110, 2013) and DP800 User's Guide (2016),
DP1116A Programming Guide (2010); Agilent E3631A User's Guide (E3631-90002, 8th ed.), Keysight E36300 Programming Guide (E36311-90008,
ed. 3) and User's Guide (E36311-90001), E36100B Operating and Service Guide (E36100-90002, ed. 5); R&S HMC804x SCPI Programmers Manual
(v02), R&S NGE100B User Manual (5601.1343.02 v04); Siglent SPD3303X/X-E Quick Start (EN_02A, remote chapter); Aim-TTi CPX400D/DP (iss.
14), QL Series II (iss. 8), MX180T/TP (iss. 10), MX100T/TP (iss. 9) instruction manuals. Ideas for the DP1116A from pylablib's
`Rigol.power_supply` (Alexey Shkarin); no code taken. **Untested on hardware.** Not verified in a manual: Rigol's socket port 5555
(user reports), the DP1116A's port (it is meant for VISA), whether a DP800 or DP1116A answers with CR LF, the NGE's raw socket port 5025,
whether an E36311A in its own persona wants CH3 as a negative number (its two manuals disagree; the driver sends negative values), the
E36100A limits (the B manual: 3 % above the rating), whether a Siglent needs a pause between commands (the driver waits 50 ms)."""

import re
import threading

from laborchestra import Device, action
from laborchestra.profiles import PowerSupply
from laborchestra.testing import FakeScpiServer
from laborchestra.transport import ConnectionLost, Scpi, Serial, Tcp, TransportTimeout, Visa

_NUMBER = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
MODES = {"CV": "constant_voltage", "CC": "constant_current"}


def numbers(reply: str) -> list[float]:
    """The numbers in a reply, whatever surrounds them (`5.000V`, `V1 5.000`, `CH1:30V/3A,5.000,1.0000`)."""
    return [float(x) for x in _NUMBER.findall(reply)]


def number(reply: str) -> float:
    """The last number of a reply (the value; a prefix such as `V1 ` or `VP1 ` is skipped)."""
    found = numbers(reply)
    if not found:
        raise ValueError(f"Expected a number, the instrument answered {reply!r}")
    return found[-1]


def flag(reply: str) -> bool:
    word = reply.strip().upper()
    if word in ("1", "ON", "YES", "TRUE", "+1"):
        return True
    if word in ("0", "OFF", "NO", "FALSE", "+0"):
        return False
    raise ValueError(f"Expected on or off, the instrument answered {reply!r}")


def fmt(value: float) -> str:
    return f"{value:.6g}"


class Spec:
    """The limits of one channel: voltage from `vmin` to `vmax`, current up to `imax`, over-voltage protection from `ovp_min` to
    `ovp_max` (None: not known here, the instrument checks it)."""

    def __init__(self, vmax: float, imax: float, ovp: float | None = None, negative: bool = False):
        self.vmin, self.vmax = (-vmax, 0.0) if negative else (0.0, vmax)
        self.imax = imax
        self.ovp_min, self.ovp_max = ((-ovp, 0.0) if negative else (0.0, ovp)) if ovp is not None else (None, None)

    def __repr__(self):
        return f"Spec({self.vmin}..{self.vmax} V, {self.imax} A)"


def spec_from_option(entry) -> Spec:
    values = [float(v) for v in entry]
    if len(values) == 2:
        return Spec(values[0], values[1])
    if len(values) == 3:
        spec = Spec(values[2], values[2])
        spec.vmin, spec.vmax, spec.imax = values[0], values[1], values[2]
        return spec
    raise ValueError(f"An entry of 'limits' is [voltage_max, current_max] or [voltage_min, voltage_max, current_max], not {entry!r}")


class Family:
    """The commands of one family. The base speaks the common SCPI subset with a selected channel (`INST:NSEL n`); a family overrides what
    it says differently. Channels are numbered from 1 here, as on the front panel."""

    key = ""
    tcp_port = 5025
    min_interval = 0.0
    has_ovp = True  # the over-voltage protection can be set remotely
    ovp_can_switch_off = True
    has_trip = True
    has_mode = True
    global_output = False  # one switch for all outputs
    ranged = False  # the limits depend on a range set at the instrument: asked at every poll
    MODELS: dict[str, list[Spec]] = {}

    def __init__(self, scpi: Scpi, model: str, serial: bool = False):
        self.scpi, self.model, self.serial = scpi, model, serial
        self.count = 1

    def q(self, command: str) -> str:
        return self.scpi.query(command)

    def w(self, command: str) -> None:
        self.scpi.t.write(command)

    @classmethod
    def specs_for(cls, model: str) -> list[Spec] | None:
        keys = [k for k in cls.MODELS if model.upper().startswith(k)]
        return list(cls.MODELS[max(keys, key=len)]) if keys else None

    def specs(self) -> list[Spec] | None:
        """The limits of the channels; a ranged family asks the instrument."""
        return self.specs_for(self.model)

    def opened(self) -> None:
        """Called once the link is open (nothing is changed at the outputs)."""

    def closing(self) -> None:
        """Called before the link is closed."""

    def select(self, n: int) -> None:
        if self.count > 1:
            self.w(f"INST:NSEL {n}")

    def read(self, n: int) -> dict:
        self.select(n)
        values = {"target_voltage": number(self.q("VOLT?")), "current_limit": number(self.q("CURR?")),
                  "actual_voltage": number(self.q("MEAS:VOLT?")), "actual_current": number(self.q("MEAS:CURR?")), "is_on": self.is_on(n)}
        if self.has_ovp:
            values["over_voltage_limit"] = self.ovp(n)
        if self.has_trip:
            values["is_tripped"] = self.tripped(n)
        if self.has_mode:
            values["mode"] = self.mode(n)
        return values

    def is_on(self, n: int) -> bool:
        return flag(self.q("OUTP?"))

    def ovp(self, n: int) -> float | None:
        if not flag(self.q("VOLT:PROT:STAT?")):
            return None
        return number(self.q("VOLT:PROT:LEV?"))

    def tripped(self, n: int) -> bool:
        return flag(self.q("VOLT:PROT:TRIP?"))

    def mode(self, n: int) -> str | None:
        return None

    def set_voltage(self, n: int, volts: float) -> None:
        self.select(n)
        self.w(f"VOLT {fmt(volts)}")

    def set_current(self, n: int, amperes: float) -> None:
        self.select(n)
        self.w(f"CURR {fmt(amperes)}")

    def set_on(self, n: int, on: bool) -> None:
        self.select(n)
        self.w("OUTP ON" if on else "OUTP OFF")

    def set_ovp(self, n: int, volts: float | None) -> None:
        self.select(n)
        if volts is None:
            self.w("VOLT:PROT:STAT OFF")
        else:
            self.w(f"VOLT:PROT:LEV {fmt(volts)}")
            self.w("VOLT:PROT:STAT ON")

    def clear(self, n: int) -> None:
        self.select(n)
        self.w("VOLT:PROT:CLE")

    def errors(self) -> list[str]:
        """The instrument's error queue, emptied (`SYST:ERR?`; the code is the first number, also when a space follows it, as on the
        Siglent: `0 No Error`)."""
        found = []
        for _ in range(10):
            reply = self.q("SYST:ERR?").strip()
            m = re.match(r"[-+]?\d+", reply)
            if not m or int(m.group()) == 0:
                break
            found.append(reply)
        return found


def _isum_mode(value: float) -> str | None:
    """`STAT:QUES:INST:ISUM<n>:COND?` of Keysight: 2 = CV, 1 = CC, 0 = off or unregulated, 3 = hardware failure."""
    return {2: "constant_voltage", 1: "constant_current"}.get(int(value))


class RigolDp800(Family):
    """`:SOUR<n>:VOLT`, the channel as an argument (`:OUTP CH1,ON`), `:APPL? CH1` gives both set values in one reply. Limits: the
    Programming Guide's tables (the A models; the plain DP831 and DP832 are rated 30 V, the guide lists 32 V)."""

    key = "rigol_dp800"
    tcp_port = 5555  # not in Rigol's manuals (they show VISA); what users report
    MODELS = {
        "DP832": [Spec(32, 3.2, 33), Spec(32, 3.2, 33), Spec(5.3, 3.2, 5.5)],
        "DP831": [Spec(8.4, 5.3, 8.8), Spec(32, 2.1, 33), Spec(32, 2.1, 33, negative=True)],
        "DP821": [Spec(63, 1.05, 66), Spec(8.4, 10.5, 8.8)],
        "DP811": [Spec(21, 10.5, 22)],
    }

    @property
    def ranged(self):
        return self.model.upper().startswith("DP811")

    def specs(self):
        if self.ranged:  # :OUTP:RANG? says "20V/10A" or "40V/5A"
            return [Spec(42, 5.3, 44)] if "40" in self.q(":OUTP:RANG?") else [Spec(21, 10.5, 22)]
        return super().specs()

    def arg(self, n: int, *rest: str) -> str:
        parts = ([f"CH{n}"] if self.count > 1 else []) + list(rest)
        return ",".join(parts)

    def cmd(self, head: str, n: int, *rest: str) -> str:
        args = self.arg(n, *rest)
        return f"{head} {args}" if args else head

    def select(self, n):
        pass

    def read(self, n):
        target, limit = numbers(self.q(self.cmd(":APPL?", n)))[-2:]
        volts, amps = numbers(self.q(self.cmd(":MEAS:ALL?", n)))[:2]
        on = flag(self.q(self.cmd(":OUTP?", n)))
        ovp = number(self.q(self.cmd(":OUTP:OVP:VAL?", n))) if flag(self.q(self.cmd(":OUTP:OVP?", n))) else None
        tripped = flag(self.q(self.cmd(":OUTP:OVP:QUES?", n))) or flag(self.q(self.cmd(":OUTP:OCP:QUES?", n)))
        mode = MODES.get(self.q(self.cmd(":OUTP:MODE?", n)).strip().upper())  # CV, CC, or UR (unregulated): None
        return {"target_voltage": target, "current_limit": limit, "actual_voltage": volts, "actual_current": amps, "is_on": on,
                "over_voltage_limit": ovp, "is_tripped": tripped, "mode": mode}

    def set_voltage(self, n, volts):
        self.w(f":SOUR{n}:VOLT {fmt(volts)}" if self.count > 1 else f":SOUR:VOLT {fmt(volts)}")

    def set_current(self, n, amperes):
        self.w(f":SOUR{n}:CURR {fmt(amperes)}" if self.count > 1 else f":SOUR:CURR {fmt(amperes)}")

    def set_on(self, n, on):
        self.w(self.cmd(":OUTP", n, "ON" if on else "OFF"))

    def set_ovp(self, n, volts):
        if volts is None:
            self.w(self.cmd(":OUTP:OVP", n, "OFF"))
        else:
            self.w(self.cmd(":OUTP:OVP:VAL", n, fmt(volts)))
            self.w(self.cmd(":OUTP:OVP", n, "ON"))

    def clear(self, n):
        # :OUTP:OVP:CLEAR only clears the flag; [:SOUR]:VOLT:PROT:CLE would switch the output back on
        self.w(self.cmd(":OUTP:OVP:CLEAR", n))
        self.w(self.cmd(":OUTP:OCP:CLEAR", n))


class RigolDp1116a(Family):
    """One output in two ranges (`OUTP:RANG?` 16V/10A or 32V/5A); replies carry their unit (`16.00V`). OVP up to 35.2 V; there is no
    trip query and no mode query."""

    key = "rigol_dp1116a"
    tcp_port = 5555  # the DP1116A is meant for VISA (USB, GPIB, LAN); no socket port is documented
    has_trip = False
    has_mode = False
    ranged = True

    def specs(self):
        return [Spec(33.6, 5.25, 35.2)] if "32" in self.q("OUTP:RANG?") else [Spec(16.8, 10.5, 35.2)]

    def ovp(self, n):
        return number(self.q("OUTP:OVP?")) if flag(self.q("OUTP:OVP:STAT?")) else None

    def set_ovp(self, n, volts):
        if volts is None:
            self.w("OUTP:OVP:STAT OFF")
        else:
            self.w(f"OUTP:OVP {fmt(volts)}")
            self.w("OUTP:OVP:STAT ON")


class KeysightE3631a(Family):
    """`INST:NSEL` 1 (P6V), 2 (P25V), 3 (N25V, negative values); one output switch for all three; no protection; the mode from the
    questionable instrument summary. Over RS-232 it must be put into remote first (`SYST:REM`)."""

    key = "keysight_e3631a"
    has_ovp = False
    has_trip = False
    global_output = True
    MODELS = {"E3631A": [Spec(6.18, 5.15), Spec(25.75, 1.03), Spec(25.75, 1.03, negative=True)]}

    def opened(self):
        if self.serial:
            self.w("SYST:REM")

    def closing(self):
        if self.serial:
            self.w("SYST:LOC")

    def mode(self, n):
        return _isum_mode(number(self.q(f"STAT:QUES:INST:ISUM{n}:COND?")))

    def set_on(self, n, on):
        self.w("OUTP ON" if on else "OUTP OFF")  # all three outputs


class KeysightE36300(Family):
    """Channel lists `(@1)`; the over-voltage protection is always on (only its level is set); the trip queries act on the selected
    channel (`INST:NSEL`); `OUTP:PROT:CLE` clears both trips."""

    key = "keysight_e36300"
    ovp_can_switch_off = False
    MODELS = {
        "E36311": [Spec(6.18, 5.15, 6.6), Spec(25.75, 1.03, 27.5), Spec(25.75, 1.03, 27.5, negative=True)],
        "E36312": [Spec(6.18, 5.15, 6.6), Spec(25.75, 1.03, 27.5), Spec(25.75, 1.03, 27.5)],
        "E36313": [Spec(6.18, 10.3, 6.6), Spec(25.75, 2.06, 27.5), Spec(25.75, 2.06, 27.5)],
    }

    def read(self, n):
        self.select(n)  # for the trip queries, which take no channel list
        return {"target_voltage": number(self.q(f"VOLT? (@{n})")), "current_limit": number(self.q(f"CURR? (@{n})")),
                "actual_voltage": number(self.q(f"MEAS:VOLT? (@{n})")), "actual_current": number(self.q(f"MEAS:CURR? (@{n})")),
                "is_on": flag(self.q(f"OUTP? (@{n})")), "over_voltage_limit": number(self.q(f"VOLT:PROT? (@{n})")),
                "is_tripped": flag(self.q("VOLT:PROT:TRIP?")) or flag(self.q("CURR:PROT:TRIP?")),
                "mode": _isum_mode(number(self.q(f"STAT:QUES:INST:ISUM{n}:COND?")))}

    def set_voltage(self, n, volts):
        self.w(f"VOLT {fmt(volts)},(@{n})")

    def set_current(self, n, amperes):
        self.w(f"CURR {fmt(amperes)},(@{n})")

    def set_on(self, n, on):
        self.w(f"OUTP {'ON' if on else 'OFF'},(@{n})")

    def set_ovp(self, n, volts):
        self.w(f"VOLT:PROT {fmt(volts)},(@{n})")

    def clear(self, n):
        self.w(f"OUTP:PROT:CLE (@{n})")


class KeysightE36100(Family):
    """One output; OVP can be switched off; CV and CC are bits 8 and 10 of `STAT:OPER:COND?`. Limits 3 % above the rating (E36100B guide;
    taken for the A models too)."""

    key = "keysight_e36100"
    MODELS = {"E36102": [Spec(6.18, 5.15)], "E36103": [Spec(20.6, 2.06)], "E36104": [Spec(36.05, 1.03)], "E36105": [Spec(61.8, 0.618)],
              "E36106": [Spec(103, 0.412)]}

    def tripped(self, n):
        return flag(self.q("VOLT:PROT:TRIP?")) or flag(self.q("CURR:PROT:TRIP?"))

    def mode(self, n):
        bits = int(number(self.q("STAT:OPER:COND?")))
        return "constant_current" if bits & 1024 else "constant_voltage" if bits & 256 else None

    def clear(self, n):
        self.w("OUTP:PROT:CLE")


class RsHmc804x(Family):
    """`INST:NSEL` (not on the one-channel HMC8041); an output delivers when its channel (`OUTP:CHAN`) and the master (`OUTP:MAST`) are on
    (the HMC8041 has only `OUTP`); the mode is bit 0 (CC) or 1 (CV) of `STAT:QUES:INST:ISUM<n>:COND?`. `is_tripped` is the over-voltage
    protection (`VOLT:PROT:TRIP?`); the electronic fuse is not covered."""

    key = "rs_hmc804x"
    channel_switch, master_switch = "OUTP:CHAN", "OUTP:MAST"
    MODELS = {"HMC8041": [Spec(32.05, 10, 32.05)], "HMC8042": [Spec(32.05, 5, 32.05)] * 2, "HMC8043": [Spec(32.05, 3, 32.05)] * 3}

    def is_on(self, n):
        if self.count == 1:
            return flag(self.q("OUTP?"))
        return flag(self.q(f"{self.channel_switch}?")) and flag(self.q(f"{self.master_switch}?"))

    def mode(self, n):
        bits = int(number(self.q(f"STAT:QUES:INST:ISUM{n}:COND?")))
        return "constant_current" if bits & 1 else "constant_voltage" if bits & 2 else None

    def set_on(self, n, on):
        if self.count == 1:
            self.w("OUTP ON" if on else "OUTP OFF")
            return
        if not on:
            self.select(n)
            self.w(f"{self.channel_switch} OFF")  # the master stays on for the others
            return
        if not flag(self.q(f"{self.master_switch}?")):
            for other in range(1, self.count + 1):  # armed channels would come on with the master: disarm them (they deliver nothing now)
                if other != n:
                    self.select(other)
                    self.w(f"{self.channel_switch} OFF")
        self.select(n)
        self.w(f"{self.channel_switch} ON")
        self.w(f"{self.master_switch} ON")


class RsNge100(RsHmc804x):
    """As the HMC, with `OUTP:SEL` per channel, `OUTP:GEN` as the master and `OUTP:MODE?` (OFF, CV, CC)."""

    key = "rs_nge100"
    channel_switch, master_switch = "OUTP:SEL", "OUTP:GEN"
    MODELS = {"NGE102": [Spec(32.2, 3.025, 32.2)] * 2, "NGE103": [Spec(32.2, 3.025, 32.2)] * 3}

    def mode(self, n):
        return MODES.get(self.q("OUTP:MODE?").strip().upper())


class SiglentSpd3303x(Family):
    """`CH1:VOLT 5`, `MEAS:VOLT? CH1`, `OUTP CH1,ON`; on/off and CV/CC of both channels in the hex word of `SYST:STAT?` (bit 0/1: CC,
    bit 4/5: on). No protection commands. CH3 (2.5, 3.3 or 5 V by its switch) is not a channel here."""

    key = "siglent_spd3303x"
    min_interval = 0.05
    has_ovp = False
    has_trip = False
    MODELS = {"SPD3303": [Spec(32, 3.2), Spec(32, 3.2)]}

    def select(self, n):
        pass

    def read(self, n):
        status = int(self.q("SYST:STAT?").strip(), 16)
        on = bool(status >> (3 + n) & 1)
        return {"target_voltage": number(self.q(f"CH{n}:VOLT?")), "current_limit": number(self.q(f"CH{n}:CURR?")),
                "actual_voltage": number(self.q(f"MEAS:VOLT? CH{n}")), "actual_current": number(self.q(f"MEAS:CURR? CH{n}")),
                "is_on": on, "mode": "constant_current" if status >> (n - 1) & 1 else "constant_voltage"}

    def set_voltage(self, n, volts):
        self.w(f"CH{n}:VOLT {fmt(volts)}")

    def set_current(self, n, amperes):
        self.w(f"CH{n}:CURR {fmt(amperes)}")

    def set_on(self, n, on):
        self.w(f"OUTP CH{n},{'ON' if on else 'OFF'}")


class AimTti(Family):
    """`V1 5`, `I1 1`, `V1?` ("V1 5.000"), `V1O?` ("5.000V"), `OP1 1`, `OVP1 30`, `TRIPRST`, errors from `EER?`. `LSR<n>?` is an event
    register that is cleared when read, so a trip seen there is kept until `clear_trip`. There is no live CV/CC query. Limits: the widest
    range of each output; the range set at the instrument may allow less (the instrument refuses)."""

    key = "aim_tti"
    tcp_port = 9221
    has_mode = False
    MODELS = {"CPX400D": [Spec(60, 20, 66)] * 2, "CPX400S": [Spec(60, 20, 66)], "QL355T": [Spec(35, 5)] * 2, "QL355P": [Spec(35, 5)],
              "QL564T": [Spec(56, 4)] * 2, "QL564P": [Spec(56, 4)], "MX180T": [Spec(120, 20), Spec(60, 10), Spec(12, 3)],
              "MX100T": [Spec(35, 6), Spec(35, 6), Spec(70, 3)]}

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self._latched: set[int] = set()

    @property
    def ovp_can_switch_off(self):
        return self.model.upper().startswith("MX")  # only the MX takes OVP<n> OFF

    def select(self, n):
        pass

    def read(self, n):
        ovp = self.q(f"OVP{n}?")
        return {"target_voltage": number(self.q(f"V{n}?")), "current_limit": number(self.q(f"I{n}?")),
                "actual_voltage": number(self.q(f"V{n}O?")), "actual_current": number(self.q(f"I{n}O?")), "is_on": flag(self.q(f"OP{n}?")),
                "over_voltage_limit": None if "OFF" in ovp.upper() else number(ovp), "is_tripped": self.tripped(n)}

    def tripped(self, n):
        bits = int(number(self.q(f"LSR{n}?")))
        mask = 0b111100 if self.model.upper().startswith("QL") else 0b1001100  # QL: OVP, OCP, thermal, sense; CPX/MX: OVP, OCP, fault
        if bits & mask:
            self._latched.add(n)
        return n in self._latched

    def set_voltage(self, n, volts):
        self.w(f"V{n} {fmt(volts)}")

    def set_current(self, n, amperes):
        self.w(f"I{n} {fmt(amperes)}")

    def set_on(self, n, on):
        self.w(f"OP{n} {1 if on else 0}")

    def set_ovp(self, n, volts):
        self.w(f"OVP{n} OFF" if volts is None else f"OVP{n} {fmt(volts)}")

    def clear(self, n):
        self.w("TRIPRST")  # all outputs
        self._latched.clear()

    def errors(self):
        code = int(number(self.q("EER?")))
        return [f"execution error {code}"] if code else []


FAMILIES: dict[str, type[Family]] = {f.key: f for f in (RigolDp800, RigolDp1116a, KeysightE3631a, KeysightE36300, KeysightE36100, RsHmc804x,
                                                         RsNge100, SiglentSpd3303x, AimTti)}
_DETECT = [("DP8", "rigol_dp800"), ("DP1116", "rigol_dp1116a"), ("E3631A", "keysight_e3631a"), ("E363", "keysight_e36300"),
           ("E361", "keysight_e36100"), ("HMC804", "rs_hmc804x"), ("NGE1", "rs_nge100"), ("SPD3303", "siglent_spd3303x"), ("CPX", "aim_tti"),
           ("QL", "aim_tti"), ("MX1", "aim_tti")]


def model_of(identity: str) -> str:
    parts = [p.strip() for p in identity.split(",")]
    return parts[1].upper() if len(parts) > 1 else ""


def detect(identity: str) -> str | None:
    """The family of an instrument from its `*IDN?` (maker, model, serial, firmware), by the model."""
    model = model_of(identity)
    return next((key for prefix, key in _DETECT if model.startswith(prefix)), None)


class _FakeDp832:
    """A Rigol DP832 on a loopback socket for `simulate`: three outputs, each driving a resistor (`load`, ohm), with the DP800's commands
    and its over-voltage protection. Settings outside the model's range go to the error queue, as on the instrument."""

    LIMITS = [(32.0, 3.2, 33.0), (32.0, 3.2, 33.0), (5.3, 3.2, 5.5)]

    def __init__(self):
        self.channels = [{"v": 0.0, "i": 1.0, "on": False, "ovp": ovp, "ovp_on": False, "ovp_trip": False, "ocp_trip": False, "load": 10.0}
                         for _, _, ovp in self.LIMITS]
        self._mutex = threading.Lock()
        self.server = FakeScpiServer(self.handle, idn="RIGOL TECHNOLOGIES,DP832,DP8C000000001,00.01.16")

    def output(self, c: dict) -> tuple[float, float, str]:
        """Voltage, current and mode of an output into its load."""
        if not c["on"]:
            return 0.0, 0.0, "CV"
        if c["v"] / c["load"] > c["i"]:
            return c["i"] * c["load"], c["i"], "CC"
        return c["v"], c["v"] / c["load"], "CV"

    def _protect(self, c: dict) -> None:
        if c["on"] and c["ovp_on"] and self.output(c)[0] > c["ovp"]:
            c["on"], c["ovp_trip"] = False, True

    def handle(self, command: str):
        with self._mutex:
            if len(self.server.commands) > 2000:  # the fake keeps every command for tests; a long simulation must not grow without end
                del self.server.commands[:1000]
            return self._handle(command)

    def _handle(self, command: str):
        head, _, rest = command.strip().lstrip(":").upper().partition(" ")
        args = [a.strip() for a in rest.split(",") if a.strip()]
        n = 1
        if args and args[0].startswith("CH"):
            n = int(args.pop(0)[2:])
        if m := re.fullmatch(r"SOUR(\d?):(VOLT|CURR)(\??)", head):
            n = int(m.group(1) or 1)
        if not 1 <= n <= 3:
            return self._error(-114, "Header suffix out of range")
        c, (vmax, imax, ovp_max) = self.channels[n - 1], self.LIMITS[n - 1]
        value = args[0] if args else ""
        if m := re.fullmatch(r"SOUR\d?:(VOLT|CURR)(\??)", head):
            key, top = ("v", vmax) if m.group(1) == "VOLT" else ("i", imax)
            if m.group(2):
                return f"{c[key]:.3f}" if key == "v" else f"{c[key]:.4f}"
            if not 0 <= float(value) <= top:
                return self._error(-222, "Data out of range")
            c[key] = float(value)
        elif head == "APPL?":
            return f"CH{n}:30V/3A,{c['v']:.3f},{c['i']:.4f}"
        elif head == "MEAS:ALL?":
            v, i, _ = self.output(c)
            return f"{v:.4f},{i:.4f},{v * i:.3f}"
        elif head == "OUTP?":
            return "ON" if c["on"] else "OFF"
        elif head == "OUTP":
            c["on"] = value == "ON" and not (c["ovp_trip"] or c["ocp_trip"])  # a tripped output stays off until it is cleared
        elif head == "OUTP:OVP:VAL?":
            return f"{c['ovp']:.3f}"
        elif head == "OUTP:OVP:VAL":
            if not 0.01 <= float(value) <= ovp_max:
                return self._error(-222, "Data out of range")
            c["ovp"] = float(value)
        elif head == "OUTP:OVP?":
            return "ON" if c["ovp_on"] else "OFF"
        elif head == "OUTP:OVP":
            c["ovp_on"] = value == "ON"
        elif head in ("OUTP:OVP:QUES?", "OUTP:OCP:QUES?"):
            return "YES" if c["ovp_trip" if "OVP" in head else "ocp_trip"] else "NO"
        elif head in ("OUTP:OVP:CLEAR", "OUTP:OCP:CLEAR"):
            c["ovp_trip" if "OVP" in head else "ocp_trip"] = False
        elif head == "OUTP:MODE?":
            return self.output(c)[2]
        else:
            return self._error(-113, "Undefined header")
        self._protect(c)
        return None

    def _error(self, code: int, text: str):
        self.server.push_error(code, text)
        return None


class ScpiPowerSupply(Device):
    profiles = [PowerSupply]

    host: str = ""  # address of the supply on the network (raw socket)
    tcp_port: int = 0  # 0: the family's port, or 5025, 5555 and 9221 in turn when the family is found from *IDN?
    resource: str = ""  # a VISA resource instead (USB0::0x1AB1::0x0E11::DP8C...::INSTR); needs pyvisa
    port: str = ""  # a serial port instead
    baudrate: int = 9600
    stopbits: int = 1  # the E3631A wants 2
    family: str = "auto"  # auto: from *IDN?; or one of rigol_dp800, rigol_dp1116a, keysight_e3631a, keysight_e36300, keysight_e36100, rs_hmc804x, rs_nge100, siglent_spd3303x, aim_tti
    limits: list = []  # [[voltage_max, current_max], ...] per channel, for a model the driver does not know (or to allow less)
    simulate = False
    poll_seconds = 1.0
    timeout_s = 2.0
    option_choices = {"port": "serial_ports", "family": "families"}
    units = {"channels.*.voltage_min": "V"}

    state = {"simulated": False, "identity": None, "model": None, "family": None, "channels": []}
    _fake = None  # the simulated supply, kept across restarts of the device in the same worker (as an instrument keeps its settings)

    @staticmethod
    def families():
        return [("auto", "From *IDN?")] + [(key, key) for key in FAMILIES]

    def connect(self):
        self.state["simulated"] = self.simulate
        if self.family != "auto" and self.family not in FAMILIES:
            raise ValueError(f"Unknown family {self.family!r}; use auto or one of {', '.join(FAMILIES)}")
        transport = self._open_transport()
        self._scpi = Scpi(transport)
        identity = self._scpi.idn().strip()
        key = detect(identity) if self.family == "auto" else self.family
        if key is None:
            raise ValueError(f"{identity!r} is not a supply this driver knows by its *IDN?; set the option family (one of {', '.join(FAMILIES)})")
        family = FAMILIES[key](self._scpi, model_of(identity), serial=isinstance(transport, Serial))
        transport.min_interval = max(transport.min_interval, family.min_interval)
        self._family = family
        with self.lock:
            family.opened()
            specs = self._specs()
            family.count = len(specs)
            self._spec_list = specs
            channels = [self._fresh(spec, family.read(n)) for n, spec in enumerate(specs, 1)]
        self.state.update(identity=identity, model=family.model, family=key, channels=channels)

    def _open_transport(self):
        common = dict(timeout=self.timeout_s, termination="\n", read_termination=("\r\n", "\n"))
        if self.simulate:
            if self.family not in ("auto", "rigol_dp800"):
                raise ValueError("The simulated supply is a Rigol DP832: leave family at auto (or rigol_dp800) when simulating")
            if type(self)._fake is None:
                type(self)._fake = _FakeDp832()
            return Tcp(type(self)._fake.server.host, type(self)._fake.server.port, **common).open()
        if self.resource:
            return Visa(self.resource, **common).open()
        if self.port:
            return Serial(self.port, self.baudrate, stopbits=self.stopbits, **common).open()
        if not self.host:
            raise ValueError("Set the option 'host' (network), 'resource' (VISA) or 'port' (serial) of the supply, or 'simulate' to run without hardware")
        ports = [self.tcp_port] if self.tcp_port else [FAMILIES[self.family].tcp_port] if self.family != "auto" else [5025, 5555, 9221]
        error: Exception | None = None
        for port in ports:
            try:
                return Tcp(self.host, port, **common).open()
            except (ConnectionLost, TransportTimeout) as e:
                error = e
        raise error

    def _specs(self) -> list[Spec]:
        if self.limits:
            return [spec_from_option(entry) for entry in self.limits]
        specs = self._family.specs()
        if specs is None:
            known = ", ".join(FAMILIES[self._family.key].MODELS) or "none"
            raise ValueError(f"The {self._family.model} is not in the driver's table of {self._family.key} models ({known}); give its limits with the "
                             f"option limits: [[voltage_max, current_max], ...] per channel")
        return specs

    def _fresh(self, spec: Spec, values: dict) -> dict:
        channel = {"voltage_max": spec.vmax, "current_max": spec.imax}
        if spec.vmin < 0:
            channel["voltage_min"] = spec.vmin
        channel.update(values)
        if self._family.has_mode and not channel["is_on"]:
            channel["mode"] = None
        return channel

    def run(self):
        while self.running:
            if self.sleep(self.poll_seconds):
                break
            self._read_all()  # a lost link raises here: the device goes offline and reconnects by itself

    def close(self):
        scpi, family = getattr(self, "_scpi", None), getattr(self, "_family", None)
        if scpi is not None:
            if family is not None and scpi.t.is_open:
                try:
                    family.closing()
                except (ConnectionLost, TransportTimeout) as e:
                    self.log.debug("Could not give the supply back to its front panel: %s", e)
            scpi.close()
        if not self.running and type(self)._fake is not None:
            type(self)._fake.server.stop()
            type(self)._fake = None

    def _read_all(self):
        with self.lock:
            if self._family.ranged and not self.limits:
                self._spec_list = self._specs()
            values = [self._family.read(n) for n in range(1, len(self._spec_list) + 1)]
        for channel, spec, v in zip(self.state["channels"], self._spec_list, values):
            channel.update(self._fresh(spec, v))

    def _read(self, channel: int):
        if self._family.global_output:
            self._read_all()
            return
        with self.lock:
            values = self._family.read(channel + 1)
        self.state["channels"][channel].update(self._fresh(self._spec_list[channel], values))

    def _spec(self, channel: int) -> Spec:
        if not 0 <= channel < len(self._spec_list):
            raise ValueError(f"The {self._family.model} has channels 0 to {len(self._spec_list) - 1}, not {channel}")
        return self._spec_list[channel]

    def _check(self, what: str):
        errors = self._family.errors()
        if errors:
            raise ValueError(f"The {self._family.model} refused {what}: {'; '.join(errors)}")

    @action
    def set_voltage(self, channel: int, voltage: float):
        """The target voltage in volts (negative on a negative output)."""
        spec = self._spec(channel)
        if not spec.vmin <= voltage <= spec.vmax:
            raise ValueError(f"Voltage {voltage:g} V is outside {spec.vmin:g} to {spec.vmax:g} V for channel {channel}")
        with self.lock:
            self._family.set_voltage(channel + 1, voltage)
            self._check(f"the voltage {voltage:g} V")
        self._read(channel)

    @action
    def set_current_limit(self, channel: int, current: float):
        """The current limit in amperes."""
        spec = self._spec(channel)
        if not 0 <= current <= spec.imax:
            raise ValueError(f"Current {current:g} A is outside 0 to {spec.imax:g} A for channel {channel}")
        with self.lock:
            self._family.set_current(channel + 1, current)
            self._check(f"the current limit {current:g} A")
        self._read(channel)

    @action
    def set_on(self, channel: int, is_on: bool):
        """Switches the output on or off (on the E3631A all three outputs together)."""
        self._spec(channel)
        if is_on and self.state["channels"][channel].get("is_tripped"):
            raise ValueError(f"A protection switched channel {channel} off; call clear_trip first")
        with self.lock:
            self._family.set_on(channel + 1, bool(is_on))
            self._check("switching the output " + ("on" if is_on else "off"))
        self._read(channel)

    @action
    def set_over_voltage_limit(self, channel: int, voltage: float | None):
        """The over-voltage protection in volts; None switches it off where the instrument allows that."""
        spec = self._spec(channel)
        family = self._family
        if not family.has_ovp:
            raise ValueError(f"The {family.model} has no over-voltage protection that can be set remotely")
        if voltage is None and not family.ovp_can_switch_off:
            raise ValueError(f"The over-voltage protection of the {family.model} cannot be switched off, only its level set")
        if voltage is not None and spec.ovp_max is not None and not spec.ovp_min <= voltage <= spec.ovp_max:
            raise ValueError(f"Over-voltage limit {voltage:g} V is outside {spec.ovp_min:g} to {spec.ovp_max:g} V for channel {channel}")
        with self.lock:
            family.set_ovp(channel + 1, voltage)
            self._check("the over-voltage limit")
        self._read(channel)

    @action
    def clear_trip(self, channel: int):
        """Clears a protection that switched the output off (the output stays off: it is switched off before the clear)."""
        self._spec(channel)
        if not self._family.has_trip:
            raise ValueError(f"The {self._family.model} reports no protection trip remotely")
        with self.lock:
            self._family.set_on(channel + 1, False)
            self._family.clear(channel + 1)
            self._check("clearing the protection")
        self._read(channel)

    @action
    def simulate_load(self, channel: int, resistance: float):
        """Only when simulating: the resistance (ohm) the output drives; a small one makes it go into constant current."""
        if not self.simulate:
            raise ValueError("Only available with simulate = True")
        self._spec(channel)
        if resistance <= 0:
            raise ValueError("The resistance must be above 0 ohm")
        type(self)._fake.channels[channel]["load"] = resistance
        self._read(channel)

    @action
    def simulate_connection_loss(self, seconds: float = 3.0):
        """Only when simulating: the supply drops the connection and refuses new ones for a while."""
        if not self.simulate:
            raise ValueError("Only available with simulate = True")
        type(self)._fake.server.refuse_for(seconds)
        type(self)._fake.server.drop()
