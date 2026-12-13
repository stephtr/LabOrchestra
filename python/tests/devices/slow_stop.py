"""Writes to a file what happens at a stop: run() ending, close() called (and whether run() had ended by then)."""

import time

from laborchestra import Device


class SlowStop(Device):
    marker: str
    stubborn: bool = False  # run() ignores the stop (a driver blocked in a call)

    state = {"pid": 0}

    def _write(self, text: str) -> None:
        with open(self.marker, "a") as f:
            f.write(text + "\n")

    def connect(self):
        import os

        self.state["pid"] = os.getpid()
        self._ended = False

    def run(self):
        if self.stubborn:
            while True:
                time.sleep(0.1)
        while self.running:
            self.sleep(0.1)
        time.sleep(0.3)  # a little cleanup of its own after the loop
        self._ended = True
        self._write("run ended")

    def close(self):
        self._write(f"close (run ended: {self._ended})")
