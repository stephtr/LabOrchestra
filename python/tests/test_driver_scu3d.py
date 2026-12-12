"""SmarAct SCU driver (drivers/smaract_scu3d.py) against its stand-in for SCU3DControl, which has the library's functions, arguments and
result codes. No hardware here."""

import threading
import time

import pytest

from helpers import ROOT
from laborchestra._load import load_file
from laborchestra.transport import ConnectionLost
from laborchestra.worker import coerce_config


def scu(**config):
    driver = load_file(ROOT / "drivers" / "smaract_scu3d.py", "lab_test_scu3d")
    device = driver.SmaractScu3d()
    device._setup("scu", coerce_config(driver.SmaractScu3d, {"simulate": True, **config}))
    device.connect()
    return driver, device


def test_scu_channels_have_the_modes_their_positioners_allow_and_move_in_their_units():
    driver, device = scu()
    fake = device._fake
    linear, bare, rotary = device.state["channels"]
    assert (linear["sensor"], linear["modes"], linear["mode"], linear["unit"], linear["is_referenced"]) == ("M", ["closed_loop", "step", "voltage"], "closed_loop", "um", False)
    assert (bare["sensor"], bare["modes"], bare["mode"], bare["unit"], bare["velocity"]) == (None, ["step", "voltage"], "step", "steps", 1000.0)
    assert (rotary["sensor"], rotary["type"], rotary["unit"]) == ("SR36M", "rotation", "deg")
    assert device.state["firmware"] == "2.0.3" and device.state["library_version"] == "1.4.6"

    device.set_max_frequency(0, 1000)
    device.set_position(0, 100.0)  # micrometres: 1000 in the library's 1/10 um
    assert fake._move[0][2] == 1000 and linear["actual_position"] == 100.0 and linear["is_moving"] is False
    device.move_by(0, -25.5)
    assert linear["actual_position"] == 74.5
    device.set_position(2, 370.5)  # a second turn: 1 revolution and 10.5 degrees in 1/10 millidegree
    assert fake._move[2][2] == 3_705_000 and rotary["actual_position"] == 370.5
    device.set_position(2, -10.0)  # revolution -1, angle 350 degrees: the angle itself is never negative
    assert rotary["actual_position"] == -10.0

    device.set_velocity(1, 5000)
    device.set_position(1, 500)  # steps, counted by the driver
    assert bare["actual_position"] == 500 and fake.calls.count("SA_MoveStep_S") == 1
    device.move_by(1, -100)
    assert bare["actual_position"] == bare["target_position"] == 400
    device.set_mode(1, "voltage")
    device.set_position(1, 42.5)  # volts on the piezo: 425 in 1/10 V
    assert fake.amplitude[1] == 425 and (bare["unit"], bare["actual_position"], "velocity" in bare) == ("V", 42.5, False)
    device.set_mode(1, "step")
    assert bare["actual_position"] == 0  # a step count starts where the mode was set

    device.set_position(0, 50.0)
    device.home(0)  # the reference mark becomes 0
    assert linear["actual_position"] == 0 and linear["is_referenced"] is True
    device.close()


def test_scu_stop_ends_a_move_and_the_count_says_where_it_stopped():
    driver, device = scu()
    device.set_velocity(1, 100)
    result = {}

    def move():
        try:
            device.move_by(1, 10_000)  # 100 s at 100 steps per second
        except Exception as e:
            result["error"] = e

    mover = threading.Thread(target=move)
    mover.start()
    time.sleep(0.3)
    assert device.state["channels"][1]["is_moving"] is True
    device.stop(1)
    mover.join(5)
    bare = device.state["channels"][1]
    assert isinstance(result["error"], InterruptedError)
    assert bare["is_moving"] is False and 10 < bare["actual_position"] < 100 and bare["target_position"] == bare["actual_position"]
    device.set_position(0, 3.0)  # a stop before does not stop the next move
    assert device.state["channels"][0]["actual_position"] == 3.0
    device.close()


def test_scu_refuses_what_a_channel_cannot_do_and_says_why():
    driver, device = scu()
    for call, text in ((lambda: device.set_position(1, 0.5), "whole steps"),
                       (lambda: device.set_mode(1, "closed_loop"), "has the modes step, voltage"),
                       (lambda: device.home(1), "no sensor"),
                       (lambda: device.set_step_amplitude(0, 5), "15 to 100 V"),
                       (lambda: device.set_velocity(0, 100), "set_max_frequency"),
                       (lambda: device.set_max_frequency(0, 20000), "50 to 18500 Hz"),
                       (lambda: device.set_position(3, 1), "no channel 3")):
        with pytest.raises(ValueError, match=text):
            call()
    device.set_mode(1, "voltage")
    with pytest.raises(ValueError, match="0 to 100 V"):
        device.set_position(1, 120)
    device.close()

    driver, device = scu(channels=[{}, {}, {"type": "linear"}])  # a sensor taken for the wrong kind: that channel says so, the others work
    assert device.state["channels"][2]["status"].startswith("error: SA_GetPosition_S: wrong sensor type")
    assert device.state["channels"][0]["status"] == "ok"
    device.close()
    with pytest.raises(RuntimeError, match="option 'library'"):
        driver.load_library(str(ROOT / "missing" / "SCU3DControl.dll"))


def test_scu_a_lost_usb_link_makes_the_device_offline():
    driver, device = scu()
    device._fake.unplugged = True
    with pytest.raises(ConnectionLost, match="transmit error"):
        device.update()  # what run() does: the framework then shows the device offline and connects again
    device.close()
    with pytest.raises(ConnectionLost):
        device.connect()
    device._fake.unplugged = False
    device.connect()
    assert [c["status"] for c in device.state["channels"]] == ["ok"] * 3
    device.close()
