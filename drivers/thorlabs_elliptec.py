# /// script
# requires-python = ">=3.11"
# dependencies = ["elliptec>=0.1,<0.2"]  # what the driver expects of its replies was read in this version
# ///
# title: Thorlabs Elliptec stages
# category: motion
"""Thorlabs Elliptec stages (rotation, linear, slider) on one serial bus. A slider is a channel of type "discrete" in the state (the Positioner profile).

The bus is slow, times out when it is asked too often, and times out now and then even when it is not. That is why the
positions are read only every `poll_seconds` (20 s), and why every access is tried `attempts` times before it counts as
failed. Moves are absolute and reads change nothing, so trying again is safe. The reply to a move says where the stage
is, so after a move the actual position is known without asking the bus again."""

import time

from laborchestra import Device, action
from laborchestra.profiles import Positioner

KINDS = ("rotation", "linear", "slider")
UNIT = {"rotation": "deg", "linear": "um", "slider": "slot"}  # what the state has (the Positioner profile)
STATE_TYPE = {"rotation": "rotation", "linear": "linear", "slider": "discrete"}  # Thorlabs' word for the kind -> the profile's
SCALE = {"rotation": 1.0, "linear": 1000.0, "slider": 1.0}  # the library speaks mm for linear stages; the state has micrometers


class _Simulated:
    """Stands in for an axis when `simulate` is on: moves a little later and gets there. With `timeouts`, every access times
    out that many times in a row first, like a bus that is having a bad day."""

    def __init__(self, timeouts):
        self.position, self.timeouts, self._left = 0.0, timeouts, timeouts

    def _access(self):
        if self._left > 0:
            self._left -= 1
            raise TimeoutError("simulated timeout")
        self._left = self.timeouts

    def read(self):
        self._access()
        return self.position

    def move(self, target):
        self._access()
        time.sleep(0.05)
        self.position = float(target)
        return self.position

    def home(self):
        self._access()
        time.sleep(0.05)
        self.position = 0.0


class _Axis:
    """One axis of the real controller."""

    def __init__(self, library, controller, kind, address):
        cls, quantity = {"rotation": (library.Rotator, "angle"), "linear": (library.Linear, "distance"), "slider": (library.Slider, "slot")}[kind]
        motor = cls(controller, address, False)
        self._motor = motor
        # only the methods of this kind: a Rotator has no get_distance
        self._read = getattr(motor, f"get_{quantity}")
        self._move = getattr(motor, f"set_{quantity}")

    def read(self):
        return self._position(self._read())

    def move(self, target):
        return self._position(self._move(target))

    def home(self):
        if self._motor.home() is None:  # replies with a status, not a position: read it afterwards
            raise TimeoutError("no reply to the homing (the bus timed out)")

    @staticmethod
    def _position(reply):
        # the library raises nothing when the bus times out or the stage answers with a status instead: it returns None
        if reply is None:
            raise TimeoutError("no position in the reply (the bus timed out, or the stage answered with an error status)")
        return reply


class ThorlabsElliptec(Device):
    """Elliptec stages on one bus. Positions are degrees (rotation), micrometers (linear) or the slot number (slider)."""

    profiles = [Positioner]

    port: str = ""  # e.g. "COM3"; not needed when simulating
    option_choices = {"port": "serial_ports"}  # the dialog for adding the device offers the serial ports
    channels = [{"type": "rotation", "address": "0"}]  # one entry per stage, in the order of the channels below
    simulate = False  # no hardware: the stages move instantly
    poll_seconds = 20.0  # how often the actual positions are read; the bus times out when it is asked too often
    attempts = 3  # tries per access before it counts as failed
    retry_delay_s = 0.2
    simulate_timeouts = 0  # with `simulate`: every access times out this many times first (to see how the dashboard copes)

    state = {"simulated": False, "timeouts": 0, "channels": []}  # timeouts: failed attempts since the start, a sign of the bus' health

    def connect(self):
        bad = [c for c in self.channels if c.get("type") not in KINDS]
        if bad:
            raise ValueError(f"A channel needs a type of {', '.join(KINDS)}: {bad}")
        if self.simulate:
            self._axes = [_Simulated(self.simulate_timeouts) for _ in self.channels]
        else:
            if not self.port:
                raise ValueError("Set the option 'port' (e.g. COM3), or 'simulate' to run without hardware")
            import elliptec

            controller = elliptec.Controller(self.port, debug=False)
            self._axes = [_Axis(elliptec, controller, c["type"], c["address"]) for c in self.channels]
        self.state["simulated"] = self.simulate
        positions = [self._attempt(f"Channel {i}: reading the position", axis.read) * SCALE[c["type"]] for i, (c, axis) in enumerate(zip(self.channels, self._axes))]
        self.state["channels"] = [
            {"type": STATE_TYPE[c["type"]], "unit": UNIT[c["type"]], "target_position": p, "actual_position": p, "status": "ok"} for c, p in zip(self.channels, positions)
        ]

    def _attempt(self, what, access):
        """Run one access to the bus, trying again when it fails (the bus times out now and then)."""
        for attempt in range(1, self.attempts + 1):
            try:
                return access()
            except Exception as e:
                self.state["timeouts"] += 1
                self.log.debug("%s failed (attempt %d of %d): %s", what, attempt, self.attempts, e)
                if attempt == self.attempts or self.sleep(self.retry_delay_s):  # the sleep says True when we are stopping
                    raise

    def _channel(self, channel: int) -> dict:
        if not 0 <= channel < len(self._axes):
            raise ValueError(f"There is no channel {channel} (0 to {len(self._axes) - 1})")
        return self.state["channels"][channel]

    @action
    def set_position(self, channel: int, position: float):
        """Move a channel and wait until it got there; the actual position is the one the stage reports back."""
        state = self._channel(channel)
        if state["type"] == "discrete" and position != int(position):
            raise ValueError(f"Channel {channel} is a slider: its position is a slot number, a whole number (not {position})")
        state["target_position"] = position
        try:
            with self.lock:
                axis = self._axes[channel]
                scale = SCALE[self.channels[channel]["type"]]
                state["actual_position"] = self._attempt(f"Channel {channel}: move", lambda: axis.move(position / scale)) * scale
            state["status"] = "ok"
        except Exception:
            state["status"] = "error"
            raise

    @action
    def home(self, channel: int):
        """Moves a channel to its home position (0) and returns when it is there."""
        state = self._channel(channel)
        state["target_position"] = 0.0
        try:
            with self.lock:
                axis = self._axes[channel]
                self._attempt(f"Channel {channel}: homing", axis.home)
                state["actual_position"] = self._attempt(f"Channel {channel}: reading the position", axis.read) * SCALE[self.channels[channel]["type"]]
            state["status"] = "ok"
        except Exception:
            state["status"] = "error"
            raise

    @action
    def update_positions(self):
        """Read the actual positions of all channels (one bus access per channel: do not call this often)."""
        with self.lock:
            for i, (state, axis) in enumerate(zip(self.state["channels"], self._axes)):
                try:
                    state["actual_position"] = self._attempt(f"Channel {i}: reading the position", axis.read) * SCALE[self.channels[i]["type"]]
                    state["status"] = "ok"
                except Exception as e:  # all attempts failed
                    if state["status"] != "error":  # say it once, not at every poll
                        self.log.warning("Channel %d: could not read the position (%d attempts): %s", i, self.attempts, e)
                    state["status"] = "error"

    def run(self):
        while self.running:
            self.update_positions()
            self.sleep(self.poll_seconds)
