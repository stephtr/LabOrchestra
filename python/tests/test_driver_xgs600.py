"""The Agilent XGS-600 driver against its simulated controller, which answers the ASCII commands of the manual (no hardware, no server)."""

import importlib.util

import pytest

from helpers import ROOT
from laborchestra.worker import coerce_config


def controller(**config):
    spec = importlib.util.spec_from_file_location("agilent_xgs600", ROOT / "drivers" / "agilent_xgs600.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    device = module.AgilentXgs600()
    device._setup("gauges", coerce_config(module.AgilentXgs600, {"simulate": True, "poll_s": 0.05, "timeout_s": 0.2, **config}))
    return module, device


def test_boards_become_channels_with_the_manuals_sensor_codes_and_torr_becomes_mbar():
    module, device = controller(simulate_boards=["HFIG", "CNV", "IMG", "ANALOG"], address=5)
    assert [s["sensor"] for s in module.sensors(["10", "40", "3A", "4C", "FE", "FE"])] == ["I1", "T1", "T2", "I2", "T3", "T4"]
    assert module.reading("7.600E+02", "torr") == (pytest.approx(1013.25), "ok")
    assert module.reading("NOCBL", "mbar") == (None, "no sensor") and module.reading("P>MAX", "mbar") == (None, "overrange")
    device.connect()
    bus = device._port
    assert bus.received[:2] == ["#0501", "#0505"] and "#050F" in bus.received and "#0532I1" in bus.received and "#0542I1" in bus.received
    assert device.state["firmware"] == "01.30" and device.state["display_unit"] == "torr"
    channels = device.state["channels"]
    assert [(c["kind"], c["sensor"]) for c in channels] == [("hot_filament", "I1"), ("convection", "T1"), ("convection", "T2"),
                                                           ("inverted_magnetron", "I2"), ("analog", "T3"), ("analog", "T4")]
    assert all(c["status"] == "ok" for c in channels) and channels[0]["is_emission_on"] is True and channels[0]["is_degassing"] is False
    assert channels[0]["pressure"] == pytest.approx(1.333e-7, rel=0.6)  # the fake's 1e-7 Torr, in mbar
    device.set_display_unit("pa")
    assert "#0512" in bus.received and device.state["display_unit"] == "pa"
    assert device.state["channels"][0]["pressure"] == pytest.approx(1.333e-7, rel=0.6)  # still mbar


def test_emission_and_degas_are_switched_and_read_back():
    _, device = controller()
    device.connect()
    device.set_emission(0, False)
    assert device.state["channels"][0]["is_emission_on"] is False
    assert device.state["channels"][0]["pressure"] is None and device.state["channels"][0]["status"] == "off"
    with pytest.raises(ValueError, match="emission on"):
        device.set_degas(0, True)
    device.set_emission(0, True, filament=2)
    assert "#0033I1" in device._port.received and device.state["channels"][0]["status"] == "ok"
    device.set_degas(0, True)
    assert device.state["channels"][0]["is_degassing"] is True
    device.set_degas(0, False)
    assert device.state["channels"][0]["is_degassing"] is False
    with pytest.raises(ValueError, match="convection gauge"):
        device.set_emission(1, True)
    with pytest.raises(ValueError, match="filament is 1 or 2"):
        device.set_emission(0, True, filament=3)


def test_a_broken_filament_is_an_error_and_a_silent_controller_is_offline():
    _, device = controller(simulate_fault=True)
    device.connect()
    assert device.state["channels"][0]["pressure"] is None
    assert device.state["channels"][0]["status"] == "error: filament 1 open or cable disconnected (NOFIL1)"
    device._port.silent = True
    with pytest.raises(TimeoutError):  # the framework makes the device offline and reconnects
        device.run()
    _, device = controller()
    device.connect()
    device._port.lost = True
    with pytest.raises(ConnectionError):
        device.run()
    _, device = controller(simulate=False)
    with pytest.raises(ValueError, match="'port'"):
        device.connect()
