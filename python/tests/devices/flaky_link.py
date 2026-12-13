"""A device without run() whose instrument link a test switches through a file: "off" (cannot be reached), "broken" (connect() fails
with a driver error), anything else works."""
from datetime import datetime
from pathlib import Path

from laborchestra import Device, action


class FlakyLink(Device):
    control_file: str
    state = {"count": 0}

    def _mode(self) -> str:
        path = Path(self.control_file)
        return path.read_text() if path.exists() else "on"

    def connect(self):
        if self._mode() == "off":
            raise ConnectionError("refused")
        if self._mode() == "broken":
            raise ValueError("the driver cannot read its configuration")

    @action
    def read(self) -> int:
        if self._mode() != "on":
            raise TimeoutError("no answer")
        self.state["count"] += 1
        return self.state["count"]

    @action
    def put_time(self):
        self.state["when"] = datetime.now()  # not a value the state can hold
