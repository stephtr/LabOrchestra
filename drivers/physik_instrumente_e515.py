# /// script
# requires-python = ">=3.11"
# dependencies = ["pyserial"]
# ///
# title: Physik Instrumente (PI) E-515 piezo display and interface module
# maker: Physik Instrumente (PI)
# category: motion
"""Piezo stages on an E-500 rack, one or three channels; RS-232.

Piezo stages on a PI E-500 rack, controlled through its E-515 display module with the computer interface (one or three channels, RS-232).

The E-515 does not speak PI's GCS (driver `physik_instrumente_gcs` for those controllers) but a SCPI-like dialect: a channel is chosen with
`INST:SEL CH<n>`, then `SOUR:POS` / `MEAS:POS?` (position), `SOUR:VOLT` / `MEAS:VOLT?` (piezo voltage), `DEV:SERV ON|OFF` (servo) and
`DEV:CONT REM|LOC` (remote or front-panel control) apply to it. So it is a driver of its own.

**Connection:** RS-232, `port`, 9600 baud, 8 data bits, no parity, one stop bit and XON/XOFF flow control (`baudrate`, `xonxoff`: what
pylablib uses on hardware; check the module's settings if it does not answer). Commands and replies end with LF.

**Modes** per channel: `closed_loop` (servo on: positions in micrometres, or degrees for a tilt channel set to urad/mrad in `position_units`)
and `voltage` (servo off: the piezo voltage in V). `set_mode` switches the servo. A value outside the module's limits (`SOUR:POS:LIM:LOW?`
/ `HIGH?`, `SOUR:VOLT:LIM:...`) is refused before it is sent, and every setting is read back: a value the module did not take is an error.
A piezo moves within milliseconds, so a move returns after `settle_s`, with the measured position; there is no stop.

With `remote_control` the module is switched to remote control (`DEV:CONT REM`) at the start and back to its front panel (`DEV:CONT LOC`) at the
end. Before it goes remote, the voltage and position set points are made equal to the measured values, so that the outputs do not jump
(as pylablib does: switching to remote switches the servos off, a set point left from earlier would otherwise be applied).

The positions are read every `poll_seconds`; a module that stops answering makes the device offline, and it reconnects by itself.
`simulate = True` runs a fake module on a local socket that answers the same commands for three channels.

Written from pylablib's PhysikInstrumente.base (`PIE515`, Alexey Shkarin; ideas and the command names only, no code taken): PI's manual
of the E-515 interface (part of the E-500 manual) was not at hand, so the commands, the serial settings and the units are as pylablib
uses them on hardware, not checked against PI's documentation. Untested on hardware."""

import math
import threading
import time

from laborchestra import Device, action
from laborchestra.profiles import Positioner
from laborchestra.testing import FakeScpiServer
from laborchestra.transport import ConnectionLost, Serial, Tcp, TransportTimeout

UNITS = {"um": ("linear", 1.0), "urad": ("rotation", 180 / math.pi / 1e6), "mrad": ("rotation", 180 / math.pi / 1e3)}  # -> (type, factor to um or deg)


def format_number(value: float) -> str:
    """As pylablib writes numbers to the module (1.000000E+01)."""
    return f"{float(value):.6E}"


class _FakeModule:
    """A simulated E-515 with three channels: positions 0 to 100 um, voltages -20 to 120 V; in open loop the position follows the
    voltage, in closed loop the voltage follows the position. Remote control switches the servos off."""

    def __init__(self, count: int = 3):
        self.channels = [{"servo": False, "volt": 0.0, "pos": 14.2857, "volt_set": 0.0, "pos_set": 0.0} for _ in range(count)]
        self.selected, self.remote = 0, False
        self.server = FakeScpiServer(self.handle, idn="Physik Instrumente, E-515 (simulated), 0, 1.0")

    @staticmethod
    def _bool(text: str) -> bool | None:
        return {"ON": True, "1": True, "OFF": False, "0": False}.get(text.upper())

    def handle(self, command: str):
        head, _, arg = command.strip().partition(" ")
        head, arg = head.upper(), arg.strip()
        c = self.channels[self.selected]
        if head == "INST:SEL":
            if arg.upper() in [f"CH{i + 1}" for i in range(len(self.channels))]:
                self.selected = int(arg[2:]) - 1
            return None
        if head == "INST:SEL?":
            return f"CH{self.selected + 1}"
        if head in ("SOUR:VOLT:UNIT", "POS:VOLT:UNIT"):
            return None
        if head == "DEV:CONT":
            if arg.upper() in ("REM", "LOC"):
                self.remote = arg.upper() == "REM"
                if self.remote:
                    for ch in self.channels:  # remote switches the servos off; the set points are applied
                        ch["servo"] = False
                        self._volt(ch, ch["volt_set"])
            return None
        if head == "DEV:CONT?":
            return "REM" if self.remote else "LOC"
        if head == "DEV:SERV":
            on = self._bool(arg)
            if on is not None and self.remote:
                c["servo"] = on
                c["pos_set"] = c["pos"]  # the servo holds the axis where it is
            return None
        if head == "DEV:SERV?":
            return "ON" if c["servo"] else "OFF"
        queries = {"MEAS:POS?": c["pos"], "MEAS:VOLT?": c["volt"], "SOUR:POS?": c["pos_set"], "SOUR:VOLT?": c["volt_set"],
                   "SOUR:POS:LIM:LOW?": 0.0, "SOUR:POS:LIM:HIGH?": 100.0, "SOUR:VOLT:LIM:LOW?": -20.0, "SOUR:VOLT:LIM:HIGH?": 120.0}
        if head in queries:
            return format_number(queries[head])
        if head in ("SOUR:POS", "SOUR:VOLT"):
            try:
                value = float(arg)
            except ValueError:
                return None
            if head == "SOUR:VOLT" and -20.0 <= value <= 120.0:
                c["volt_set"] = value
                if self.remote and not c["servo"]:
                    self._volt(c, value)
            elif head == "SOUR:POS" and 0.0 <= value <= 100.0:
                c["pos_set"] = value
                if self.remote and c["servo"]:
                    c["pos"], c["volt"] = value, -20.0 + value * 1.4
            return None  # a value it does not take is ignored: only reading back shows it
        return None

    @staticmethod
    def _volt(ch: dict, value: float) -> None:
        ch["volt"], ch["pos"] = value, (value + 20.0) / 1.4


class PhysikInstrumenteE515(Device):
    """Piezo channels of a PI E-515 module: micrometres (or degrees) with the servo on, volts with it off."""

    profiles = [Positioner]
    units = {"channels.*.voltage_min": "V", "channels.*.voltage_max": "V"}

    port: str = ""  # RS-232, e.g. "COM3"; not needed when simulating
    option_choices = {"port": "serial_ports"}  # the dialog for adding the device offers the serial ports
    baudrate: int = 9600
    xonxoff: bool = True  # software flow control, as pylablib uses it with the E-515
    channels = [1, 2, 3]  # the module's channels to use (1 to 3; a one-channel module has only 1)
    position_units: dict = {}  # a channel whose sensor is not in um, e.g. {"3": "urad"} for a tilt axis (um, urad, mrad)
    remote_control: bool = True  # remote control while the device runs (DEV:CONT REM), front panel again at the end
    simulate = False  # no hardware: a fake module with three channels
    poll_seconds = 1.0
    timeout_s = 2.0
    settle_s = 0.05  # after a new set point, before the position is read

    state = {"simulated": False, "identity": None, "is_remote": False, "channels": []}

    def connect(self):
        numbers = [int(n) for n in self.channels]
        if not numbers or any(not 1 <= n <= 3 for n in numbers) or len(set(numbers)) != len(numbers):
            raise ValueError(f"'channels' lists the module's channels, each 1, 2 or 3 and once: {self.channels}")
        line = dict(timeout=self.timeout_s, termination="\n", read_termination="\n")
        if self.simulate:
            if getattr(self, "_fake", None) is None:
                self._fake = _FakeModule()
            transport = Tcp(self._fake.server.host, self._fake.server.port, **line)
        elif self.port:
            transport = Serial(self.port, self.baudrate, xonxoff=self.xonxoff, **line)
        else:
            raise ValueError("Set the option 'port' (e.g. COM3), or 'simulate' to run without hardware")
        self.state["simulated"] = self.simulate
        self._t = transport.open()
        self._t.flush_input(0.1)
        self._selected = None
        self._numbers = numbers
        self._kinds = []
        for n in numbers:
            unit = str(self.position_units.get(str(n), "um")).strip().lower().replace("µ", "u")
            if unit not in UNITS:
                raise ValueError(f"position_units of channel {n} is one of {', '.join(UNITS)}, not {unit!r}")
            self._kinds.append(UNITS[unit])
        with self._t.lock:
            self._t.write("SOUR:VOLT:UNIT VOLT")  # voltages in volts, positions in the sensor's own unit (as pylablib sets them)
            self._t.write("POS:VOLT:UNIT DEF")
            if self.remote_control and self._t.query("DEV:CONT?").strip().upper() != "REM":
                for i in range(len(numbers)):  # the set points where the outputs are, so that nothing jumps
                    self._write(i, f"SOUR:VOLT {format_number(float(self._ask(i, 'MEAS:VOLT?')))}")
                    self._write(i, f"SOUR:POS {format_number(float(self._ask(i, 'MEAS:POS?')))}")
                self._t.write("DEV:CONT REM")
            self.state["is_remote"] = self._t.query("DEV:CONT?").strip().upper() == "REM"
            channels = []
            for i, n in enumerate(numbers):
                kind = self._kinds[i][0]
                low, high = (self._kinds[i][1] * float(self._ask(i, q)) for q in ("SOUR:POS:LIM:LOW?", "SOUR:POS:LIM:HIGH?"))
                channels.append({"type": kind, "unit": "um", "mode": "closed_loop", "modes": ["closed_loop", "voltage"], "target_position": None,
                                 "actual_position": None, "is_moving": False, "status": "ok", "module_channel": n, "is_servo_on": False,
                                 "position_min": round(low, 9), "position_max": round(high, 9),
                                 "voltage_min": float(self._ask(i, "SOUR:VOLT:LIM:LOW?")), "voltage_max": float(self._ask(i, "SOUR:VOLT:LIM:HIGH?"))})
            self.state["channels"] = channels
            for i in range(len(numbers)):
                self._read_mode(i)
                self._refresh(i)
        if self.remote_control and not self.state["is_remote"]:
            raise ValueError("The module did not switch to remote control (DEV:CONT REM)")
        self._locks = [threading.Lock() for _ in numbers]

    def close(self):
        t = getattr(self, "_t", None)
        if t:
            if self.remote_control and t.is_open:
                try:
                    t.write("DEV:CONT LOC")  # the front panel takes over again
                except (ConnectionLost, TransportTimeout) as e:
                    self.log.info("Could not hand the module back to its front panel: %s", e)
            t.close()
        fake = getattr(self, "_fake", None)
        if fake and not self.running:
            fake.server.stop()
            self._fake = None

    # --- talking to the module --------------------------------------------------------------------
    def _select(self, i: int) -> None:
        if self._selected != i:
            self._t.write(f"INST:SEL CH{self._numbers[i]}")
            self._selected = i

    def _ask(self, i: int, query: str) -> str:
        with self._t.lock:
            self._select(i)
            return self._t.query(query).strip()

    def _write(self, i: int, command: str) -> None:
        with self._t.lock:
            self._select(i)
            self._t.write(command)

    def _channel(self, channel: int) -> dict:
        if not isinstance(channel, int) or isinstance(channel, bool) or not 0 <= channel < len(self._numbers):
            raise ValueError(f"There is no channel {channel!r} (0 to {len(self._numbers) - 1})")
        return self.state["channels"][channel]

    def _read_mode(self, i: int) -> None:
        state = self.state["channels"][i]
        on = self._ask(i, "DEV:SERV?").upper() in ("ON", "1")
        state["is_servo_on"] = on
        state["mode"] = "closed_loop" if on else "voltage"
        state["unit"] = ("deg" if self._kinds[i][0] == "rotation" else "um") if on else "V"

    def _refresh(self, i: int) -> None:
        state, factor = self.state["channels"][i], self._kinds[i][1]
        with self._t.lock:
            if state["mode"] == "voltage":
                state["target_position"] = float(self._ask(i, "SOUR:VOLT?"))
                state["actual_position"] = float(self._ask(i, "MEAS:VOLT?"))
            else:
                state["target_position"] = round(float(self._ask(i, "SOUR:POS?")) * factor, 9)
                state["actual_position"] = round(float(self._ask(i, "MEAS:POS?")) * factor, 9)

    # --- actions ---------------------------------------------------------------------------------
    def _go(self, i: int, value: float) -> None:
        state, factor = self.state["channels"][i], self._kinds[i][1]
        if state["mode"] == "voltage":
            low, high, unit, command, scale = state["voltage_min"], state["voltage_max"], "V", "SOUR:VOLT", 1.0
        else:
            low, high, unit, command, scale = state["position_min"], state["position_max"], state["unit"], "SOUR:POS", factor
        sent = value / scale
        if not low <= value <= high:
            raise ValueError(f"Channel {i} (module channel {self._numbers[i]}) takes {low:g} to {high:g} {unit}, not {value:g}")
        state["is_moving"] = True
        try:
            with self._t.lock:
                self._write(i, f"{command} {format_number(sent)}")
                taken = float(self._ask(i, f"{command}?"))
            if not math.isclose(taken, sent, rel_tol=1e-5, abs_tol=1e-4):  # numbers go with 7 digits
                raise ValueError(f"Channel {i}: the module did not take {value:g} {unit} (its set point stayed at {taken * scale:g}); "
                                 "is it in remote control?")
            time.sleep(self.settle_s)
            self._refresh(i)
            state["status"] = "ok"
        except (ConnectionLost, TransportTimeout, ValueError):
            raise
        except Exception as e:
            state["status"] = f"error: {e}"
            raise
        finally:
            state["is_moving"] = False

    @action
    def set_position(self, channel: int, position: float):
        """Sets a channel's position (um or deg, servo on) or voltage (V, servo off) and returns with the measured value."""
        self._channel(channel)
        with self._locks[channel]:
            self._go(channel, float(position))

    @action
    def move_by(self, channel: int, distance: float):
        """Moves a channel by a distance from its set point (in the unit of its mode)."""
        state = self._channel(channel)
        with self._locks[channel]:
            self._refresh(channel)
            self._go(channel, state["target_position"] + float(distance))

    @action
    def set_mode(self, channel: int, mode: str):
        """closed_loop (servo on: positions) or voltage (servo off: the piezo voltage in V)."""
        state = self._channel(channel)
        if mode not in state["modes"]:
            raise ValueError(f"The modes are {', '.join(state['modes'])}, not {mode!r}")
        with self._locks[channel], self._t.lock:
            self._write(channel, f"DEV:SERV {'ON' if mode == 'closed_loop' else 'OFF'}")
            self._read_mode(channel)
            self._refresh(channel)
        if state["mode"] != mode:
            raise ValueError(f"Channel {channel}: the module did not switch the servo {'on' if mode == 'closed_loop' else 'off'} (is it in remote control?)")

    @action
    def update_positions(self):
        """Reads the remote state, and the mode and the position of every channel (a channel busy with an action is left out)."""
        self.state["is_remote"] = self._t.query("DEV:CONT?").strip().upper() == "REM"
        for i, state in enumerate(self.state["channels"]):
            if not self._locks[i].acquire(blocking=False):
                continue
            try:
                with self._t.lock:
                    self._read_mode(i)
                    self._refresh(i)
                state["status"] = "ok"
            except (ConnectionLost, TransportTimeout):
                raise  # the module is gone: offline, and connect again
            except ValueError as e:  # a reply that is not a number
                if state["status"] == "ok":
                    self.log.warning("Channel %d: could not read it: %s", i, e)
                state["status"] = f"error: {e}"
            finally:
                self._locks[i].release()

    def run(self):
        while self.running:
            self.update_positions()
            if self.sleep(self.poll_seconds):
                break

    @action
    def simulate_connection_loss(self, seconds: float = 3.0):
        """Only when simulating: the fake module drops the connection and refuses new ones for a while."""
        if not self.simulate:
            raise ValueError("Only available with simulate = True")
        self._fake.server.refuse_for(seconds)
        self._fake.server.drop()
