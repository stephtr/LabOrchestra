"""A light with one channel, for the tests of calling a channel without naming it."""
from laborchestra import Device, action


class Lamp(Device):
    state = {"channels": [{"power": 0.0, "is_on": False}], "stopped": None, "ramp_s": 0.0}

    @action
    def set_power(self, channel: int, power: float, ramp_s: float = 0.0):
        self.state["channels"][channel]["power"] = power
        self.state["ramp_s"] = ramp_s

    @action
    def stop(self, channel: int | None = None):
        """None: all channels."""
        self.state["stopped"] = "all" if channel is None else channel
