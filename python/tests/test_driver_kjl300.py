"""The KJLC 300 convection gauge driver against its simulated bus, which answers the commands of the manual (no hardware, no server)."""

import importlib.util
import threading

import pytest

from helpers import ROOT, wait_for
from laborchestra.worker import coerce_config


def gauges(**config):
    spec = importlib.util.spec_from_file_location("kjlc_300", ROOT / "drivers" / "kjlc_300.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    device = module.Kjlc300()
    device._setup("convection", coerce_config(module.Kjlc300, {"simulate": True, "poll_s": 0.05, "timeout_s": 0.2, **config}))
    return module, device


def run_until(device, condition):
    thread = threading.Thread(target=device.run)
    thread.start()
    try:
        wait_for(condition, 5, "the driver to publish")
    finally:
        device._stop.set()
        thread.join(5)
    assert not thread.is_alive()


def test_commands_are_those_of_the_manual_and_torr_becomes_mbar():
    module, device = gauges(addresses=[1, 0x50])
    assert module.command(1, "RD") == "#01RD" and module.command(0x50, "RD") == "#50RD"  # SA20 example: offset 2, address 0 -> 0x20
    assert module.torr_text(760 * module.TORR) == "7.60E+02"  # the manual's span example
    m = module.REPLY.fullmatch("*01 7.60E+02")
    assert m.group(2) == "01" and float(m.group(3)) * module.TORR == pytest.approx(1013.25)
    device.connect()
    assert [c["firmware"] for c in device.state["channels"]] == ["05041-00", "05041-00"]
    run_until(device, lambda: all(c["status"] == "ok" for c in device.state["channels"]))
    bus = device._port
    assert "#01RD" in bus.received and "#50RD" in bus.received
    assert device.state["channels"][0]["pressure"] == pytest.approx(1e-2 * module.TORR, rel=0.6)  # the fake's 1e-2 Torr, in mbar


def test_calibration_sends_torr_and_refuses_what_is_out_of_range():
    module, device = gauges()
    device.connect()
    device.calibrate_atmosphere(0, 1013.25)
    assert device._port.received[-2] == "#01TS7.60E+02" and device._port.span[1] == 760.0
    device.calibrate_vacuum(0)
    assert "#01TZ0.00E+00" in device._port.received
    with pytest.raises(ValueError, match="0 to 1333 mbar"):
        device.calibrate_atmosphere(0, 2000)
    with pytest.raises(ValueError, match="no channel 3"):
        device.calibrate_vacuum(3)


def test_a_silent_gauge_is_an_error_on_its_channel_and_no_answer_at_all_is_offline():
    _, device = gauges(addresses=[1, 2], simulate_fault=True)
    device.connect()
    run_until(device, lambda: device.state["channels"][0]["status"] == "ok")
    assert device.state["channels"][1]["pressure"] is None and device.state["channels"][1]["status"] == "error: no answer at address 2"
    device._port.silent.add(1)
    device._stop.clear()
    with pytest.raises(TimeoutError, match="No gauge answers"):  # the framework makes the device offline and reconnects
        device.run()
    _, device = gauges()
    device.connect()
    device._port.lost = True
    with pytest.raises(ConnectionError):
        device.run()
    _, device = gauges(simulate_fault=True)
    with pytest.raises(TimeoutError):  # a gauge that is off at start: offline, not an error
        device.connect()
    _, device = gauges(simulate=False)
    with pytest.raises(ValueError, match="'port'"):
        device.connect()
