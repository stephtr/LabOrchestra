"""A device whose instrument is off until a file exists (test of: the instrument cannot be reached when the device starts)."""
import os

from laborchestra import Device, action


class SwitchedOff(Device):
    switch_file: str
    state = {"value": 1.0}

    def connect(self):
        if not os.path.exists(self.switch_file):
            raise ConnectionError(f"Cannot connect to 10.0.0.9:5025: refused")

    def run(self):
        while self.running:
            self.sleep(0.1)

    @action
    def get_value(self) -> float:
        return self.state["value"]
