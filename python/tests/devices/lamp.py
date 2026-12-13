"""A light with one channel, for the tests of calling a channel without naming it."""
from laborchestra import Device, action


class Lamp(Device):
    state = {"channels": [{"power": 0.0, "is_on": False}], "stopped": None}

    @action
    def set_power(self, channel: int, power: float):
        self.state["channels"][channel]["power"] = power

    @action
    def stop(self, channel: int | None = None):
        """None: all channels."""
        self.state["stopped"] = "all" if channel is None else channel
