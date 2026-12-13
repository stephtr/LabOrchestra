"""LabJack driver (drivers/labjack.py) against its stand-ins for labjack-ljm (a T7) and LabJackPython (a U6). No hardware here."""

import json

import pytest

from helpers import ROOT
from laborchestra._channels import name_channels
from laborchestra.profiles import check_state, device_profiles
from laborchestra.transport import ConnectionLost
from laborchestra._state import plain
from laborchestra.worker import coerce_config, restore_settings, saved_settings


def labjack(saved=None, **config):
    driver = load()
    device = driver.Labjack()
    device._setup("daq", coerce_config(driver.Labjack, {"simulate": True, **config}))
    if saved:
        restore_settings(device, json.loads(json.dumps(saved)))  # what the worker does before connect, with what the server kept as JSON
    return device


def keep(device):
    """What the worker saves of the device's state (its persist keys)."""
    return saved_settings(device, plain(device.state))


def load():
    from laborchestra._load import load_file
    return load_file(ROOT / "drivers" / "labjack.py", "lab_test_labjack")


def fits(device):
    state = json.loads(json.dumps(device.state))
    name_channels(state)  # the host's part
    profiles = device_profiles(type(device))
    assert [(p.name, p.mount) for p in profiles] == [("analog_input", "inputs"), ("analog_output", "outputs")]  # the parts
    return [problem for profile in profiles for problem in check_state(profile, state)]


def test_t7_reads_inputs_sets_outputs_within_limits_and_changes_ranges():
    device = labjack(model="T7", output_limits=[[0, 2.5], [0, 5]])
    device.connect()
    assert fits(device) == [] and device.state["model"] == "T7" and device.state["simulated"] is True
    ain0, ain1, ain2, ain3 = device.state["inputs"]["channels"]
    assert [c["range"] for c in (ain0, ain3)] == [10.0, 10.0] and ain3["ranges"] == [10.0, 1.0, 0.1, 0.01]
    assert ain3["voltage"] == pytest.approx(2.0, abs=0.01) and ain3["status"] == "ok" and abs(ain2["voltage"]) <= 0.51

    device.outputs.set_voltage(0, 1.5)  # looped back to AIN0
    device._poll()
    dac0 = device.state["outputs"]["channels"][0]
    assert dac0["target_voltage"] == 1.5 and ain0["voltage"] == pytest.approx(1.5, abs=0.01)
    for bad in (lambda: device.outputs.set_voltage(0, 3.0), lambda: device.outputs.set_voltage(1, -0.1), lambda: device.outputs.set_voltage(2, 1.0)):
        with pytest.raises(ValueError):
            bad()  # beyond output_limits, below 0 V, no such output: refused, never clamped
    assert device._hardware.dacs == [1.5, 0.0]

    device.inputs.set_range(3, 1)  # 2 V on ±1 V: the reading is no value, with its reason
    assert ain3["range"] == 1.0 and ain3["voltage"] is None and ain3["status"] == "overrange"
    with pytest.raises(ValueError, match="ranges"):
        device.inputs.set_range(3, 5)
    with pytest.raises(ValueError, match="within what the T7"):
        labjack(model="T7", output_limits=[[0, 6], [0, 5]]).connect()
    device.close()


def test_a_restart_reads_the_outputs_back_and_writes_none_of_them():
    device = labjack(model="T7")
    device.connect()
    device.outputs.set_voltage(1, 3.25)
    device.inputs.set_range(2, 0.1)
    saved = keep(device)
    hardware = device._hardware
    device.close()
    hardware.dacs[1] = 4.0  # changed by another program meanwhile: the device shows what the LabJack puts out
    hardware.ranges[2] = 10.0  # the LabJack was power-cycled
    hardware.writes.clear()
    device = labjack(saved, model="T7")
    device._hardware = hardware
    device.connect()
    assert [c["target_voltage"] for c in device.state["outputs"]["channels"]] == [0.0, 4.0]
    assert all(c["is_read_back"] for c in device.state["outputs"]["channels"])
    assert hardware.writes == [("AIN2_RANGE", 0.1)]  # the range set last comes back; no DAC was written
    assert device.state["inputs"]["channels"][2]["range"] == 0.1


def test_u6_reads_with_its_gain_and_remembers_outputs_it_cannot_read_back():
    device = labjack(model="U6", ains=[0, 3], dacs=[0])
    device.connect()
    assert fits(device) == [] and device.state["serial_number"] == 360012345
    dac0 = device.state["outputs"]["channels"][0]
    assert dac0["is_read_back"] is False and dac0["target_voltage"] == 0.0
    device.outputs.set_voltage(0, 2.0)
    device.inputs.set_range(1, 1.0)  # AIN3 (2 V) on ±1 V
    device._poll()
    ain0, ain3 = device.state["inputs"]["channels"]
    assert ain0["voltage"] == pytest.approx(2.0, abs=0.01) and ain3["status"] == "overrange"
    saved, hardware = keep(device), device._hardware
    device.close()
    hardware.writes.clear()
    device = labjack(saved, model="U6", ains=[0, 3], dacs=[0])
    device._hardware = hardware
    device.connect()
    assert device.state["outputs"]["channels"][0]["target_voltage"] == 2.0 and hardware.writes == []
    assert device.state["inputs"]["channels"][1]["status"] == "overrange"  # the gain came back
    device.close()


@pytest.mark.parametrize("model", ["T7", "U6"])
def test_a_lost_labjack_makes_the_device_offline(model):
    device = labjack(model=model)
    device.connect()
    device._hardware.unplugged = True
    with pytest.raises(ConnectionLost):
        device._poll()  # what run() does: the framework then shows the device offline and connects again
    device.close()
    with pytest.raises(ConnectionError):
        device.connect()  # still not there: offline, tried again
    device._hardware.unplugged = False
    device.connect()
    assert all(c["status"] == "ok" for c in device.state["inputs"]["channels"][:3])
    device.close()
