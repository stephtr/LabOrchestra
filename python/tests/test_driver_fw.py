"""The Thorlabs FW102C / FW212C filter wheel driver against its simulated wheel (bytes in, bytes out), without a server."""

import importlib.util
import threading
import time

import pytest

from helpers import ROOT
from laborchestra.profiles import Positioner
from laborchestra.transport import ConnectionLost
from laborchestra.worker import coerce_config


def wheel(slot_s=0.02, **config):
    spec = importlib.util.spec_from_file_location("thorlabs_fw102c", ROOT / "drivers" / "thorlabs_fw102c.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    device = module.ThorlabsFw102c()
    device._setup("filters", coerce_config(module.ThorlabsFw102c, {"simulate": True, **config}))
    device.connect()
    device._fake.slot_s = {0: 2 * slot_s, 1: slot_s}
    return module, device


def test_replies_are_read_as_the_wheel_sends_them():
    from laborchestra._load import load_file

    module = load_file(ROOT / "drivers" / "thorlabs_fw102c.py", "lab_test_fw102c")
    assert module.reply_lines("pos?\r3\r", "pos?") == ["3"]  # echo, reply; the prompt ended the block
    assert module.reply_lines(" \x00pos=2\r", "pos=2") == []  # NUL bytes and the space after the last prompt are not part of it
    assert module.reply_lines("", "pos?") is None  # a stale prompt: read on
    with pytest.raises(ValueError, match="refused 'pos=9': Command error CMD_ARG_INVALID"):
        module.check(module.reply_lines("pos=9\rCommand error CMD_ARG_INVALID\r\n", "pos=9"), "pos=9")
    assert module.path(2, 5, 6, False) == [5]
    assert module.path(1, 6, 6, True) == [3, 5, 6] and module.path(6, 1, 6, True) == [4, 2, 1]  # the long way round, never across 6|1
    assert module.path(2, 4, 6, True) == [4] and module.path(12, 1, 12, True) == [7, 2, 1]


def test_wheel_turns_goes_round_and_refuses():
    module, device = wheel(slot_s=0.1)
    try:
        channel = device.state["channels"][0]
        assert channel["slot_count"] == 6 and channel["actual_position"] == 1.0 and device.state["speed"] == "high"
        assert "FW102C" in device.state["identity"] and device.state["simulated"] is True
        assert Positioner.validate(device.state) == []

        seen = []
        watcher = threading.Thread(target=lambda: [seen.append(channel["is_moving"]) or time.sleep(0.02) for _ in range(10)])
        watcher.start()
        t0 = time.monotonic()
        device.set_position(0, 4)  # three slots the short way: the reply comes when the wheel is there
        watcher.join()
        assert time.monotonic() - t0 >= 0.3 and True in seen
        assert channel["actual_position"] == 4.0 and channel["is_moving"] is False and device._fake.position == 4
        assert "pos=4" in device._fake.commands

        device._fake.slot_s = {0: 0.04, 1: 0.02}
        device.move_by(0, 3)  # goes round: 4 + 3 is slot 1
        assert channel["actual_position"] == 1.0 and channel["target_position"] == 1.0
        device.move_by(0, -1)
        assert channel["actual_position"] == 6.0

        with pytest.raises(ValueError, match="slots 1 to 6"):
            device.set_position(0, 7)
        with pytest.raises(ValueError, match="whole number"):
            device.set_position(0, 2.5)
        with pytest.raises(ValueError, match="channel 0 only"):
            device.set_position(1, 2)
        assert device._fake.commands.count("pos=7") == 0 and channel["status"] == "ok"

        device.set_speed("low")
        assert device.state["speed"] == "low" and device._fake.speed == 0
        device.set_sensors("always_on")
        device.set_trigger("output")
        assert (device.state["sensors"], device.state["trigger"]) == ("always_on", "output")
        device.set_slot_count(12)
        assert channel["slot_count"] == 12
        device.save_settings()

        device._fake._out.append((0.0, b"> "))  # a stale prompt in the port: read past, not taken for the answer
        device._fake.position = 3  # turned with the buttons on the unit
        device.update_position()
        assert channel["actual_position"] == 3.0 and channel["target_position"] == 3.0
    finally:
        device.close()


def test_avoid_crossing_goes_the_other_way_round():
    module, device = wheel(avoid_crossing=True)
    try:
        device.set_position(0, 6)
        assert [c for c in device._fake.commands if c.startswith("pos=")] == ["pos=3", "pos=5", "pos=6"]
        assert device.state["channels"][0]["actual_position"] == 6.0
    finally:
        device.close()


def test_oldest_firmware_needs_the_slot_count_and_refuses_the_speed():
    from laborchestra._load import load_file

    module = load_file(ROOT / "drivers" / "thorlabs_fw102c.py", "lab_test_fw102c_v1")
    device = module.ThorlabsFw102c()
    device._setup("filters", coerce_config(module.ThorlabsFw102c, {"simulate": True, "firmware_v1": True}))
    with pytest.raises(ValueError, match="set the option 'slots'"):
        device.connect()

    module, device = wheel(firmware_v1=True, slots=6)
    try:
        assert device.state["speed"] is None and device.state["channels"][0]["slot_count"] == 6
        device.set_position(0, 2)
        assert device.state["channels"][0]["actual_position"] == 2.0
        assert ">" in device._fake.commands  # the dummy line before each command
        with pytest.raises(module.WheelRefused, match="refused 'speed=0': Command error CMD_NOT_DEFINED"):
            device.set_speed("low")
    finally:
        device.close()


def test_a_wheel_unplugged_is_a_lost_connection():
    module, device = wheel()
    try:
        device.simulate_connection_loss(0.3)
        with pytest.raises(ConnectionLost):
            device.update_position()  # in run(): the device goes offline and connects again
        with pytest.raises(ConnectionLost):
            device.connect()  # still unplugged
        time.sleep(0.35)
        device.connect()
        assert device.state["channels"][0]["actual_position"] == 1.0
        device.set_position(0, 2)
        assert device.state["channels"][0]["actual_position"] == 2.0
    finally:
        device.close()
