# /// script
# requires-python = ">=3.11"
# dependencies = ["pyserial"]
# ///
# title: Toptica iBeam smart diode laser
# maker: Toptica
# category: optics
"""iBeam smart CW diode lasers (all wavelengths and powers); RS-232 or the USB virtual COM port.

Toptica's iBeam smart single-mode diode lasers, as one line of the Laser profile: emission on/off, the output power in W (the laser
works in mW: converted both ways), the power it reports, the diode current and temperature, the highest power (`Pmax` of the laser),
and the wavelength where it is known.

**Connection:** `port` (the RS-232 port, or the virtual COM port of the USB connection), 115200 baud, 8N1, no handshake (`baudrate`
for a laser set to less). Close Toptica's TOPAS software first: one program at a time can hold the port. At the start the driver
switches the command prompt on (`prom on`), the echo off (`echo off`) and the talk level to `talk usual` (`talk quiet` does not
answer every query); a reply is everything up to the prompt `CMD>`. A line `%SYS-W-...`, `%SYS-E-...` or `%SYS-F-...` in a reply is
the laser refusing: a ValueError with its text (`%SYS-I-...` is information and ignored). A laser that does not answer, or a port
that goes away, makes the device offline; it connects again by itself.

**What the state means:**

* `channels[0]` (the profile): `is_on` is the emission (`sta la`); `target_power` the level of the laser's power channel in W, with
  `power_min` 0 and `power_max` the laser's `Pmax` (`sh sat`); `actual_power` what the laser reports (`sh pow`, its own monitor);
  `actual_current` the diode current (`sh cur`, A), `temperature` the diode's (`sh temp`, degC), `wavelength` (nm) from the option
  `wavelength`, else from the serial number (`iBEAM-SMART-640-S...` is 640 nm), else left out. `status` is "ok", or why the laser
  does not emit as set ("clip: FAIL": the current limit was reached and switched the diode off; `reset_clip`).
* The laser's own "channels" are levels of one diode: channel 1 the bias, channel 2 the normal level. The power is set on channel 2;
  `is_bias_on` and `bias_power` (W) say what channel 1 adds, `set_bias` changes it.
* `low_coherence`: the low-coherence setting of the author's earlier driver (TopticaIBeamLaser.cs): channel 1 alone carries the power
  (channel 2 off) with FINE on at A = 89.8 %, B = 9.8 %, which broadens the spectrum. `set_low_coherence(True)` sets it up,
  `set_low_coherence(False)` goes back to channel 2 with FINE and the bias off. Both leave the power at 0: set it again afterwards.
  The state finds it from what the laser says (FINE on, channel 2 off, channel 1 on), so a restart keeps it.
* `is_fine_on`: Toptica's FINE (the feedback induced noise eraser).

**Safety:** connecting only reads (and sets the prompt, echo and talk level of the serial line); no (re)start switches emission on,
and closing does not switch it off either (the old driver sent `la off` when it was disposed; here a restart of the device must not
change the light on the table). `set_on(0, True)` reads `sta la` back: a laser that stays off (key switch or interlock of the control
box open) is a ValueError that says so. The iBeam smart has no documented interlock query, so there is no `is_interlock_ok`.

Every `poll_seconds` the driver reads emission, levels, power, current, temperature, the two channels, FINE and clip (nine short
queries), so a change at the control box or by another program shows. The pause between accesses is `min_interval_s` (0.02 s, a guess: pylablib's notes
say the laser misbehaves when commands come in rapid succession).

`simulate = True` replaces the port with a fake laser that answers the same command set (prompt or `[OK]`, echo, `%SYS` refusals,
a key switch that can be opened with `simulate_key_open`), so the simulation runs the driver's protocol code.

**Sources:** the commands `ver` (reply `iBPs-...`), `la on/off`, `sta la`, `ch <n> pow <mW>`, `sh level pow` (`CH2, PWR: ... mW`),
`sh pow` (`PIC = ... uW`), `sh sat` (`Pmax: ... mW`), `talk usual`/`talk quiet`, `en`/`di`, `fine a/b`, `fine on/off` and the
`CMD>` prompt come from the author's own C# driver; the serial settings (115200, 8N1, no handshake) and the `%SYS-L-XXX, text`
error format are quoted from the manual in python-microscope's driver; `id` (serial number), `sta ch <n>`, `sta fine`, `sta clip`
(PASS/GOOD/FAIL), `reset clip`, `sh cur` (`LDC = ... mA`), `sh temp` (`TEMP = ... C`), `prom on`, `echo off` from the drivers of
micro-manager (LGPL), pylablib (GPL), python-microscope (GPL), pymeasure and Allen Institute's voxel (MIT): ideas only, no code taken.
Toptica's command reference itself could not be fetched. **Untested on hardware.**"""

import re
import threading
import time

from laborchestra import Device, action
from laborchestra.profiles import Laser
from laborchestra.transport import ConnectionLost, Serial, Transport, TransportTimeout

PROMPT = "CMD>"
_SYS = re.compile(r"%SYS-([IWEF])-?(\d*)[,:]?\s*(.*)")
_QUANTITY = r"\s*[=:]\s*([-+]?\d+(?:\.\d*)?)\s*(mW|uW|W|mA|uA|A|C)\b"
_SCALE = {"W": 1.0, "mW": 1e-3, "uW": 1e-6, "A": 1.0, "mA": 1e-3, "uA": 1e-6, "C": 1.0}

LOW_COHERENCE_FINE = (89.8, 9.8)  # FINE A and B of the author's low-coherence setting (TopticaIBeamLaser.cs)


class LaserRefused(ValueError):
    """The laser answered with `%SYS-W`, `%SYS-E` or `%SYS-F` (a refusal or a fault), or did not do what it was told."""


def reply_lines(block: str, command: str) -> list[str]:
    """The lines of a reply (everything before the prompt) without empty lines, the echo of the command, a stray `[OK]` and `%SYS-I`
    information. A `%SYS-W/E/F` line raises LaserRefused with the laser's text."""
    lines = []
    for line in (part.strip() for part in re.split(r"[\r\n]+", block.replace("\x00", ""))):
        if not line or line == "[OK]" or line.lower() == command.lower():
            continue
        if m := _SYS.match(line):
            if m.group(1) != "I":
                raise LaserRefused(f"The laser refused {command!r}: {line}")
            continue
        lines.append(line)
    return lines


def quantity(lines: list[str], key: str) -> float | None:
    """The value named `key` in SI units (W, A, degC) from lines such as `PIC  = 001234 uW` or `Pmax: 100 mW`; None if not there."""
    for line in lines:
        if m := re.search(re.escape(key) + _QUANTITY, line, re.IGNORECASE):
            unit = next(u for u in _SCALE if u.lower() == m.group(2).lower())
            return float(m.group(1)) * _SCALE[unit]
    return None


def levels(lines: list[str]) -> dict[int, float]:
    """The level of each laser channel in W from `sh level pow` (`CH1, PWR: 0.000 mW`)."""
    found = {}
    for line in lines:
        if m := re.match(r"CH\s*(\d+)\s*,\s*PWR" + _QUANTITY, line, re.IGNORECASE):
            unit = next(u for u in _SCALE if u.lower() == m.group(3).lower())
            found[int(m.group(1))] = float(m.group(2)) * _SCALE[unit]
    return found


def on_off(lines: list[str], command: str) -> bool:
    word = lines[-1].strip().upper() if lines else ""
    if word not in ("ON", "OFF"):
        raise LaserRefused(f"The laser answered {command!r} with {lines!r}, not ON or OFF")
    return word == "ON"


def wavelength_of(serial: str) -> float | None:
    """The wavelength in nm from a serial number such as `iBEAM-SMART-640-S-A3` or `iBEAM-SMART-CD-405HP4X`."""
    for m in re.finditer(r"-(\d{3,4})(?=[A-Z]|-|$)", serial, re.IGNORECASE):
        if 300 <= int(m.group(1)) <= 2100:
            return float(m.group(1))
    return None


class _FakeIbeam(Transport):
    """An iBeam smart that is not there, for `simulate`: an iBEAM-SMART-640-S with Pmax 150 mW and two channels, answering the command
    set the driver uses (echo, prompt `CMD>` or `[OK]` after every reply, `%SYS` lines for refusals). It starts as a laser just switched
    on: echo on, prompt on, emission off, the bias channel on at 0.1 mW. `key_open` keeps emission off (`la on` is refused);
    `unplugged_until` makes the port fail."""

    PMAX_MW = 150.0

    def __init__(self, **kw):
        super().__init__(**kw)
        self.echo_on, self.prompt_on, self.talk = True, True, "quiet"
        self.emission = False
        self.enabled = {1: True, 2: True}
        self.level_mw = {1: 0.1, 2: 0.0}
        self.fine, self.fine_ab = False, (50.0, 50.0)
        self.clip = "PASS"
        self.key_open = False
        self.unplugged_until = 0.0
        self.commands: list[str] = []  # every command it got, for tests
        self._in, self._out = b"", b""
        self._mutex = threading.Lock()

    @property
    def unplugged(self) -> bool:
        return time.monotonic() < self.unplugged_until

    def output_mw(self) -> float:
        if not self.emission or self.clip == "FAIL":
            return 0.0
        return sum(self.level_mw[c] for c in (1, 2) if self.enabled[c])

    def _open(self):
        if self.unplugged:
            raise ConnectionLost("Cannot open the simulated port: the laser is unplugged")

    def _close(self): pass

    def _send(self, data: bytes) -> None:
        if self.unplugged:
            raise OSError("the simulated laser was unplugged")
        self._in += data
        while b"\n" in self._in or b"\r" in self._in:
            line, self._in = re.split(rb"\r\n|\r|\n", self._in, maxsplit=1)
            self._handle(line.decode("ascii", errors="replace").strip())

    def _handle(self, command: str) -> None:
        self.commands.append(command)
        try:
            lines = self._answer(command.lower().split())
        except _FakeRefusal as e:
            lines = [str(e)]
        out = (command + "\r\n" if self.echo_on else "") + "".join(line + "\r\n" for line in lines)
        out += "CMD> " if self.prompt_on else "[OK]\r\n"
        with self._mutex:
            self._out += out.encode()

    def _answer(self, words: list[str]) -> list[str]:
        if not words:
            return []
        head, args = words[0], words[1:]
        status = lambda flag: ["ON" if flag else "OFF"]
        if head == "ver":
            return ["iBPs-001A01-05"]
        if head == "id":
            return ["SN: iBEAM-SMART-640-S-A3-12345"]
        if head == "echo" and args in (["on"], ["off"]):
            self.echo_on = args == ["on"]
            return []
        if head in ("prom", "prompt") and args in (["on"], ["off"]):
            self.prompt_on = args == ["on"]
            return []
        if head == "talk" and args and args[0] in ("quiet", "usual", "gabby"):
            self.talk = args[0]
            return []
        if head in ("la", "laser") and args in (["on"], ["off"]):
            if args == ["on"] and self.key_open:
                raise _FakeRefusal("%SYS-W-112, laser enable (key) is off")
            self.emission = args == ["on"]
            return []
        if head in ("en", "di") and args and args[0] in ("1", "2"):
            self.enabled[int(args[0])] = head == "en"
            return []
        if head in ("ch", "channel") and len(args) == 3 and args[0] in ("1", "2") and args[1] in ("pow", "power"):
            value = float(args[2])
            if not 0 <= value <= self.PMAX_MW:
                raise _FakeRefusal(f"%SYS-W-018, value {args[2]} out of range")
            self.level_mw[int(args[0])] = round(value, 3)
            return []
        if head == "fine" and args in (["on"], ["off"]):
            self.fine = args == ["on"]
            return []
        if head == "fine" and len(args) == 2 and args[0] in ("a", "b"):
            a, b = self.fine_ab
            self.fine_ab = (float(args[1]), b) if args[0] == "a" else (a, float(args[1]))
            return []
        if head == "reset" and args == ["clip"]:
            self.clip = "PASS"
            return []
        if head in ("sta", "status") and args:
            if args[0] in ("la", "laser"):
                return status(self.emission and self.clip != "FAIL")
            if args[0] == "ch" and len(args) == 2 and args[1] in ("1", "2"):
                return status(self.enabled[int(args[1])])
            if args[0] == "fine":
                return status(self.fine)
            if args[0] == "clip":
                return [self.clip]
        if head in ("sh", "show") and args:
            what = args[0]
            if what in ("level",) and args[1:] in (["pow"], ["power"]):
                return [f"CH{c}, PWR: {self.level_mw[c]:.3f} mW" for c in (1, 2)]
            if what in ("pow", "power"):
                return [f"PIC  = {round(self.output_mw() * 1000):06d} uW  "]
            if what in ("cur", "current"):
                current = 35.0 + 0.9 * self.output_mw() if self.emission else 0.0  # threshold and slope of a red diode, made up
                return [f"LDC  = {current:.0f} mA"]
            if what in ("temp", "temperature") and len(args) == 1:
                return ["TEMP = 25.0 C"]
            if what in ("sat", "satellite"):
                if self.talk == "quiet":
                    return []  # as the author's old driver found: quiet does not answer it
                return ["Pmax: 150 mW", "channels: 2", f"CH2 setp: {self.level_mw[2]:.3f} mW"]
        raise _FakeRefusal("%SYS-W-027, unknown command")

    def _recv_some(self, timeout: float) -> bytes:
        end = time.monotonic() + timeout
        while True:
            if self.unplugged:
                raise OSError("the simulated laser was unplugged")
            with self._mutex:
                if self._out:
                    out, self._out = self._out, b""
                    return out
            if time.monotonic() >= end:
                return b""
            time.sleep(0.002)


class _FakeRefusal(Exception):
    pass


class TopticaIbeamSmart(Device):
    """A Toptica iBeam smart diode laser on a serial port: one line of the Laser profile."""

    profiles = [Laser]

    port: str = ""  # the RS-232 port or the USB virtual COM port, e.g. "COM5" or "/dev/ttyUSB0"; not needed when simulating
    option_choices = {"port": "serial_ports"}
    baudrate = 115200  # the laser's default
    wavelength = 0.0  # nm; 0: from the serial number (iBEAM-SMART-640-...), left out if it says none
    simulate = False  # no hardware: a fake iBeam smart that answers the same commands
    poll_seconds = 1.0  # how often emission, power, current, temperature and the status are read
    timeout_s = 2.0  # for a reply
    min_interval_s = 0.02  # pause between two accesses (a guess; the laser is said to misbehave when commands come too fast)

    units = {"bias_power": "W"}
    state = {"simulated": False, "identity": None, "serial_number": None, "low_coherence": False, "is_fine_on": False,
             "is_bias_on": False, "bias_power": 0.0, "channels": []}

    def connect(self):
        line = dict(timeout=self.timeout_s, termination="\r\n", read_termination=PROMPT, min_interval=self.min_interval_s)
        if self.simulate:
            if getattr(self, "_fake", None) is None:  # the same laser across reconnects: it keeps its settings
                self._fake = _FakeIbeam(**line)
            self._transport = self._fake
        else:
            if not self.port:
                raise ValueError("Set the option 'port' (e.g. COM5 or /dev/ttyUSB0), or 'simulate' to run without hardware")
            self._transport = Serial(self.port, self.baudrate, **line)
        self._transport.open()
        self.state["simulated"] = self.simulate
        self._read_failed = False
        t = self._transport
        with self.lock:
            # the prompt frames every reply; whatever the laser said before (or to these lines) is thrown away
            t.write_raw(b"\r\nprom on\r\n")
            t.flush_input(wait=0.3)
            self._ask("echo off")
            self._ask("talk usual")
            version = " ".join(self._ask("ver"))
            if not version.lower().startswith("ibps-"):
                raise ValueError(f"The device on {self.port or 'the simulated port'} answered 'ver' with {version!r}: not an iBeam smart (iBPs-...)")
            serial = next((w for w in " ".join(self._ask("id")).split() if w.upper().startswith("IBEAM")), None)
            pmax = quantity(self._ask("sh sat"), "Pmax")
            if not pmax:
                raise LaserRefused("The laser did not say its maximum power (Pmax in 'sh sat')")
        self._pmax = pmax
        wavelength = float(self.wavelength) or (wavelength_of(serial) if serial else None)
        channel = {"is_on": False, "target_power": 0.0, "power_unit": "W", "status": "ok", "power_min": 0.0, "power_max": pmax}
        if wavelength:
            channel["wavelength"] = wavelength
        self.state.update(identity=version, serial_number=serial, channels=[channel])
        self._read_all()
        self.log.info("%s %s, Pmax %g mW, %s", serial or "iBeam smart", version, pmax * 1e3, "emitting" if channel["is_on"] else "off")

    def close(self):
        if getattr(self, "_transport", None):
            self._transport.close()  # emission stays as it is (see the docstring)

    # --- talking to the laser ----------------------------------------------------------------
    def _ask(self, command: str) -> list[str]:
        """Sends a command and returns the lines of its reply (up to the prompt), without echo and information."""
        with self._transport.lock:
            return reply_lines(self._transport.query(command), command)

    def _read_all(self):
        """Reads everything the state shows."""
        with self.lock:
            is_on = on_off(self._ask("sta la"), "sta la")
            level = levels(self._ask("sh level pow"))
            power = quantity(self._ask("sh pow"), "PIC")
            current = quantity(self._ask("sh cur"), "LDC")
            temperature = quantity(self._ask("sh temp"), "TEMP")
            ch1 = on_off(self._ask("sta ch 1"), "sta ch 1")
            ch2 = on_off(self._ask("sta ch 2"), "sta ch 2")
            fine = self._optional(lambda: on_off(self._ask("sta fine"), "sta fine"), False)  # a laser without FINE may refuse these two
            clip = self._optional(lambda: " ".join(self._ask("sta clip")).strip().upper(), "")
        if 2 not in level:
            raise LaserRefused(f"The laser did not say the level of channel 2 ('sh level pow' gave {level!r})")
        low = ch1 and not ch2
        self._power_channel = 1 if low else 2
        channel = self.state["channels"][0]
        channel.update(is_on=is_on, target_power=round(level[self._power_channel], 9), actual_power=power, actual_current=current,
                       temperature=temperature, status=f"clip: {clip} (the current limit was reached; reset_clip)" if "FAIL" in clip else "ok")
        self.state.update(low_coherence=low and fine, is_fine_on=fine, is_bias_on=ch1 and not low,
                          bias_power=round(level.get(1, 0.0), 9) if not low else 0.0)

    def _optional(self, read, default):
        """A reading some firmware may not know: its refusal gives `default` (a lost link still raises)."""
        try:
            return read()
        except LaserRefused:
            return default

    def _check_channel(self, channel: int) -> dict:
        if channel != 0:
            raise ValueError(f"There is no channel {channel}: the iBeam smart has channel 0 only")
        return self.state["channels"][0]

    def _set_level(self, laser_channel: int, power: float):
        """Sets a level of the laser in W (sent in mW, to the µW)."""
        if not 0 <= power <= self._pmax:
            raise ValueError(f"Power {power:g} W is outside 0 to {self._pmax:g} W (Pmax of this laser)")
        self._ask(f"ch {laser_channel} pow {power * 1e3:.3f}")

    # --- actions ---------------------------------------------------------------------------------
    @action
    def set_on(self, channel: int, is_on: bool):
        """Switches emission on or off. A laser that stays off (key switch or interlock open) is refused with the reason."""
        self._check_channel(channel)
        with self.lock:
            self._ask("la on" if is_on else "la off")
            if is_on and not on_off(self._ask("sta la"), "sta la"):
                clip = " ".join(self._ask("sta clip")).upper()
                reason = "the clip (current limit) failed: reset_clip first" if "FAIL" in clip else "is the key switch or the interlock of the control box open?"
                raise LaserRefused(f"The laser did not switch on: {reason}")
        self._read_all()

    @action
    def set_power(self, channel: int, power: float):
        """The output power in W (from 0 to the laser's Pmax)."""
        self._check_channel(channel)
        with self.lock:
            self._set_level(self._power_channel, power)
        self._read_all()

    @action
    def set_bias(self, is_on: bool, power: float | None = None):
        """The laser's bias channel (its channel 1), which adds to the power: on or off, and its level in W if given."""
        if self.state["low_coherence"] or self._power_channel == 1:
            raise ValueError("In the low-coherence setting channel 1 carries the power; call set_low_coherence(False) first")
        with self.lock:
            if power is not None:
                self._set_level(1, power)
            self._ask("en 1" if is_on else "di 1")
        self._read_all()

    @action
    def set_low_coherence(self, is_on: bool):
        """The low-coherence setting (channel 1 alone, FINE at 89.8 / 9.8 %), or back to normal (channel 2, FINE and bias off).
        The power is 0 afterwards: set it again."""
        a, b = LOW_COHERENCE_FINE
        with self.lock:
            for laser_channel in (1, 2):  # both levels to 0 before anything is enabled, so the switch never makes a jump
                self._ask(f"ch {laser_channel} pow 0")
            if is_on:
                commands = ["di 2", "en 1", f"fine a {a}", f"fine b {b}", "fine on"]
            else:
                commands = ["fine off", "di 1", "en 2"]
            for command in commands:
                self._ask(command)
        self._read_all()

    @action
    def reset_clip(self):
        """Clears a failed clip (the current limit switched the diode off); emission stays as it is set."""
        with self.lock:
            self._ask("reset clip")
        self._read_all()

    @action
    def simulate_key_open(self, is_open: bool = True):
        """Only when simulating: the key switch of the control box is open (emission refused) or closed again."""
        if not self.simulate:
            raise ValueError("Only available with simulate = True")
        self._fake.key_open = bool(is_open)
        if is_open:
            self._fake.emission = False
        self._read_all()

    @action
    def simulate_connection_loss(self, seconds: float = 3.0):
        """Only when simulating: the laser is unplugged for a while (to see how the dashboard copes)."""
        if not self.simulate:
            raise ValueError("Only available with simulate = True")
        self._fake.unplugged_until = time.monotonic() + seconds

    # --- background ------------------------------------------------------------------------------
    def _poll(self):
        """One poll; a lost port or a laser that does not answer raises (offline), a refusal is logged once."""
        try:
            self._read_all()
        except (ConnectionLost, TransportTimeout):
            raise
        except LaserRefused as e:
            if not self._read_failed:
                self.log.warning("Could not read the laser: %s", e)
            self._read_failed = True
            self.state["channels"][0]["status"] = f"error: {e}"
            return
        if self._read_failed:
            self.log.info("The laser can be read again")
        self._read_failed = False

    def run(self):
        while self.running:
            if self.sleep(self.poll_seconds):
                break
            self._poll()
