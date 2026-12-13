"""Light Conversion PHAROS driver (drivers/light_conversion_pharos.py) against its fake PHAROS Supervisor REST server (real HTTP on a
loopback port). No laser here."""

import pytest

from helpers import ROOT
from laborchestra._channels import name_channels
from laborchestra._load import load_file
from laborchestra._state import plain
from laborchestra.profiles import Laser, check_state
from laborchestra.worker import coerce_config


def pharos(**config):
    driver = load_file(ROOT / "drivers" / "light_conversion_pharos.py", "lab_test_pharos")
    fake = driver.LightConversionPharos._fake = driver.FakePharos()
    device = driver.LightConversionPharos()
    device._setup("pharos", coerce_config(driver.LightConversionPharos, {"simulate": True, "timeout_s": 0.5, **config}))
    return driver, fake, device


def test_pharos_output_power_divider_and_bursts_through_the_rest_api():
    driver, fake, device = pharos()
    fake.divider, fake.attenuator, fake.pp_enabled = 4, 30.0, False
    device.connect()
    assert [c for c in fake.calls if c[0] != "GET"] == []  # connecting only reads
    channel = device.state["channels"][0]
    pulses = channel["pulses"]
    assert (channel["is_on"], channel["target_power"], channel["power_unit"], channel["status"]) == (False, 30.0, "%", "ok")
    assert (pulses["mode"], pulses["modes"], pulses["divider"], pulses["repetition_rate"]) == ("continuous", ["continuous", "burst", "external"], 4, 50e3)
    assert device.state["laser_state"] == "operational" and device.state["amplifier_rate"] == 200e3
    state = plain(device.state)
    name_channels(state)
    assert check_state(Laser, state) == []

    device.set_on(0, True)  # continuous: the pulse picker is enabled too
    assert fake.output_enabled and fake.pp_enabled and channel["is_on"] and channel["is_shutter_open"]
    device.set_power(0, 80)
    assert fake.attenuator == 80 and channel["target_power"] == 80 and channel["actual_power"] == pytest.approx(6 / 4 * 0.8)
    device.set_divider(0, 10)
    assert fake.divider == 10 and pulses["divider"] == 10 and pulses["repetition_rate"] == 20e3

    device.set_burst_size(0, 5)
    assert fake.pulse_count == 0  # told when burst mode is chosen
    device.set_pulse_mode(0, "burst")
    assert (fake.pulse_count, fake.pp_enabled, pulses["mode"], pulses["burst"]["size"]) == (5, False, "burst", 5)
    device.fire_burst(0)
    device.set_burst_size(0, 1)  # a single pulse
    device.fire_burst(0)
    assert fake.bursts == [5, 1] and not fake.pp_enabled
    device.set_pulse_mode(0, "continuous")
    assert (fake.pulse_count, fake.pp_enabled, pulses["mode"]) == (0, True, "continuous")
    device.set_on(0, False)
    assert not fake.output_enabled and not channel["is_on"]
    device.close()


def test_pharos_refusals_are_value_errors_with_the_reason():
    driver, fake, device = pharos()
    device.connect()
    for call, match in ((lambda: device.set_on(1, True), "one channel"), (lambda: device.set_power(0, 120), "0 to 100"),
                        (lambda: device.set_divider(0, 0), "at least 1"), (lambda: device.fire_burst(0), "burst"),
                        (lambda: device.set_pulse_mode(0, "external"), "only while the laser is standing by")):
        with pytest.raises(ValueError, match=match):
            call()
    fake.interlock = True
    with pytest.raises(ValueError, match="remote interlock"):
        device.set_on(0, True)
    assert not fake.output_enabled
    device.reset_interlock()
    fake.errors = [{"Code": "E0601", "Description": "RA humidity is too high."}]
    with pytest.raises(ValueError, match="E0601 RA humidity"):
        device.set_on(0, True)
    fake.errors = []
    device.go_to_standby()
    assert device.state["laser_state"] == "standing_by" and device.state["channels"][0]["status"].startswith("not operational")
    device.set_pulse_mode(0, "external")  # the trigger source changes only in standby
    assert fake.trigger == "ExternalActiveHigh" and device.state["channels"][0]["pulses"]["mode"] == "external"
    device.close()


def test_pharos_lost_link_is_offline():
    driver, fake, device = pharos()
    fake.lost = True
    with pytest.raises(ConnectionError, match="No answer"):
        device.connect()  # not there at the start: offline, tried again
    fake.lost = False
    device.connect()
    fake.lost = True
    with pytest.raises(ConnectionError):
        device._read()  # what run() does: the framework shows the device offline and connects again
    with pytest.raises(ConnectionError):
        device.set_on(0, True)
    fake.lost = False
    device.close()
    device.connect()
    assert device.state["channels"][0]["status"] == "ok" and not fake.output_enabled
    device.close()
    _, _, device = pharos(simulate=False, host="127.0.0.1", port=1)
    with pytest.raises(ConnectionError):
        device.connect()
