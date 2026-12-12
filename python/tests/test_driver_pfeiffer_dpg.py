"""drivers/pfeiffer_dpg.py against its own fake RS-485 bus, which answers the Pfeiffer Vacuum protocol (simulate)."""

import importlib.util
import logging
import threading

import pytest

from helpers import ROOT, wait_for
from laborchestra.transport import ConnectionLost
from laborchestra.worker import coerce_config

spec = importlib.util.spec_from_file_location("pfeiffer_dpg", ROOT / "drivers" / "pfeiffer_dpg.py")
dpg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dpg)


def gauges(**config):
    device = dpg.PfeifferDpg()
    device._setup("gauges", coerce_config(dpg.PfeifferDpg, {"simulate": True, "gauges": [1, 2], "poll_s": 0.05, "timeout_s": 0.2, "pause_s": 0.0, **config}))
    device.connect()
    return device


def run_until(device, condition, timeout=5):
    thread = threading.Thread(target=device.run)
    thread.start()
    try:
        wait_for(condition, timeout, "the driver to publish")
    finally:
        device._stop.set()
        thread.join(5)
    assert not thread.is_alive()


def test_telegrams_and_numbers_are_those_of_the_manual():
    assert dpg.telegram(1, dpg.PRESSURE) == "0010074002=?106"  # DPG 202 manual: read the pressure of the gauge at address 1
    assert dpg.answer("0011074006100023025") == (1, 740, "100023")  # and its reply
    assert dpg.decode("expo", "100023") == 1000.0
    assert dpg.decode("expo", "104223") == pytest.approx(1.042e3) and dpg.decode("expo", "750015") == pytest.approx(7.5e-5)  # MPT 200 manual
    assert dpg.encode("expo", 7.5e-5) == "750015" and dpg.encode("expo", 1000) == "100023" and dpg.encode("expo", 9.9996e-3) == "100018"
    assert dpg.encode("bool_new", True) == "1" and dpg.decode("bool_new", "0") is False


def test_gauges_on_one_bus_are_read_and_a_missing_one_does_not_stop_the_others(caplog):
    device = gauges(gauges=[1, 2, 5])
    del device._ports["simulated"].gauges[5]  # the gauge at address 5 is unplugged
    with caplog.at_level(logging.WARNING):
        device._found[2] = False
        device._look_for(2)
        device._look_for(2)  # asked again later: not logged again
    first, second, missing = device.state["channels"]
    assert len(set(map(id, device._ports.values()))) == 1  # one transport for the bus
    assert first["gauge"] == "MPT200" and first["software_version"] == "010100" and first["is_on"] is True and first["status"] == "ok"
    assert 1e-7 < first["pressure"] < 1e-5  # hPa = mbar
    assert second["gauge"] == "PPT200" and second["is_on"] is None  # a Pirani/piezo gauge has no sensor to switch
    assert missing["status"] == "not connected: no answer at address 5" and missing["pressure"] is None
    assert device.state["status"] == "check gauges"
    assert len([r for r in caplog.records if "address 5" in r.getMessage()]) == 1


def test_a_gauge_error_makes_the_reading_none_and_a_garbled_reply_is_asked_again():
    device = gauges(simulate_fault=True)
    bus = next(iter(device._ports.values()))
    bus.garble = 1
    run_until(device, lambda: device.state["channels"][1]["status"].startswith("error"))
    channel = device.state["channels"][1]
    assert channel == {**channel, "pressure": None, "status": "error: Err001 (defective gauge)", "error_code": "Err001"}
    assert device.state["channels"][0]["status"] == "ok" and bus.garble == 0


def test_switching_a_sensor_and_refusing_a_gauge_without_one():
    device = gauges()
    device.set_gauge_on(0, False)
    assert device.state["channels"][0]["is_on"] is False
    assert "0011004101" in "".join(device._ports["simulated"].received)  # address 1, set, parameter 041, one character
    device.set_gauge_on(0, True)
    assert device.state["channels"][0]["is_on"] is True
    with pytest.raises(ValueError, match=r"Gauge 1 \(PPT200\) has no sensor"):
        device.set_gauge_on(1, True)
    with pytest.raises(ValueError, match="no gauge 7"):
        device.set_gauge_on(7, True)


def test_a_lost_port_makes_the_device_offline_and_no_port_says_what_to_set():
    device = gauges()
    next(iter(device._ports.values())).lost = True
    with pytest.raises(ConnectionLost):
        device.run()
    device = dpg.PfeifferDpg()
    device._setup("gauges", coerce_config(dpg.PfeifferDpg, {}))
    with pytest.raises(ValueError, match="'port'"):
        device.connect()
