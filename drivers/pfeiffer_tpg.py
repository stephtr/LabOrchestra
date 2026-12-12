# /// script
# requires-python = ">=3.11"
# dependencies = ["pyserial"]
# ///
# title: Pfeiffer TPG 26x / 36x gauge controller
# category: vacuum
"""Pfeiffer vacuum gauge controller on a serial port: SingleGauge and DualGauge TPG 261, 262, 361, 362, and the TPG 366 (six
gauges); they share the commands used here (`RES`, `UNI`, `COM`). Not the MaxiGauge TPG 256 A, which has no continuous mode.
Pressures are in mbar (the controller's unit 0, or 4 = hPa, which is the same number).

The controller is put into continuous mode and then sends one line per second, `status,pressure,status,pressure,...`, one
pair per gauge. A reading that is not valid (under range, over range, error, gauge off) is `None` with the status saying why,
never 0. Sockets without a gauge at the end of the line (the second pair of a TPG 261) are left out; an empty socket between
two gauges stays a channel with the status "no sensor", so the numbering does not change. If the controller falls silent the
driver says so once and starts it again."""

import math
import random
import time

from laborchestra import Device
from laborchestra.profiles import PressureSensor
from laborchestra.transport import ConnectionLost, Serial, TransportError, TransportTimeout

STATUS = ["ok", "underrange", "overrange", "error", "off", "no sensor", "identification error"]
ACK, NAK, ENQ = "\x06", "\x15", b"\x05"
# The controller's serial line: 9600 8N1, commands end with CR LF, and so do its lines. It needs a moment between a command and the
# ENQ that asks for its answer.
LINE = dict(timeout=2.0, termination="\r\n", read_termination="\n", min_interval=0.05)


class PfeifferTpg(Device):
    profiles = [PressureSensor]

    port: str = ""  # e.g. "COM4"; not needed when simulating
    option_choices = {"port": "serial_ports"}  # the dialog for adding the device offers the serial ports
    simulate = False  # no hardware: pressures that drift and wiggle
    channel_count = 2  # with `simulate`: how many gauges; with hardware the controller says
    silence_s = 5.0  # no line for this long: the controller is started again
    simulate_fault = False  # with `simulate`: gauge 2 reports an error, to see how the dashboard copes

    state = {"simulated": False, "status": "starting", "channels": []}

    # --- the serial line -------------------------------------------------------------------------
    def _open_port(self):
        return Serial(self.port, 9600, **LINE)

    def _send(self, command: str) -> None:
        """A command, which the controller acknowledges (ACK) or refuses (NAK)."""
        self._port.flush_input()  # continuous lines that nobody read
        answer = self._port.query(command)
        if answer == NAK:
            raise OSError(f"The controller refused '{command}': {self._request(None)}")
        if answer != ACK:
            raise OSError(f"The controller answered '{command}' with {answer!r}")

    def _request(self, command: str | None) -> str:
        """The answer to a command: the controller sends it after an ENQ."""
        if command is not None:
            self._send(command)
        self._port.write_raw(ENQ)
        return self._port.read().strip()

    def _start_controller(self) -> None:
        # The controller may already be sending when we connect, and then the answer to the reset arrives late: try again.
        last = None
        for _ in range(3):
            try:
                self._request("RES")
                unit = int(self._request("UNI"))
                if unit not in (0, 4):  # mbar, hPa
                    raise ValueError(f"The controller shows pressures in unit {unit}; set it to mbar or hPa")
                self._send("COM,1")  # continuous mode
                return
            except (ValueError, ConnectionLost):
                raise  # a lost port makes the device offline; it reconnects by itself
            except Exception as e:
                last = e
        raise OSError(f"The pressure controller does not start ({last})")

    # --- device ----------------------------------------------------------------------------------
    def connect(self):
        self.state["simulated"] = self.simulate
        if self.simulate:
            return
        if not self.port:
            raise ValueError("Set the option 'port' (e.g. COM4), or 'simulate' to run without hardware")
        self._port = self._open_port().open()
        self._start_controller()

    def _publish(self, readings):
        """readings: [(status, pressure)]; a pressure only counts when the status is ok. Empty sockets at the end are no channels."""
        while len(readings) > 1 and readings[-1][0] == "no sensor":
            readings = readings[:-1]
        self.state["channels"] = [{"pressure": p if s == "ok" else None, "status": s} for s, p in readings]
        self.state["status"] = "ok" if all(s in ("ok", "no sensor") for s, _ in readings) else "check gauges"

    def _parse(self, line: str):
        fields = line.split(",")
        if len(fields) < 2 or len(fields) % 2:
            raise ValueError(f"Unexpected line from the controller: {line!r}")
        return [(STATUS[int(s)] if 0 <= int(s) < len(STATUS) else f"status {s}", float(p)) for s, p in zip(fields[::2], fields[1::2])]

    def run(self):
        if self.simulate:
            return self._run_simulated()
        silent_since, complained = time.monotonic(), False
        while self.running:
            try:
                self._publish(self._parse(self._port.read(0.25).strip()))  # short waits keep stopping responsive; a partial line is kept
                silent_since, complained = time.monotonic(), False
                continue
            except TransportTimeout:
                if not self.running:
                    break
            except ValueError as e:
                self.log.warning("%s", e)
                continue
            if time.monotonic() - silent_since > self.silence_s:
                if not complained:  # say it once, not at every attempt
                    self.log.warning("The controller is silent; starting it again")
                    complained = True
                    self.state["status"] = "no data"
                    self.state["channels"] = [{"pressure": None, "status": "error"} for _ in self.state["channels"]]
                try:
                    self._start_controller()
                except ConnectionLost:
                    raise
                except OSError as e:
                    self.log.debug("%s", e)
                    self.sleep(1)
                silent_since = time.monotonic()

    def _run_simulated(self):
        start = time.monotonic()
        while self.running:
            t = time.monotonic() - start
            readings = []
            for i in range(self.channel_count):
                if self.simulate_fault and i == 1:
                    readings.append(("error", 0.0))
                else:
                    readings.append(("ok", 1e-6 * 10 ** (i + 0.3 * math.sin(t / 30 + i)) * (1 + random.gauss(0, 0.01))))
            self._publish(readings)
            self.sleep(1)

    def close(self):
        if not self.simulate and getattr(self, "_port", None):
            try:
                self._port.write("COM,0")  # back to polling, as the controller expects after a program
            except TransportError:
                pass  # the port is gone already
            finally:
                self._port.close()
