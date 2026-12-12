"""The Standa 8SMC4/8SMC5 driver against its simulated controller, which answers the XIMC protocol byte for byte."""
import importlib.util
import threading
import time

import pytest

from helpers import ROOT
from laborchestra.transport import ConnectionLost
from laborchestra.worker import coerce_config


def standa(**config):
    spec = importlib.util.spec_from_file_location("standa_8smc", ROOT / "drivers" / "standa_8smc.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    device = module.Standa8smc()
    device._setup("stage", coerce_config(module.Standa8smc, {"simulate": True, **config}))
    device.connect()
    return module, device


def test_ximc_messages_and_a_stage_in_steps():
    module, device = standa()
    # the protocol specification's example: movr with its data and the CRC 0x53 0xC7
    data = bytes.fromhex("000000c8") + bytes(8)
    assert module.encode("movr", data) == bytes.fromhex("6d6f7672" "000000c8" "0000" "000000000000" "53c7")
    assert module.encode("gpos") == b"gpos"  # no data: no CRC
    assert module.split_steps(-640, 256) == (-2, -128)

    assert (device.state["model"], device.state["serial_number"], device.state["microsteps"]) == ("8SMC5-US", 12345, 256)
    channel = device.state["channels"][0]
    assert (channel["unit"], channel["mode"], channel["velocity"]) == ("steps", "step", 2000.0)
    device.set_position(0, 100.5)  # half a step: 100 steps and 128 microsteps on the wire
    assert [m[:10] for m in device._fake.received if m[:4] == b"move"] == [b"move" + bytes.fromhex("64000000" "8000")]
    assert channel["actual_position"] == 100.5 and channel["is_moving"] is False
    device.move_by(0, -200)
    assert channel["actual_position"] == -99.5 and channel["target_position"] == -99.5
    device.set_zero(0)
    assert channel["actual_position"] == 0.0
    device.home(0)
    assert channel["actual_position"] == -1000.0 and channel["is_referenced"] is True

    with pytest.raises(ValueError, match="at most 100000 steps/s"):
        device.set_velocity(0, 2e5)
    device.set_velocity(0, 500.25)
    assert channel["velocity"] == 500.25 and device._fake.speed == 500 and device._fake.u_speed == 64

    with pytest.raises(module.XimcError, match="errc"):
        device._ask("abcd")  # an unknown command: errc, then the line is put back in step before the next one
    device._fake.corrupt_next = True
    device.update_status()  # an answer that cannot be read is the channel's status, and the next poll is fine again
    assert channel["status"].startswith("error: ") and "wrong CRC" in channel["status"]
    device.update_status()
    assert channel["status"] == "ok" and channel["actual_position"] == -1000.0

    module, device = standa(scale=400, stage_type="linear")  # 400 full steps per mm: 2.5 um per step
    device.set_position(0, 25.0)
    assert device._fake.counts == 10 * 256 and device.state["channels"][0]["unit"] == "um" and "mode" not in device.state["channels"][0]


def test_8smc_stop_ends_a_move_and_a_lost_cable_is_offline():
    module, device = standa()
    result = {}

    def move():
        try:
            device.set_position(0, 4000)  # 2 s at 2000 steps/s
        except Exception as e:
            result["error"] = e

    mover = threading.Thread(target=move)
    mover.start()
    time.sleep(0.3)
    assert device.state["channels"][0]["is_moving"] is True
    device.stop(0)  # returns when the stage is at rest and the state says where
    channel = device.state["channels"][0]
    mover.join()
    assert isinstance(result["error"], InterruptedError)
    assert not channel["is_moving"] and 0 < channel["actual_position"] < 4000 and channel["target_position"] == channel["actual_position"]

    device._fake.lost = True
    with pytest.raises(ConnectionLost):
        device.update_status()
