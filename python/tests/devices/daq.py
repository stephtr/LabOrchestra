"""A DAQ device made of parts: inputs and outputs (each a profile with its own channels) and a shutter without channels; for the tests of
how parts, their actions and their channels are reached."""
from laborchestra import Device, Part, action
from laborchestra.profiles import AnalogInput, AnalogOutput


class Inputs(Part):
    profiles = [AnalogInput]
    state = {"channels": [{"voltage": 0.1, "status": "ok", "range": 10.0}, {"voltage": 0.2, "status": "ok", "range": 10.0}]}

    @action
    def set_range(self, channel: int, range: float):
        self.state["channels"][channel]["range"] = range


class Outputs(Part):
    profiles = [AnalogOutput]
    state = {"channels": [{"target_voltage": 0.0}]}

    @action
    def set_voltage(self, channel: int, voltage: float):
        self.state["channels"][channel]["target_voltage"] = voltage

    @action
    def ramp(self, channel: int, to: float):
        """An action of the driver's own on an output."""
        self.state["channels"][channel]["target_voltage"] = to


class Shutter(Part):
    persist = ["delay_ms"]
    state = {"is_open": False, "delay_ms": 0.0}

    @action
    def set_delay(self, delay_ms: float):
        self.state["delay_ms"] = delay_ms

    @action
    def set_open(self, is_open: bool):
        self.state["is_open"] = is_open


class Daq(Device):
    inputs = Inputs()
    outputs = Outputs()
    shutter = Shutter()
    state = {}

    @action
    def zero(self, channel: int):
        """Takes a channel, but the device has no channels of its own: refused."""

    @action
    def close_all(self):
        """An action of the device that reaches into its parts."""
        for output in self.outputs.state["channels"]:
            output["target_voltage"] = 0.0
        self.shutter.state["is_open"] = False
