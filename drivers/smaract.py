# /// script
# requires-python = ">=3.11"
# dependencies = ["smaract.ctl"]
# ///
# title: SmarAct MCS2 positioners
# category: motion
"""SmarAct positioners on an MCS2 controller (SmarAct CTL library).

Each channel has the modes its positioner allows (`modes`, the Positioner profile), and its positions are in the unit of the mode:
**closed_loop** micrometers (degrees for a rotary axis), with the sensor; **voltage** volts on the piezo (stick-slip 0 to 100 V,
scanner -20 to 100 V), no sensor needed; **step** single steps (`target_position` counts the steps taken since the mode was set;
stick-slip positioners only). Velocities are in the unit of the position per second (step mode: steps per second, the step frequency).
`set_position` and `move_by` work in every mode. `home` finds the reference mark (`is_referenced`), `calibrate` is the one-time setup of
a new positioner.

`smaract.ctl` is not on PyPI: it comes with SmarAct's MCS2 software. Put its wheel (or source archive) into the workspace's `vendor/` folder
(see "Vendor libraries" in the guide on Python environments); without it the device works only with `simulate`.

A move lasts a while, so `set_position`, `move_by`, `home` and `calibrate` return when the stage has arrived. `stop` ends a move in
progress (from any other thread, that is what actions running in parallel are for); the interrupted call then fails with "stopped".
Written from the MCS2 programmer's guide; untested on hardware."""

import threading
import time

from laborchestra import Device, action
from laborchestra.profiles import Positioner

MODES = ["closed_loop", "voltage", "step"]

# the MCS2's codes (programmer's guide): channel type, and bits of the channel state
STICK_SLIP, MAGNETIC, SCANNER = 1, 2, 3
ACTIVELY_MOVING, CALIBRATING, REFERENCING, SENSOR_PRESENT, IS_REFERENCED = 0x1, 0x4, 0x8, 0x20, 0x80


def unit_of(kind: str, mode: str) -> str:
    """The unit of the positions of a channel (the Positioner profile): it depends on the kind of axis and on its mode."""
    if kind == "unknown":
        return "none"
    return {"closed_loop": "deg" if kind == "rotation" else "um", "voltage": "V", "step": "steps"}[mode]


def modes_of(driver: int, sensor: bool) -> list[str]:
    """What a channel can do: closed loop needs a sensor; the voltage and steps belong to the piezo drivers, steps to stick-slip only."""
    return ([m for m in ["closed_loop"] if sensor]
            + (["voltage"] if driver in (STICK_SLIP, SCANNER) else [])
            + (["step"] if driver == STICK_SLIP else []))


class _Simulated:
    """Stick-slip stages with a sensor that move at their velocity and stop when told to. Channel 0 is linear, channel 1 a rotary axis,
    and so on; positions in the unit of the mode, as the hardware class gives them."""

    def __init__(self, count):
        self.count = count
        self._mode = ["closed_loop"] * count
        self._velocity = {m: [v] * count for m, v in {"closed_loop": 1000.0, "voltage": 100.0, "step": 1000.0}.items()}
        self._move = [(0.0, 0.0, 0.0)] * count  # (start time, from, to) in the unit of the mode
        self._at = {m: [0.0] * count for m in MODES}  # where each mode left the stage
        self._referenced = [False] * count
        self._homing = [False] * count

    def info(self, i):
        return {"type": "rotation" if i % 2 else "linear", "modes": list(MODES), "mode": self._mode[i]}

    def _where(self, i):
        t0, a, b = self._move[i]
        duration = abs(b - a) / max(self._velocity[self._mode[i]][i], 1e-9)
        done = min(1.0, (time.monotonic() - t0) / duration) if duration > 0 else 1.0
        return a + (b - a) * done

    def position(self, i):
        return self._where(i)

    def target(self, i):
        return self._move[i][2]

    def velocity(self, i):
        return self._velocity[self._mode[i]][i]

    def set_mode(self, i, mode):
        self._at[self._mode[i]][i] = self._where(i)
        self._mode[i] = mode
        here = 0.0 if mode == "step" else self._at[mode][i]  # steps count from where the mode was set
        self._move[i] = (0.0, here, here)

    def move(self, i, position):
        self._move[i] = (time.monotonic(), self._where(i), position)

    def step(self, i, steps):
        here = self._where(i)
        self._move[i] = (time.monotonic(), here, here + steps)

    def set_velocity(self, i, velocity):
        self._velocity[self._mode[i]][i] = velocity

    def state(self, i):
        moving = abs(self._where(i) - self._move[i][2]) > 1e-9
        if self._homing[i] and not moving:
            self._homing[i], self._referenced[i] = False, True
        return (ACTIVELY_MOVING if moving else 0) | SENSOR_PRESENT | (IS_REFERENCED if self._referenced[i] else 0) | (REFERENCING if self._homing[i] else 0)

    def reference(self, i):
        self._homing[i] = True
        self.move(i, 0.0)

    def calibrate(self, i):
        self._move[i] = (time.monotonic(), self._where(i), self._where(i))

    def stop(self, i):
        here = self._where(i)
        self._move[i] = (time.monotonic(), here, here)
        self._homing[i] = False

    def close(self):
        pass


class _Hardware:
    """The CTL library, in the units of the module docstring."""

    def __init__(self, locator):
        from smaract import ctl

        self.ctl, self.handle = ctl, ctl.Open(locator)
        self.count = ctl.GetProperty_i32(self.handle, 0, ctl.Property.NUMBER_OF_CHANNELS)
        self._kind, self._driver, self._mode = {}, {}, {}

    def _get(self, i, prop, wide=True):
        return (self.ctl.GetProperty_i64 if wide else self.ctl.GetProperty_i32)(self.handle, i, getattr(self.ctl.Property, prop))

    def _set(self, i, prop, value, wide=True):
        (self.ctl.SetProperty_i64 if wide else self.ctl.SetProperty_i32)(self.handle, i, getattr(self.ctl.Property, prop), int(value))

    def info(self, i):
        ctl = self.ctl
        movement = self._get(i, "POS_MOVEMENT_TYPE", False)
        kinds = {ctl.MovementType.LINEAR: "linear", ctl.MovementType.ROTATORY: "rotation", ctl.MovementType.GONIOMETER: "rotation"}
        self._kind[i] = kind = kinds.get(movement, "unknown")
        self._driver[i] = self._get(i, "CHANNEL_TYPE", False)
        modes = modes_of(self._driver[i], bool(self.state(i) & SENSOR_PRESENT)) if kind != "unknown" else []
        move_mode = self._get(i, "MOVE_MODE", False)
        mode = {ctl.MoveMode.CL_ABSOLUTE: "closed_loop", ctl.MoveMode.SCAN_ABSOLUTE: "voltage", ctl.MoveMode.STEP: "step"}.get(move_mode)
        if modes and mode not in modes:  # another program left it in a mode we do not use (relative, waveform): take the first we know
            mode = modes[0]
            self.set_mode(i, mode)
        self._mode[i] = mode
        return {"type": kind, "modes": modes, "mode": mode}

    # (counts per unit, offset of the unit at count 0) of the mode
    def _scale(self, i):
        mode = self._mode[i]
        if mode == "closed_loop":
            return (1e9 if self._kind[i] == "rotation" else 1e6), 0.0  # n° per degree, pm per micrometer
        if mode == "voltage":
            return (1048575 / 120, -20.0) if self._driver[i] == SCANNER else (65535 / 100, 0.0)
        return 1.0, 0.0

    def position(self, i):
        if self._mode[i] == "step":
            return None  # no sensor in this mode: the driver counts the steps
        counts, offset = self._scale(i)
        return self._get(i, "POSITION" if self._mode[i] == "closed_loop" else "SCAN_POSITION") / counts + offset

    def target(self, i):
        if self._mode[i] == "step":
            return 0.0
        counts, offset = self._scale(i)
        return self._get(i, "TARGET_POSITION" if self._mode[i] == "closed_loop" else "SCAN_POSITION") / counts + offset

    def velocity(self, i):
        if self._mode[i] == "step":
            return float(self._get(i, "STEP_FREQUENCY", False))
        counts, _ = self._scale(i)
        return self._get(i, "MOVE_VELOCITY" if self._mode[i] == "closed_loop" else "SCAN_VELOCITY") / counts

    def set_mode(self, i, mode):
        ctl = self.ctl
        self._set(i, "MOVE_MODE", {"closed_loop": ctl.MoveMode.CL_ABSOLUTE, "voltage": ctl.MoveMode.SCAN_ABSOLUTE, "step": ctl.MoveMode.STEP}[mode], False)
        self._mode[i] = mode

    def move(self, i, position):
        counts, offset = self._scale(i)
        self.ctl.Move(self.handle, i, round((position - offset) * counts))

    def step(self, i, steps):
        self.ctl.Move(self.handle, i, int(steps))

    def set_velocity(self, i, velocity):
        if self._mode[i] == "step":
            self._set(i, "STEP_FREQUENCY", round(velocity), False)
        else:
            counts, _ = self._scale(i)
            self._set(i, "MOVE_VELOCITY" if self._mode[i] == "closed_loop" else "SCAN_VELOCITY", round(velocity * counts))

    def state(self, i):
        return self._get(i, "CHANNEL_STATE", False)

    def reference(self, i):
        self.ctl.Reference(self.handle, i)

    def calibrate(self, i):
        self.ctl.Calibrate(self.handle, i)

    def stop(self, i):
        self.ctl.Stop(self.handle, i)

    def close(self):
        self.ctl.Close(self.handle)


class Smaract(Device):
    profiles = [Positioner]

    locator: str = ""  # e.g. "usb:ix:0" or "network:sn:MCS2-00001234"; not needed when simulating
    simulate = False  # no hardware: stages that move at their velocity
    channel_count = 2  # with `simulate`: how many channels
    poll_s = 0.1  # how often the positions are read
    move_timeout_s = 120.0  # a move that lasts longer is stopped and fails

    state = {"simulated": False, "channels": []}

    def connect(self):
        self._hardware = _Simulated(self.channel_count) if self.simulate else self._open()
        self._stopped = [threading.Event() for _ in range(self._hardware.count)]
        self.state["simulated"] = self.simulate
        channels = []
        for i in range(self._hardware.count):
            info = self._hardware.info(i)
            if not info["modes"]:
                channels.append({"type": "unknown", "unit": "none", "target_position": None, "actual_position": None, "status": "unsupported"})
                continue
            channel = {"type": info["type"], "modes": info["modes"], "mode": info["mode"], "is_moving": False, "status": "ok"}
            channels.append(channel)
            self._read_mode(i, channel)
        self.state["channels"] = channels

    def _open(self):
        if not self.locator:
            raise ValueError("Set the option 'locator' (e.g. usb:ix:0), or 'simulate' to run without hardware")
        return _Hardware(self.locator)

    def _read_mode(self, i, channel):
        """Unit, target, position and velocity of the channel's current mode."""
        mode = channel["mode"]
        position = self._hardware.position(i)
        target = self._hardware.target(i) if mode != "step" else 0.0
        channel.update(unit=unit_of(channel["type"], mode), target_position=target, actual_position=target if position is None else position,
                       velocity=self._hardware.velocity(i))
        self._read_state(i, channel)

    def _read_state(self, i, channel):
        bits = self._hardware.state(i)
        channel["is_moving"] = bool(bits & (ACTIVELY_MOVING | REFERENCING | CALIBRATING))
        if "closed_loop" in channel["modes"]:
            channel["is_referenced"] = bool(bits & IS_REFERENCED)
        if channel["mode"] != "step":
            channel["actual_position"] = self._hardware.position(i)
        return channel["is_moving"]

    def _channel(self, channel):
        if not isinstance(channel, int) or isinstance(channel, bool) or not 0 <= channel < len(self.state["channels"]):
            raise ValueError(f"There is no channel {channel!r} (0 to {len(self.state['channels']) - 1})")
        if not self.state["channels"][channel].get("modes"):
            raise ValueError(f"Channel {channel} is not a positioner this driver can move")
        return self.state["channels"][channel]

    # --- actions ---------------------------------------------------------------------------------
    @action
    def set_mode(self, channel: int, mode: str):
        """closed_loop (micrometers or degrees, with the sensor), voltage (volts on the piezo) or step (single steps): one of the channel's modes."""
        state = self._channel(channel)
        if mode not in state["modes"]:
            raise ValueError(f"Invalid move mode '{mode}' (channel {channel} has {', '.join(state['modes'])})")
        with self.lock:
            self._hardware.set_mode(channel, mode)
            state["mode"] = mode
            self._read_mode(channel, state)

    @action
    def set_velocity(self, channel: int, velocity: float):
        """In the unit of the position per second; in step mode the step frequency (1 to 20000 steps per second)."""
        state = self._channel(channel)
        if velocity <= 0:
            raise ValueError("The velocity must be positive")
        if state["mode"] == "step" and not 1 <= velocity <= 20000:
            raise ValueError("The step frequency is 1 to 20000 steps per second")
        with self.lock:
            self._hardware.set_velocity(channel, velocity)
            state["velocity"] = self._hardware.velocity(channel)

    @action
    def set_position(self, channel: int, position: float):
        """Moves to a position in the unit of the mode and returns when the stage is there (step mode: to a step count since the mode was set)."""
        state = self._channel(channel)
        self._move(channel, state, position)

    @action
    def move_by(self, channel: int, distance: float):
        """Moves by a distance from the target (negative: backwards) and returns when the stage is there; step mode: a number of steps."""
        state = self._channel(channel)
        self._move(channel, state, state["target_position"] + distance)

    def _move(self, channel, state, position):
        mode = state["mode"]
        if mode == "voltage":
            low = -20.0 if self._driver_is_scanner(channel) else 0.0
            if not low <= position <= 100:
                raise ValueError(f"The piezo voltage is between {low:g} and 100 V")
        if mode == "step":
            steps = round(position - state["target_position"])
            if abs(steps) > 100000:
                raise ValueError("At most 100000 steps at a time")
            self._stopped[channel].clear()
            with self.lock:
                self._hardware.step(channel, steps)
            state["target_position"] = state["actual_position"] = state["target_position"] + steps  # no sensor: the count is all there is
        else:
            self._stopped[channel].clear()
            with self.lock:
                self._hardware.move(channel, position)
            state["target_position"] = position
        self._wait_until_done(channel)

    def _driver_is_scanner(self, channel):
        return getattr(self._hardware, "_driver", {}).get(channel) == SCANNER

    @action
    def home(self, channel: int):
        """Finds the reference mark of the stage (needs its sensor) and returns when it is done; then is_referenced is true."""
        state = self._channel(channel)
        if "closed_loop" not in state["modes"]:
            raise ValueError(f"Channel {channel} has no sensor, so it has no reference mark")
        self._stopped[channel].clear()
        with self.lock:
            self._hardware.reference(channel)
        self._wait_until_done(channel)
        with self.lock:
            if state["mode"] != "step":
                state["target_position"] = state["actual_position"] = self._hardware.position(channel)

    @action
    def calibrate(self, channel: int):
        """The one-time setup of a new positioner (or one moved to another channel): it moves the stage a little. Not needed again."""
        state = self._channel(channel)
        if "closed_loop" not in state["modes"]:
            raise ValueError(f"Channel {channel} has no sensor to calibrate")
        self._stopped[channel].clear()
        with self.lock:
            self._hardware.calibrate(channel)
        self._wait_until_done(channel)

    @action
    def stop(self, channel: int | None = None):
        """Stops one channel, or all of them, at once; a move in progress there fails with 'stopped'."""
        for i in ([channel] if channel is not None else [i for i, c in enumerate(self.state["channels"]) if c.get("modes")]):
            self._channel(i)
            self._stopped[i].set()
            with self.lock:
                self._hardware.stop(i)

    def _wait_until_done(self, channel):
        state, end = self.state["channels"][channel], time.monotonic() + self.move_timeout_s
        try:
            while True:
                with self.lock:
                    moving = self._read_state(channel, state)
                if self._stopped[channel].is_set():
                    raise InterruptedError(f"The move of channel {channel} was stopped")
                if not moving:
                    return
                if time.monotonic() > end:
                    with self.lock:
                        self._hardware.stop(channel)
                    raise TimeoutError(f"Channel {channel} did not arrive within {self.move_timeout_s:g} s; stopped")
                if not self.running:
                    raise RuntimeError("The device is shutting down")
                self.sleep(0.02)
        finally:
            with self.lock:
                self._read_state(channel, state)

    # --- background ------------------------------------------------------------------------------
    def run(self):
        failing = False
        while self.running:
            try:
                for i, state in enumerate(self.state["channels"]):
                    if not state.get("modes"):
                        continue
                    with self.lock:
                        self._read_state(i, state)
                    state["status"] = "ok"
                failing = False
            except Exception as e:
                if not failing:  # once, not ten times a second
                    self.log.warning("Could not read the positions: %s", e)
                failing = True
                for state in self.state["channels"]:
                    if state.get("modes"):
                        state["status"] = "error"
            self.sleep(self.poll_s)

    def close(self):
        if getattr(self, "_hardware", None):
            for i in range(self._hardware.count):
                try:
                    self._hardware.stop(i)
                except Exception:
                    pass
            self._hardware.close()
