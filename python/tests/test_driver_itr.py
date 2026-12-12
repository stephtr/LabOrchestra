"""The Leybold ITR 90 driver against its simulated gauge, which sends and takes the frames of the manual (no hardware, no server)."""

import importlib.util
import threading
import time

import pytest

from helpers import ROOT, wait_for
from laborchestra.worker import coerce_config


def load():
    spec = importlib.util.spec_from_file_location("leybold_itr", ROOT / "drivers" / "leybold_itr.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def gauge(**config):
    module = load()
    device = module.LeyboldItr()
    device._setup("gauge", coerce_config(module.LeyboldItr, {"simulate": True, "interval_s": 0.05, "silence_s": 0.5, **config}))
    return module, device


class Running:
    def __init__(self, device):
        self.device, self.error = device, None
        self.thread = threading.Thread(target=self._run)

    def _run(self):
        try:
            self.device.run()
        except Exception as e:
            self.error = e

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.device._stop.set()
        self.thread.join(5)
        assert not self.thread.is_alive()


def test_frames_and_commands_are_those_of_the_manual():
    m = load()
    example = bytes([7, 5, 0, 0, 242, 48, 20, 10, 69])  # the manual's example: 1000 mbar; checksum 325 -> 69
    assert m.is_frame(example)
    d = m.decode(example)
    assert d["pressure"] == pytest.approx(1000.0) and d["status"] == "ok" and d["display_unit"] == "mbar" and d["sensor_type"] == 10
    assert m.DEGAS_ON == bytes([3, 16, 93, 148, 1]) and m.DEGAS_OFF == bytes([3, 16, 93, 105, 214])
    assert m.SET_UNIT["torr"] == bytes([3, 16, 62, 1, 79]) and m.STORE_UNIT == bytes([3, 32, 62, 62, 156])
    torr = m.decode(m.encode(1e-6, "torr"))  # a gauge set to Torr: the state is still mbar
    assert torr["display_unit"] == "torr" and torr["pressure"] == pytest.approx(1e-6, rel=1e-3)
    assert m.decode(m.encode(1e-6, "pa"))["pressure"] == pytest.approx(1e-6, rel=1e-3)
    broken = m.decode(m.encode(1e-6, error=0x80))
    assert broken["pressure"] is None and broken["status"] == "error: hot cathode (BA) error"
    poor = m.decode(m.encode(1e-6, error=0x50))  # the reading still counts
    assert poor["status"] == "ok" and poor["pressure"] == pytest.approx(1e-6, rel=1e-3) and poor["warning"] == "Pirani adjusted poorly"


def test_reads_past_noise_and_degasses_only_at_low_pressure():
    module, device = gauge()
    device.connect()
    device._transport.garbage = b"\x07\x05\x00" + b"\xff" * 20  # a cut frame and noise
    with Running(device):
        wait_for(lambda: device.state["channels"][0]["pressure"], 5, "a reading")
        assert device.state["channels"][0]["status"] == "ok" and device.state["simulated"] is True and device.state["sensor_type"] == 10
        device.start_degas()  # the fake sits at 2e-7 mbar
        assert device.state["is_degassing"] is True and device.state["emission"] == "degas"
        assert device._transport.received[-1] == module.DEGAS_ON
        device.stop_degas()
        assert device.state["is_degassing"] is False
        device.set_display_unit("torr")
        assert device.state["display_unit"] == "torr" and device.state["channels"][0]["pressure"] == pytest.approx(2e-7, rel=0.6)  # still mbar
        device._transport.base = 1e-3
        wait_for(lambda: device.state["channels"][0]["pressure"] > 1e-4, 5, "a high pressure")
        with pytest.raises(ValueError, match="below 7.2e-06 mbar"):
            device.start_degas()
        with pytest.raises(ValueError, match="mbar, torr, pa"):
            device.set_display_unit("psi")


def test_a_gauge_error_is_none_with_its_reason():
    _, device = gauge(simulate_fault=True)
    device.connect()
    assert device.state["channels"] == [{"pressure": None, "status": "error: hot cathode (BA) error"}]


def test_a_silent_gauge_or_a_lost_port_makes_the_device_offline():
    _, device = gauge()
    device.connect()
    device._transport.silent = True
    started = time.monotonic()
    with pytest.raises(TimeoutError, match="No data"):  # the framework makes the device offline and reconnects
        device.run()
    assert time.monotonic() - started < 3
    _, device = gauge()
    device.connect()
    device._transport.lost = True
    with pytest.raises(ConnectionError):
        device.run()
    _, device = gauge(simulate=False)
    with pytest.raises(ValueError, match="'port'"):
        device.connect()
