"""The Toptica iBeam smart driver against its simulated laser (the real command set, bytes in and out), without a server."""

import importlib.util
import time

import pytest

from helpers import ROOT
from laborchestra._channels import name_channels
from laborchestra._state import plain
from laborchestra.profiles import Laser, check_state
from laborchestra.transport import ConnectionLost
from laborchestra.worker import coerce_config


def laser(**config):
    spec = importlib.util.spec_from_file_location("toptica_ibeam_smart", ROOT / "drivers" / "toptica_ibeam_smart.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    device = module.TopticaIbeamSmart()
    device._setup("laser", coerce_config(module.TopticaIbeamSmart, {"simulate": True, "min_interval_s": 0.0, **config}))
    device.connect()
    return module, device


def fits(device):
    state = plain(device.state)
    name_channels(state)
    return check_state(Laser, state)


def test_replies_are_read_as_the_laser_sends_them():
    from laborchestra._load import load_file

    module = load_file(ROOT / "drivers" / "toptica_ibeam_smart.py", "lab_test_ibeam")
    assert module.reply_lines(" sh pow\r\nPIC  = 001234 uW  \r\n", "sh pow") == ["PIC  = 001234 uW"]  # echo and the prompt's space dropped
    assert module.quantity(["PIC  = 001234 uW"], "PIC") == pytest.approx(1.234e-3)
    assert module.quantity(["Pmax: 100 mW"], "Pmax") == pytest.approx(0.1) and module.quantity(["TEMP = 24.5 C"], "TEMP") == 24.5
    assert module.levels(["CH1, PWR: 0.500 mW", "CH2, PWR: 12.000 mW"]) == {1: pytest.approx(5e-4), 2: pytest.approx(0.012)}
    assert module.reply_lines("%SYS-I-077, info\r\nON\r\n[OK]\r\n", "sta la") == ["ON"]  # information, and [OK] of prompt off
    with pytest.raises(ValueError, match="%SYS-W-027, unknown command"):
        module.reply_lines("%SYS-W-027, unknown command\r\n", "sta ext")
    assert module.wavelength_of("iBEAM-SMART-640-S-A3-12345") == 640 and module.wavelength_of("iBEAM-SMART-CD-405HP4X") == 405


def test_connect_only_reads_power_in_watts_and_refusals():
    module, device = laser()
    fake = device._fake
    try:
        sent = [c for c in fake.commands if c]
        assert sent[:5] == ["prom on", "echo off", "talk usual", "ver", "id"]  # the line settings, then only queries
        assert not any(c.startswith(("la ", "en ", "di ", "ch ", "fine ")) for c in sent) and fake.emission is False
        ch = device.state["channels"][0]
        assert (ch["is_on"], ch["power_max"], ch["wavelength"], ch["status"]) == (False, 0.15, 640.0, "ok")
        assert device.state["serial_number"].startswith("iBEAM-SMART-640") and device.state["simulated"] is True
        assert device.state["is_bias_on"] is True and device.state["bias_power"] == pytest.approx(1e-4)
        assert fits(device) == []

        device.set_power(0, 0.0125)  # W in, mW to the laser, W back
        assert fake.commands[-10] == "ch 2 pow 12.500" and ch["target_power"] == pytest.approx(0.0125)
        device.set_on(0, True)
        assert "la on" in fake.commands and ch["is_on"] is True
        assert ch["actual_power"] == pytest.approx(0.0126) and ch["actual_current"] == pytest.approx(0.046)  # with the bias
        device.set_bias(False)
        assert device.state["is_bias_on"] is False and ch["actual_power"] == pytest.approx(0.0125) and fits(device) == []

        count = len(fake.commands)
        with pytest.raises(ValueError, match="outside 0 to 0.15 W"):
            device.set_power(0, 0.2)
        with pytest.raises(ValueError, match="channel 0 only"):
            device.set_on(1, True)
        assert len(fake.commands) == count  # refused before anything was sent

        device.set_on(0, False)
        device.simulate_key_open(True)
        with pytest.raises(ValueError, match="laser enable \\(key\\) is off"):  # the laser's own reason
            device.set_on(0, True)
        assert ch["is_on"] is False
        device.simulate_key_open(False)

        device.set_low_coherence(True)  # the old driver's setting: channel 1 alone, FINE on; power 0 until set again
        assert device.state["low_coherence"] is True and device.state["is_fine_on"] is True and ch["target_power"] == 0.0
        assert "fine a 89.8" in fake.commands and fake.enabled == {1: True, 2: False}
        device.set_power(0, 0.005)
        assert fake.commands[-10] == "ch 1 pow 5.000" and ch["target_power"] == pytest.approx(0.005)
        with pytest.raises(ValueError, match="low-coherence"):
            device.set_bias(True)

        device.close()  # a restart: emission and the setting stay as they were, the state finds them again
        fake.emission = True
        device.connect()
        assert device.state["channels"][0]["is_on"] is True and device.state["low_coherence"] is True and fake.emission is True
    finally:
        device.close()


def test_a_lost_port_is_a_lost_connection():
    module, device = laser()
    try:
        device.simulate_connection_loss(0.3)
        with pytest.raises(ConnectionLost):
            device._poll()  # in run(): the device goes offline and connects again
        with pytest.raises(ConnectionLost):
            device.connect()  # still unplugged
        time.sleep(0.35)
        device.connect()
        assert device.state["channels"][0]["status"] == "ok"
    finally:
        device.close()


def test_without_a_port_it_says_what_to_set():
    spec = importlib.util.spec_from_file_location("toptica_ibeam_smart", ROOT / "drivers" / "toptica_ibeam_smart.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    device = module.TopticaIbeamSmart()
    device._setup("laser", coerce_config(module.TopticaIbeamSmart, {}))
    with pytest.raises(ValueError, match="Set the option 'port'"):
        device.connect()
