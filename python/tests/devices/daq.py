"""A DAQ device with two lists of channels (inputs and outputs of mounted profiles), for the tests of which list an action addresses."""
from laborchestra import Device, action
from laborchestra.profiles import AnalogInput, AnalogOutput


class Daq(Device):
    profiles = [AnalogInput.at("inputs"), AnalogOutput.at("outputs")]
    state = {
        "inputs": {"channels": [{"voltage": 0.1, "status": "ok", "range": 10.0}, {"voltage": 0.2, "status": "ok", "range": 10.0}]},
        "outputs": {"channels": [{"target_voltage": 0.0}]},
    }

    @action
    def set_range(self, channel: int, range: float):
        self.state["inputs"]["channels"][channel]["range"] = range

    @action
    def set_voltage(self, channel: int, voltage: float):
        self.state["outputs"]["channels"][channel]["target_voltage"] = voltage

    @action(channels="outputs")
    def ramp(self, channel: int, to: float):
        """An action of the driver's own: it says which list it addresses."""
        self.state["outputs"]["channels"][channel]["target_voltage"] = to

    @action
    def zero(self, channel: int):
        """Says nothing about its list: refused on a device with two."""
