# /// script
# requires-python = ">=3.11"
# dependencies = ["pyserial"]  # for the USB / serial connection (Ethernet needs nothing)
# ///
# title: Attocube ANC300 piezo controller
# maker: Attocube
# category: motion
"""ANM150, ANM200 and ANM300 modules, up to seven axes: steps and offset voltage; USB, serial or Ethernet.

Attocube ANC300 piezo motion controller: up to seven axes, each a plug-in module (ANM150 stepping, ANM200 scanning, ANM300
stepping and scanning), driving open-loop piezo positioners (ANPx, ANRx, ...). The driver speaks the controller's ASCII console.

**Connection:** `port` for the USB connection (the controller appears as a virtual COM port; 38400 baud, 8N1, as pylablib uses) or
the rear serial port; or `host` for Ethernet (the telnet console on `tcp_port` 7230, which asks for an authorization code first:
`password`, by default "123456"). Every command is answered by its reply lines and then "OK" or "ERROR" (with the reason before it).
The console's echo is switched off at the start.

**Modes and units (the Positioner profile):**

* `step` (modules ANM150, ANM300; the controller's mode "stp"): the positioner takes single steps; `set_position` and `move_by` are in
  steps. The controller has no sensor and does not count, so the count is kept by the driver: 0 when the device starts, and after
  `stop` it is estimated from the time the move ran and the step frequency (the controller does not say how many steps it made).
  `set_velocity` is the step frequency (steps per second, 1 to 10000).
* `voltage` (modules ANM200, ANM300; the controller's mode "off", offset only): the position is the DC voltage on the piezo, 0 to 150 V
  (`seta`), the actual position the output voltage the controller reads back (`geto`).

Which modes a channel has follows its module, read from the axis' serial number (ANM150..., ANM200..., ANM300...); a channel entry
may say `"module"` where that does not work. A move switches the axis into the mode it needs ("stp" or "off"); `ground` connects the
axis to ground (the controller's "gnd", safest when it is not used; `ground_after_move` does it after every move in step mode). The
device never switches an axis on when it starts. Extras: `set_step_voltage` (the step amplitude, 0 to 150 V), `measure_capacitance`
(nF; the axis ends grounded, then goes back to its mode).

**Channels:** `channels` lists the axes to use (`{"axis": 1, "type": "linear"}`; type "linear" or "rotation", which only says what the
positioner moves: positions are steps or volts either way). Left empty, every axis the controller has is a linear channel.

`simulate = True` runs a fake controller on a real socket inside the driver (telnet greeting, authorization, echo, the replies of the
console, steps that take time), so the driver's own protocol code runs. A lost connection makes the device offline; it reconnects.

Written from the ANC300 user manual (v3.1, remote control chapter, as quoted by the open-source drivers below) and what pylablib's
`Attocube.anc300` (Alexey Shkarin), pymeasure, QCoDeS and pylabnet learned on hardware; ideas from pylablib's anc300 module, no code
taken. Untested on hardware."""

import re
import threading
import time

from laborchestra import Device, action
from laborchestra.profiles import Positioner
from laborchestra.testing import FakeScpiServer
from laborchestra.transport import ConnectionLost, Serial, Tcp, TransportTimeout

AXES = range(1, 8)  # the slots of the controller
MODULE_MODES = {"ANM150": ["step"], "ANM200": ["voltage"], "ANM300": ["step", "voltage"]}  # ANM150: no offset; ANM200: no stepping (pylablib, QCoDeS)
STEPPING = ("stp", "stp+", "stp-")  # the controller's modes in which it steps
VOLTAGE_MAX = 150.0  # V, step amplitude and offset (QCoDeS and pymeasure: 0 to 150 V)
FREQUENCY_MAX = 10000  # Hz (QCoDeS and pymeasure: 1 to 10000)
VALUE = re.compile(r"^\s*(\w+)\s*=\s*(\S+)")  # "voltage = 30.000000 V", "frequency = 1000 Hz", "capacitance = ?"


def _clean(line: str) -> str:
    """A reply line without the console's prompt ("> ") and the bytes of a telnet negotiation."""
    line = "".join(ch for ch in line if ch.isprintable() and ch != "�").strip()
    while line.startswith(">"):
        line = line[1:].strip()
    return line


def parse_value(reply: str, name: str) -> float | None:
    """The number of a reply such as "voltage = 30.000000 V"; None for "capacitance = ?" (not measured yet)."""
    m = VALUE.match(reply)
    if not m or m.group(1).lower() != name:
        raise ValueError(f"The ANC300 answered {reply!r} where it should say {name} = ...")
    return None if m.group(2) == "?" else float(m.group(2))


def parse_mode(reply: str) -> str:
    """The controller's mode of an axis from "mode = stp"."""
    m = VALUE.match(reply)
    if not m or m.group(1).lower() != "mode":
        raise ValueError(f"The ANC300 answered {reply!r} where it should say mode = ...")
    return m.group(2).lower()


class _FakeAnc300:
    """A simulated ANC300 behind its telnet console: authorization, echo, replies and OK/ERROR as the manual says, steps that take
    their time (steps / frequency), the output voltage while stepping, a capacitance measurement that ends grounded."""

    def __init__(self, modules: dict[int, str], password: str):
        self.password = password
        self.echo, self.logged_in = True, False
        self.axes = {a: {"module": m, "mode": "gnd", "voltage": 30.0, "frequency": 1000, "offset": 0.0, "capacitance": None,
                         "position": 0, "move": None} for a, m in modules.items()}  # move: (start, steps with sign, frequency)
        self.server = _Console(self, termination="\r\n", greeting=b"\xff\xfb\x01\xff\xfb\x03Authorization code: ")

    def _settle(self, axis: dict) -> None:
        if axis["move"]:
            start, steps, frequency = axis["move"]
            if time.monotonic() >= start + abs(steps) / frequency:
                axis["position"] += steps
                axis["move"] = None
        if axis["mode"] == "cap" and time.monotonic() >= axis.get("cap_end", 0):
            axis["capacitance"], axis["mode"] = 1024.5, "gnd"

    def _stop(self, axis: dict) -> None:
        if axis["move"]:
            start, steps, frequency = axis["move"]
            done = min(abs(steps), int((time.monotonic() - start) * frequency))
            axis["position"] += done if steps > 0 else -done
            axis["move"] = None

    def handle(self, command: str):
        if not self.logged_in:  # the first line of every session is the password (echoed, as the console echoes everything)
            self.logged_in = command == self.password
            return f"{command}\r\nAuthorization {'success' if self.logged_in else 'failed'}"  # the wording of a failure is a guess
        echo = self.echo  # the console echoes what is typed before it carries it out
        reply, ok = self._answer(command.split())
        lines = ([command] if echo else []) + ([reply] if reply else []) + ["OK" if ok else "ERROR"]
        return "\r\n".join(lines)

    def _answer(self, words: list[str]) -> tuple[str, bool]:
        if not words:
            return "", True
        name, args = words[0].lower(), words[1:]
        if name == "echo":
            self.echo = args[:1] == ["on"]
            return "", True
        if name == "ver":
            return "attocube ANC300 controller version 1.1.0 (simulated)", True
        if name == "getcser":
            return "ANC300B-C-0000-SIMULATED", True
        if not args or not args[0].isdigit():
            return "Axis number missing", False
        axis = self.axes.get(int(args[0]))
        if axis is None:
            return "Wrong axis type", False
        self._settle(axis)
        module, value = axis["module"], args[1] if len(args) > 1 else None
        if name == "getser":
            return f"{module}A0-M-{int(args[0]):04d}", True
        if name == "getm":
            return f"mode = {axis['mode']}", True
        if name == "setm":
            allowed = {"gnd", "cap", "stp", "off", "stp+", "stp-"} - ({"off", "stp+", "stp-"} if module == "ANM150" else set()) - (set(STEPPING) if module == "ANM200" else set())
            if value not in allowed:
                return "Wrong axis mode", False
            self._stop(axis)
            axis["mode"] = value
            if value == "cap":
                axis["cap_end"] = time.monotonic() + 0.2
            return "", True
        if name in ("getv", "getf", "geta", "geto", "getc"):
            if name == "getf" and module == "ANM200":
                return "Wrong axis type", False
            moving = axis["move"] is not None
            output = (axis["voltage"] / 2 if moving else 0.0) + (axis["offset"] if axis["mode"] in ("off", "stp+", "stp-") else 0.0)
            return {"getv": f"voltage = {axis['voltage']:.6f} V", "getf": f"frequency = {axis['frequency']} Hz",
                    "geta": f"voltage = {axis['offset']:.6f} V", "geto": f"voltage = {output:.6f} V",
                    "getc": "capacitance = ?" if axis["capacitance"] is None else f"capacitance = {axis['capacitance']:.6f} nF"}[name], True
        if name in ("setv", "seta", "setf"):
            try:
                number = float(value)
            except (TypeError, ValueError):
                return "Wrong parameter", False
            if name == "setf":
                if module == "ANM200" or not 1 <= number <= FREQUENCY_MAX:
                    return "Parameter out of range", False
                axis["frequency"] = int(number)
            elif not 0 <= number <= VOLTAGE_MAX or (name == "seta" and module == "ANM150"):
                return "Parameter out of range", False
            else:
                axis["voltage" if name == "setv" else "offset"] = number
            return "", True
        if name in ("stepu", "stepd"):
            if axis["mode"] not in STEPPING:
                return "Axis in wrong mode", False
            if axis["move"]:
                self._stop(axis)
            steps = 10**9 if value == "c" else int(value or 1)
            axis["move"] = (time.monotonic(), steps if name == "stepu" else -steps, axis["frequency"])
            return "", True
        if name == "stop":
            self._stop(axis)
            return "", True
        return "Unknown command", False


class _Console(FakeScpiServer):
    """The fake's socket: every new connection starts a new session (not logged in, echo on)."""

    def __init__(self, fake: _FakeAnc300, **kw):
        self.fake = fake
        super().__init__(fake.handle, **kw)

    def _serve(self, c):
        self.fake.logged_in, self.fake.echo = False, True
        super()._serve(c)


class AttocubeAnc300(Device):
    """Piezo positioners on an Attocube ANC300. Positions are steps (step mode, counted by the driver) or volts (voltage mode)."""

    profiles = [Positioner]
    units = {"channels.*.step_voltage": "V", "channels.*.frequency": "Hz", "channels.*.capacitance": "nF"}

    port: str = ""  # USB (a virtual COM port) or serial, e.g. "COM5"; leave empty for Ethernet
    option_choices = {"port": "serial_ports"}
    baudrate: int = 38400
    host: str = ""  # Ethernet: the controller's address (its telnet console)
    tcp_port: int = 7230
    password: str = "123456"  # Ethernet only: the console's authorization code (the factory setting is 123456)
    channels: list = []  # the axes to use, e.g. [{"axis": 1, "type": "linear"}, {"axis": 3, "type": "rotation"}] ("module" to override its kind); empty: every axis found
    simulate = False  # no hardware: a fake controller with an ANM300 on axes 1 and 2 and an ANM150 on axis 3 (or the axes listed)
    poll_seconds = 1.0  # how often modes and output voltages are read
    timeout_s = 2.0
    move_timeout_s = 600.0  # a move in step mode that has not ended this long after its last step is stopped
    ground_after_move = False  # connect the axis to ground after every move in step mode (less drift and noise at low temperature)

    state = {"simulated": False, "serial_number": None, "version": None, "channels": []}

    def connect(self):
        self.state["simulated"] = self.simulate
        self._dirty = False  # a reply may still come after a timeout: read it away before the next command
        if self.simulate:
            if getattr(self, "_fake", None) is None:
                listed = [self._axis_of(c) for c in self.channels] or [1, 2, 3]
                self._fake = _FakeAnc300({a: ("ANM150" if a == 3 else "ANM300") for a in listed}, self.password)
            self._link = Tcp(self._fake.server.host, self._fake.server.port, **self._line())
        elif self.host:
            self._link = Tcp(self.host, self.tcp_port, **self._line())
        elif self.port:
            self._link = Serial(self.port, self.baudrate, **self._line())
        else:
            raise ValueError("Set the option 'port' (USB or serial, e.g. COM5) or 'host' (Ethernet), or 'simulate' to run without hardware")
        self._link.open()
        with self._link.lock:
            if isinstance(self._link, Tcp):
                self._login()
            self._link.write("echo off")
            self._read_reply("echo off")  # the echo of "echo off" comes before its OK, if echo was on
            self._link.flush_input(wait=0.05)
        self.state["serial_number"] = self._query("getcser")
        self.state["version"] = " ".join(self._query("ver").split())
        self._stops, self._locks, self._counts = {}, {}, {}
        self.state["channels"] = [self._read_channel(c) for c in self._channel_list()]
        for i, channel in enumerate(self.state["channels"]):
            self._stops[i], self._locks[i], self._counts[i] = threading.Event(), threading.Lock(), 0
            self.log.info("Channel %d: axis %d, %s, mode %s", i, channel["axis"], channel["module"] or "unknown module", channel["axis_mode"])

    def _line(self) -> dict:
        return dict(timeout=self.timeout_s, termination="\r\n", read_termination=("\r\n", "\n", "\r"), skip_empty=True)

    @staticmethod
    def _axis_of(entry) -> int:
        axis = entry.get("axis") if isinstance(entry, dict) else None
        if not isinstance(axis, int) or isinstance(axis, bool) or axis not in AXES:
            raise ValueError(f"A channel needs an axis from 1 to 7: {entry}")
        return axis

    def _channel_list(self) -> list[dict]:
        if not self.channels:  # every axis that has a module
            found = []
            for axis in AXES:
                try:
                    self._query(f"getm {axis}")
                    found.append({"axis": axis})
                except ValueError:
                    pass
            if not found:
                raise ValueError("The ANC300 has no axis module")
            return found
        axes = [self._axis_of(c) for c in self.channels]
        if len(set(axes)) != len(axes):
            raise ValueError(f"Two channels have the same axis: {axes}")
        for c in self.channels:
            if c.get("type", "linear") not in ("linear", "rotation"):
                raise ValueError(f"A channel's type is \"linear\" or \"rotation\": {c}")
            if c.get("module") not in (None, "", *MODULE_MODES):
                raise ValueError(f"A channel's module is one of {', '.join(MODULE_MODES)}, or left out: {c}")
        return self.channels

    def _login(self):
        """The telnet console greets with a negotiation and "Authorization code: " (no line end), then wants the password."""
        self._link.flush_input(wait=0.3)
        self._link.write(self.password)
        end = time.monotonic() + self.timeout_s
        while True:
            line = _clean(self._link.read(max(end - time.monotonic(), 0.01)))
            if line.lower().startswith("authorization"):
                if "success" in line.lower():
                    return
                raise ValueError(f"The ANC300 did not accept the password ({line!r}): set the option 'password' (the factory setting is 123456)")

    # --- the console ------------------------------------------------------------------------------
    def _read_reply(self, command: str) -> list[str]:
        """The lines of a reply up to "OK"; "ERROR" is a ValueError with the controller's reason. An echo of the command is dropped."""
        lines = []
        while True:
            line = _clean(self._link.read())
            if not line or (not lines and line == command):
                continue
            if line == "OK":
                return lines
            if line == "ERROR":
                raise ValueError(f"The ANC300 refused '{command}': {' '.join(lines) or 'no reason given'}")
            lines.append(line)

    def _query(self, command: str) -> str:
        """Sends a command and returns its reply (the lines before "OK", joined); one command in flight at a time."""
        with self._link.lock:
            if self._dirty:
                self._dirty = False
                self._link.flush_input(wait=0.3)
            self._link.write(command)
            try:
                return "\n".join(self._read_reply(command))
            except TransportTimeout:
                self._dirty = True
                raise

    def _read_channel(self, entry: dict) -> dict:
        axis = self._axis_of(entry)
        mode = parse_mode(self._query(f"getm {axis}"))
        serial = self._query(f"getser {axis}")
        module = entry.get("module") or next((m for m in MODULE_MODES if serial.upper().startswith(m)), None)
        modes = MODULE_MODES.get(module, ["step", "voltage"])
        profile_mode = "voltage" if mode == "off" or "step" not in modes else "step"
        channel = {"type": entry.get("type", "linear"), "unit": "steps", "mode": profile_mode, "modes": modes, "target_position": 0.0,
                   "actual_position": 0.0, "is_moving": False, "status": "ok", "axis": axis, "module": module, "serial_number": serial,
                   "axis_mode": mode, "step_voltage": None, "frequency": None, "capacitance": None}
        if "step" in modes:
            channel["step_voltage"] = parse_value(self._query(f"getv {axis}"), "voltage")
            channel["frequency"] = parse_value(self._query(f"getf {axis}"), "frequency")
        channel["capacitance"] = parse_value(self._query(f"getc {axis}"), "capacitance")
        self._apply_mode(channel, profile_mode)
        return channel

    def _apply_mode(self, channel: dict, mode: str) -> None:
        """Unit, positions and velocity follow the mode: steps (counted from 0 when the mode was set) or the offset voltage."""
        channel["mode"] = mode
        if mode == "step":
            channel["unit"] = "steps"
            channel["target_position"] = channel["actual_position"] = 0.0
            if channel["frequency"] is not None:
                channel["velocity"] = channel["frequency"]
        else:
            channel["unit"] = "V"
            channel.pop("velocity", None)
            channel["target_position"] = parse_value(self._query(f"geta {channel['axis']}"), "voltage")
            channel["actual_position"] = parse_value(self._query(f"geto {channel['axis']}"), "voltage")

    def _channel(self, channel: int) -> dict:
        if not isinstance(channel, int) or isinstance(channel, bool) or not 0 <= channel < len(self.state["channels"]):
            raise ValueError(f"There is no channel {channel!r} (0 to {len(self.state['channels']) - 1})")
        return self.state["channels"][channel]

    def _set_axis_mode(self, state: dict, mode: str) -> None:
        if state["axis_mode"] != mode:
            self._query(f"setm {state['axis']} {mode}")
            state["axis_mode"] = mode

    # --- moves -------------------------------------------------------------------------------------
    @action
    def set_position(self, channel: int, position: float):
        """Step mode: moves to a step count (counted by the driver from 0) and returns when the steps are done. Voltage mode: sets the
        offset voltage (0 to 150 V)."""
        state = self._channel(channel)
        if state["mode"] == "voltage":
            return self._set_voltage(channel, state, position)
        if position != int(position):
            raise ValueError(f"A step count is a whole number, not {position}")
        self._steps(channel, state, int(position) - self._counts[channel])

    @action
    def move_by(self, channel: int, distance: float):
        """Step mode: takes this many steps (negative: down). Voltage mode: changes the offset voltage by this much."""
        state = self._channel(channel)
        if state["mode"] == "voltage":
            return self._set_voltage(channel, state, state["target_position"] + distance)
        if distance != int(distance):
            raise ValueError(f"A number of steps is a whole number, not {distance}")
        self._steps(channel, state, int(distance))

    def _set_voltage(self, channel: int, state: dict, volts: float):
        if not 0 <= volts <= VOLTAGE_MAX:
            raise ValueError(f"The offset voltage of channel {channel} is 0 to {VOLTAGE_MAX:g} V, not {volts:g}")
        with self._locks[channel]:
            self._set_axis_mode(state, "off")
            self._query(f"seta {state['axis']} {volts:.6f}")
            state["target_position"] = parse_value(self._query(f"geta {state['axis']}"), "voltage")
            state["actual_position"] = parse_value(self._query(f"geto {state['axis']}"), "voltage")
            state["status"] = "ok"

    def _steps(self, channel: int, state: dict, steps: int):
        if state["frequency"] is None:
            raise ValueError(f"Channel {channel} ({state['module']}) cannot step")
        with self._locks[channel]:
            stop = self._stops[channel]
            stop.clear()
            if steps == 0:
                return
            axis, frequency = state["axis"], state["frequency"]
            self._set_axis_mode(state, "stp")
            state["target_position"] = float(self._counts[channel] + steps)
            state["is_moving"] = True
            done = 0
            try:
                self._query(f"{'stepu' if steps > 0 else 'stepd'} {axis} {abs(steps)}")
                start = time.monotonic()
                end = start + abs(steps) / frequency
                while time.monotonic() < end:  # the steps take their time; the controller does not say how many it made
                    if stop.wait(min(end - time.monotonic(), 0.05)) or not self.running:
                        done = min(abs(steps), int((time.monotonic() - start) * frequency))
                        self._query(f"stop {axis}")  # also sent by `stop`; again here if the device is shutting down
                        raise InterruptedError(f"The move of channel {channel} was stopped (after about {done} of {abs(steps)} steps)")
                # the output voltage is 0 once the last step is over (it is a sawtooth while stepping, so read it twice)
                quiet, give_up = 0, time.monotonic() + self.move_timeout_s
                while quiet < 2:
                    if stop.is_set():
                        self._query(f"stop {axis}")
                        raise InterruptedError(f"The move of channel {channel} was stopped")
                    quiet = quiet + 1 if parse_value(self._query(f"geto {axis}"), "voltage") == 0 else 0
                    if time.monotonic() > give_up:
                        self._query(f"stop {axis}")
                        raise TimeoutError(f"Channel {channel} was still stepping {self.move_timeout_s:g} s after its last step should have been; stopped")
                    time.sleep(0.01)
                done = abs(steps)
            except InterruptedError:
                raise
            except (ConnectionLost, ValueError):
                raise  # the link is gone (offline), or the controller refused the command (the axis is fine)
            except Exception as e:
                state["status"] = f"error: {e}"
                raise
            finally:
                self._counts[channel] += done if steps > 0 else -done
                state["actual_position"] = float(self._counts[channel])
                if done != abs(steps):  # stopped on the way: the next move counts from where it is
                    state["target_position"] = state["actual_position"]
                state["is_moving"] = False
                if self.ground_after_move and self._link.is_open:
                    self._set_axis_mode(state, "gnd")
            state["status"] = "ok"

    @action
    def stop(self, channel: int | None = None):
        """Stops the steps of a channel (or of all) and returns when the move has ended; the interrupted move fails with
        InterruptedError, and the channel's position is the estimated count where it stopped."""
        channels = list(range(len(self.state["channels"]))) if channel is None else [channel]
        for i in channels:
            self._channel(i)
        for i in channels:
            self._stops[i].set()
            if self.state["channels"][i]["frequency"] is not None:  # an axis that cannot step (ANM200) has nothing to stop
                self._query(f"stop {self.state['channels'][i]['axis']}")
        for i in channels:
            if self._locks[i].acquire(timeout=10):
                self._locks[i].release()

    # --- settings ----------------------------------------------------------------------------------
    @action
    def set_mode(self, channel: int, mode: str):
        """"step" (the controller's "stp": steps, counted from 0 from now on) or "voltage" (its "off": the offset voltage on the piezo)."""
        state = self._channel(channel)
        if mode not in state["modes"]:
            raise ValueError(f"Channel {channel} ({state['module'] or 'unknown module'}) has the modes {state['modes']}, not {mode!r}")
        with self._locks[channel]:
            self._set_axis_mode(state, "stp" if mode == "step" else "off")
            self._counts[channel] = 0
            self._apply_mode(state, mode)

    @action
    def set_velocity(self, channel: int, velocity: float):
        """The step frequency: steps per second, a whole number from 1 to 10000."""
        state = self._channel(channel)
        if state["frequency"] is None:
            raise ValueError(f"Channel {channel} ({state['module']}) cannot step, so it has no step frequency")
        if velocity != int(velocity) or not 1 <= velocity <= FREQUENCY_MAX:
            raise ValueError(f"The step frequency is a whole number from 1 to {FREQUENCY_MAX} steps per second, not {velocity:g}")
        with self._locks[channel]:
            self._query(f"setf {state['axis']} {int(velocity)}")
            state["frequency"] = parse_value(self._query(f"getf {state['axis']}"), "frequency")
            if state["mode"] == "step":
                state["velocity"] = state["frequency"]

    @action
    def set_step_voltage(self, channel: int, voltage: float):
        """The amplitude of each step, 0 to 150 V (a larger step; the positioner's own limit is in its manual, often 60 V at room temperature)."""
        state = self._channel(channel)
        if state["frequency"] is None:
            raise ValueError(f"Channel {channel} ({state['module']}) cannot step, so it has no step voltage")
        if not 0 <= voltage <= VOLTAGE_MAX:
            raise ValueError(f"The step voltage is 0 to {VOLTAGE_MAX:g} V, not {voltage:g}")
        with self._locks[channel]:
            self._query(f"setv {state['axis']} {voltage:.6f}")
            state["step_voltage"] = parse_value(self._query(f"getv {state['axis']}"), "voltage")

    @action
    def ground(self, channel: int):
        """Connects the axis to ground (the controller's mode "gnd"): nothing reaches the piezo until the next move or `set_mode`."""
        state = self._channel(channel)
        with self._locks[channel]:
            self._set_axis_mode(state, "gnd")

    @action
    def measure_capacitance(self, channel: int) -> float:
        """Measures the piezo's capacitance in nF (a check of the cabling and the positioner; about a second). The axis is grounded for
        it and then put back into its mode."""
        state = self._channel(channel)
        axis = state["axis"]
        with self._locks[channel]:
            before = state["axis_mode"]
            self._set_axis_mode(state, "gnd")
            time.sleep(0.1)
            self._set_axis_mode(state, "cap")
            end = time.monotonic() + 10
            while parse_mode(self._query(f"getm {axis}")) == "cap":  # the controller grounds the axis when it is done
                if time.monotonic() > end:
                    raise TimeoutError(f"The capacitance measurement of channel {channel} did not end within 10 s")
                time.sleep(0.1)
            state["axis_mode"] = "gnd"
            state["capacitance"] = parse_value(self._query(f"getc {axis}"), "capacitance")
            if before not in ("gnd", "cap"):
                self._set_axis_mode(state, before)
        return state["capacitance"]

    @action
    def simulate_connection_loss(self, seconds: float = 3.0):
        """Only when simulating: the fake controller drops the connection and refuses new ones for a while."""
        if not self.simulate:
            raise ValueError("Only available with simulate = True")
        self._fake.server.refuse_for(seconds)
        self._fake.server.drop()

    # --- background --------------------------------------------------------------------------------
    def _poll(self):
        """Reads the controller's mode of every axis and, in voltage mode, the output voltage."""
        for i, state in enumerate(self.state["channels"]):
            if not self._locks[i].acquire(blocking=False):
                continue  # a move or a setting is busy with it
            try:
                state["axis_mode"] = parse_mode(self._query(f"getm {state['axis']}"))
                if state["mode"] == "voltage":
                    state["actual_position"] = parse_value(self._query(f"geto {state['axis']}"), "voltage")
                if state["status"] != "ok":
                    self.log.info("Channel %d answers again", i)
                state["status"] = "ok"
            except ValueError as e:  # the controller refused the question: this axis, not the link
                if state["status"] == "ok":
                    self.log.warning("Channel %d: %s", i, e)
                state["status"] = f"error: {e}"
            finally:
                self._locks[i].release()

    def run(self):
        while self.running:
            if self.sleep(self.poll_seconds):
                break
            self._poll()  # a lost link raises here: the device goes offline and comes back by itself

    def close(self):
        link = getattr(self, "_link", None)
        if link:
            link.close()
        fake = getattr(self, "_fake", None)
        if fake and not self.running:
            fake.server.stop()
            self._fake = None
