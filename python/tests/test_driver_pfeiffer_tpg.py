"""drivers/pfeiffer_tpg.py against its own fake controller, which answers the mnemonics protocol (simulate)."""

import importlib.util
import logging
import threading

import pytest

from helpers import ROOT, wait_for
from laborchestra.worker import coerce_config

spec = importlib.util.spec_from_file_location("pfeiffer_tpg", ROOT / "drivers" / "pfeiffer_tpg.py")
tpg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tpg)


def gauge(**config):
    device = tpg.PfeifferTpg()
    device._setup("pressure", coerce_config(tpg.PfeifferTpg, {"simulate": True, "silence_s": 2.0, **config}))
    device.connect()
    device._port.line_s = 0.05
    return device


class Running:
    """run() in a thread, stopped at the end."""

    def __init__(self, device):
        self.device, self.thread = device, threading.Thread(target=device.run)

    def __enter__(self):
        self.thread.start()
        return self.device

    def __exit__(self, *exc):
        self.device._stop.set()
        self.thread.join(5)
        assert not self.thread.is_alive()


def test_a_tpg_36x_says_what_it_is_and_reports_gauges_relays_and_units():
    device = gauge(simulate_controller="TPG 362", refresh_s=0.2)
    state = device.state
    assert state["controller"] == "TPG 362" and state["serial_number"] == "44990000" and state["display_unit"] == "hPa"
    assert len(state["relays"]) == 4 and state["errors"] == []
    assert device._port.received[-1] == "COM,1"  # continuous mode
    with Running(device):
        wait_for(lambda: len(state["channels"]) == 2, 3, "readings")
        assert [(c["gauge"], c["is_on"], c["status"]) for c in state["channels"]] == [("PKR", True, "ok"), ("TPR", None, "ok")]
        assert 1e-7 < state["channels"][0]["pressure"] < 1e-5 and state["status"] == "ok"
        device._port.unit = 2  # someone sets Pa on the front panel: picked up at the next refresh, still mbar in the state
        wait_for(lambda: state["display_unit"] == "Pa", 3, "the unit to be read again")
        wait_for(lambda: device._port.reading(0)[1] > 1e-5, 1, "")  # the fake now sends Pa
        wait_for(lambda: 1e-7 < state["channels"][0]["pressure"] < 1e-5, 3, "pressures converted from Pa")


def test_a_gauge_is_switched_off_while_the_lines_come_and_a_pirani_is_refused():
    device = gauge()
    with Running(device):
        wait_for(lambda: len(device.state["channels"]) == 2, 3, "readings")
        device.set_gauge_on(0, False)
        assert device.state["channels"][0]["is_on"] is False and device._port.on[0] is False
        assert "SEN,1,0" in device._port.received
        wait_for(lambda: device.state["channels"][0]["status"] == "off", 3, "the lines to start again")  # continuous mode resumed
        assert device.state["channels"][0]["pressure"] is None and device.state["status"] == "ok"
        with pytest.raises(ValueError, match=r"Gauge 1 \(TPR\) cannot be switched"):
            device.set_gauge_on(1, False)
        with pytest.raises(ValueError, match="no gauge 5"):
            device.set_gauge_on(5, True)
        device.set_gauge_on(0, True)
        wait_for(lambda: device.state["channels"][0]["status"] == "ok", 3, "the gauge back on")


def test_the_controllers_errors_are_in_the_state_and_logged_once(caplog):
    device = gauge(simulate_fault=True, refresh_s=0.1)
    assert device.state["errors"] == ["gauge 2 (channel 1): error (filament rupture or no supply)"]
    with Running(device):
        wait_for(lambda: device.state["channels"] and device.state["channels"][1]["status"] == "error", 3, "readings")
        assert device.state["status"] == "check gauges"  # a gauge's error is the gauge's
        device._port.fault = False
        answer = device._port._answer_to
        device._port._answer_to = lambda cmd, args: "1" if cmd == "RES" else answer(cmd, args)  # the watchdog
        with caplog.at_level(logging.WARNING):
            wait_for(lambda: device.state["errors"] == ["watchdog has responded"], 3, "the new error list")
            wait_for(lambda: device.state["status"] == "controller error", 3, "")
            threading.Event().wait(0.5)  # several refreshes
    assert len([r for r in caplog.records if "watchdog" in r.getMessage()]) == 1


def test_the_maxigauge_is_asked_for_its_pressures_and_drops_empty_sockets_at_the_end():
    device = gauge(simulate_controller="TPG 256 A", channel_count=3, simulate_fault=True, poll_s=0.05)
    assert device.state["controller"] == "TPG 256 A" and "COM,1" not in device._port.received and "AYT" in device._port.received
    assert device.state["errors"] == ["gauge 2 (channel 1): error (measurement)"]
    assert len(device.state["relays"]) == 6
    with Running(device):
        wait_for(lambda: len(device.state["channels"]) == 3, 3, "readings")
    assert {"PR1", "PR6"} <= set(device._port.received)
    assert [c["gauge"] for c in device.state["channels"]] == ["PKR", "TPR", "IKR9"]
    assert device.state["channels"][1]["pressure"] is None and device.state["channels"][2]["status"] == "ok"


def test_a_single_gauge_tpg_261_has_one_channel():
    device = gauge(simulate_controller="TPG 261", channel_count=1)
    assert device.state["controller"] == "TPG 26x" and device.state["display_unit"] == "mbar"
    with Running(device):
        wait_for(lambda: device.state["channels"], 3, "readings")
    assert len(device.state["channels"]) == 1 and device.state["channels"][0]["gauge"] == "PKR"


def test_error_codes_follow_each_controllers_table():
    assert tpg.res_errors("TPG 362", "0") == []
    assert tpg.res_errors("TPG 362", "3,12") == [("FLASH error", False), ("gauge 2 (channel 1): identification error", True)]
    assert tpg.res_errors("TPG 26x", "3") == [("EPROM error", False)]
    assert tpg.res_errors("TPG 366", "19") == [("gauge 6 (channel 5): error (filament rupture or no supply)", True)]
    assert tpg.res_errors("TPG 361", "9,11") == [("display error", False), ("gauge error (filament rupture or no supply)", True)]
    assert tpg.maxigauge_errors("01024,04097") == [("gauge 2 (channel 1): identification error", True), ("watchdog has responded", False)]  # 4096: syntax, left out
    assert tpg.parse_gauge("noSEn") == (None, True) and tpg.parse_gauge("no Sensor ") == (None, True) and tpg.parse_gauge("noIDENT") == (None, False)
    assert tpg.parse_readings("0,1.2300E-07,5,2.0000E-02") == [("ok", 1.23e-07), ("no sensor", 0.02)]  # the manual's line format
