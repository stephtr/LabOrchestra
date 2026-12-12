# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
# title: SCPI RF generator (any make)
# category: source
"""Frequency, power and output of any RF generator with plain SCPI; network (port 5025).

An RF signal generator that speaks plain SCPI over a TCP socket (port 5025): Rohde & Schwarz SMA100B/SMB100, Keysight, Anritsu and others.

Commands used: ``FREQ``, ``POW``, ``OUTP`` and their queries, ``*IDN?``, ``SYST:ERR?``. The instrument is read back every `poll_s`, so
changes at its front panel show up. Frequency in Hz, power in dBm.

* The output is never switched on by a (re)start; only frequency and power are remembered (`persist`).
* If the instrument cannot be reached (cable, power, network) the device goes **offline** by itself and reconnects with backoff; the values
  keep what they were before.
* `simulate = True` runs a fake instrument on a real socket inside the driver: the same code path as to the hardware.
"""
from laborchestra import Device, action
from laborchestra.profiles import FrequencyGenerator
from laborchestra.testing import FakeScpiServer
from laborchestra.transport import Scpi, Tcp


class _FakeGenerator:
    def __init__(self):
        self.frequency, self.power, self.on = 1e6, -30.0, False
        self.server = FakeScpiServer(self.handle, idn="Simulated,SCPI-Generator,0,1.0")

    def handle(self, command: str):
        c = command.upper()
        if c == "FREQ?":
            return repr(self.frequency)
        if c == "POW?":
            return repr(self.power)
        if c == "OUTP?":
            return "1" if self.on else "0"
        if c.startswith("FREQ "):
            self.frequency = float(c[5:])
        elif c.startswith("POW "):
            self.power = float(c[4:])
        elif c.startswith("OUTP "):
            self.on = c[5:].strip() in ("ON", "1")
        return None


class ScpiFrequencyGenerator(Device):
    profiles = [FrequencyGenerator]

    host: str = ""  # address of the instrument (not needed when simulating)
    tcp_port: int = 5025
    simulate = False
    poll_s = 2.0
    timeout_s = 2.0
    frequency_range = [9e3, 6e9]  # Hz, checked before anything is sent
    power_range = [-120.0, 25.0]  # dBm
    persist = ["saved_frequency", "saved_power"]  # never whether the output is on

    state = {
        "simulated": False,
        "identity": None,
        "saved_frequency": None,
        "saved_power": None,
        "channels": [{"frequency": 0.0, "power": 0.0, "is_on": False}],
    }

    def connect(self):
        self.state["simulated"] = self.simulate
        host, port = self.host, self.tcp_port
        if self.simulate:
            if getattr(self, "_fake", None) is None:
                self._fake = _FakeGenerator()
            host, port = self._fake.server.host, self._fake.server.port
        elif not host:
            raise ValueError("Set the option 'host' (address of the generator), or 'simulate' to run without hardware")
        self._scpi = Scpi(Tcp(host, port, timeout=self.timeout_s))
        self._scpi.open()
        self.state["identity"] = self._scpi.idn()
        (low, high), (weakest, strongest) = self.frequency_range, self.power_range  # what the widget may offer (the profile's optional limits)
        self.state["channels"][0].update(frequency_min=low, frequency_max=high, power_min=weakest, power_max=strongest)
        with self.lock:  # restore what was chosen; the output is left alone
            if self.state["saved_frequency"] is not None:
                self._scpi.write(f"FREQ {self.state['saved_frequency']!r}")
            if self.state["saved_power"] is not None:
                self._scpi.write(f"POW {self.state['saved_power']!r}")
        self._read_back()

    def run(self):
        while self.running:
            if self.sleep(self.poll_s):
                break
            self._read_back()  # a lost connection raises here: the device goes offline and comes back by itself

    def close(self):
        scpi = getattr(self, "_scpi", None)
        if scpi:
            scpi.close()
        fake = getattr(self, "_fake", None)
        if fake and not self.running:
            fake.server.stop()
            self._fake = None

    def _read_back(self):
        with self.lock:
            s = self._scpi
            frequency, power, on = s.query_float("FREQ?"), s.query_float("POW?"), s.query("OUTP?").strip() in ("1", "ON")
        self.state["channels"][0].update(frequency=frequency, power=power, is_on=on)

    @action
    def simulate_connection_loss(self, seconds: float = 3.0):
        """Only when simulating: the fake instrument drops the connection and refuses new ones for a while (to see how the dashboard copes)."""
        if not self.simulate:
            raise ValueError("Only available with simulate = True")
        self._fake.server.refuse_for(seconds)
        self._fake.server.drop()

    def _check(self, channel: int):
        if channel != 0:
            raise ValueError("This generator has one output (channel 0)")

    @action
    def set_frequency(self, channel: int, frequency: float):
        """Hz."""
        self._check(channel)
        low, high = self.frequency_range
        if not low <= frequency <= high:
            raise ValueError(f"Frequency {frequency:g} Hz is outside {low:g} to {high:g} Hz")
        with self.lock:
            self._scpi.write(f"FREQ {frequency!r}")
            self._scpi.check_errors("FREQ")
        self.state["saved_frequency"] = frequency
        self._read_back()

    @action
    def set_power(self, channel: int, power: float):
        """dBm."""
        self._check(channel)
        low, high = self.power_range
        if not low <= power <= high:
            raise ValueError(f"Power {power:g} dBm is outside {low:g} to {high:g} dBm")
        with self.lock:
            self._scpi.write(f"POW {power!r}")
            self._scpi.check_errors("POW")
        self.state["saved_power"] = power
        self._read_back()

    @action
    def set_on(self, channel: int, is_on: bool):
        """Switches the output on or off."""
        self._check(channel)
        with self.lock:
            self._scpi.write("OUTP ON" if is_on else "OUTP OFF")
            self._scpi.check_errors("OUTP")
        self._read_back()
