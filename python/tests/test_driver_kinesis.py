"""The Thorlabs Kinesis/APT driver (drivers/thorlabs_kinesis.py) against its simulated controllers, which answer the APT protocol, so this
runs the driver's own encoding and decoding. No server needed."""

import importlib.util
import struct
import threading
import time

import pytest

from helpers import ROOT
from laborchestra.transport import ConnectionLost
from laborchestra.worker import coerce_config


def load():
    spec = importlib.util.spec_from_file_location("thorlabs_kinesis", ROOT / "drivers" / "thorlabs_kinesis.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def kinesis(model, **config):
    module = load()
    device = module.ThorlabsKinesis()
    device._setup("stage", coerce_config(module.ThorlabsKinesis, {"simulate": True, "simulate_model": model, "timeout_s": 0.3, **config}))
    device.connect()
    return module, device


def in_thread(call):
    result = {}

    def run():
        try:
            result["value"] = call()
        except Exception as e:
            result["value"] = e

    thread = threading.Thread(target=run)
    thread.start()
    return thread, result


def test_messages_and_scales_are_those_of_the_protocol_document():
    m = load()
    # "Move the motor associated with chan 2 to 10 mm" (MLS203 on a BBD102, 20,000 counts per mm): bay 2 is 0x22, with data 0xA2
    mls = m.stage_scale("brushless", "MLS203")
    assert m.encode_data(m.MOT_MOVE_ABSOLUTE, struct.pack("<Hi", 1, round(10 * mls.counts)), dest=0x22) == bytes.fromhex("53 04 06 00 A2 01 01 00 40 0D 03 00")
    assert m.encode(m.HW_REQ_INFO, dest=m.RACK) == bytes.fromhex("05 00 00 00 11 01")  # "Request hardware info from controller #1"
    assert m.encode_data(m.PZMOT_MOVE_ABSOLUTE, struct.pack("<Hi", 1, 100)) == bytes.fromhex("D4 08 06 00 D0 01 01 00 64 00 00 00")  # "an absolute move to 100 steps"
    info = bytes.fromhex("89 53 9A 05") + b"ION001 \0" + bytes.fromhex("2C 00 02 01 39 00") + bytes(60) + bytes.fromhex("01 00 03 00 01 00")
    assert m.parse_info(info) == {"serial_number": "94000009", "model": "ION001", "type": 44, "firmware": "57.1.2", "stage_code": 0, "channels": 1}
    # section 8: the velocity factors (controller units per mm/s or degree/s) of its tables
    assert m.stage_scale("dc", "Z825B").counts * m.VELOCITY["dc"] == pytest.approx(772981.3692, rel=1e-6)
    assert m.stage_scale("dc", "MTS50/M-Z8").travel == 50 and m.stage_scale("dc", "Z812").travel == 12
    assert m.stage_scale("brushless", "DDS300").counts * m.VELOCITY["brushless"] == pytest.approx(134217.73, rel=1e-6)
    assert m.stage_scale("brushless", "DDS300").counts * m.ACCELERATION["brushless"] == pytest.approx(13.744, rel=1e-3)
    assert m.stage_scale("stepper", "LTS150").counts * m.VELOCITY["stepper"] == pytest.approx(21987328)
    assert m.stage_scale("stepper", "K10CR1").counts * m.VELOCITY["stepper"] == pytest.approx(7329109, rel=1e-6)
    assert m.stage_scale("stepper", "ZST25").counts == pytest.approx(2008645.63, rel=1e-6)
    with pytest.raises(ValueError, match="DDS300"):
        m.stage_scale("brushless", "MTS50-Z8")
    assert m.family_of("KDC101") == "dc" and m.family_of("MFF102") == "flipper" and m.family_of("KPZ101") is None


def test_a_dc_servo_moves_homes_stops_and_reads_past_what_the_controller_sends_by_itself(caplog):
    m, device = kinesis("KDC101")
    channel = device.state["channels"][0]
    assert device.state["stages"] == ["MTS50-Z8"]  # reported by the KDC101 in its hardware information
    assert (channel["type"], channel["unit"], channel["is_referenced"]) == ("linear", "um", False)

    device.set_velocity(0, 2500.0)  # um/s, through the DC servo's time scale and back
    assert channel["velocity"] == pytest.approx(2500.0, abs=0.01)
    fake = device._fake
    fake.inject(m.encode_data(m.MOT_GET_STATUSUPDATE, bytes(28), m.HOST, m.USB))  # a status update nobody asked for
    fake.inject(m.encode_data(m.HW_RICHRESPONSE, struct.pack("<HH", 0, 7) + b"Overcurrent".ljust(64, b"\0"), m.HOST, m.USB))
    device.set_position(0, 1000.0)
    assert channel["actual_position"] == pytest.approx(1000.0, abs=0.05) and channel["is_moving"] is False and channel["status"] == "ok"
    assert "reports code 7: Overcurrent" in caplog.text
    device.move_by(0, -250.0)
    assert channel["actual_position"] == pytest.approx(750.0, abs=0.05) and channel["target_position"] == 750.0
    with pytest.raises(ValueError, match="MTS50-Z8\\) travels 0 to 50000 um"):
        device.set_position(0, 60000.0)
    device.home(0)
    assert channel["actual_position"] == 0.0 and channel["is_referenced"] is True

    device.set_velocity(0, 1000.0)
    mover, result = in_thread(lambda: device.set_position(0, 2000.0))
    time.sleep(0.4)
    assert channel["is_moving"] is True
    device.stop(0)  # returns when the move has ended and the state says where
    mover.join()
    assert isinstance(result["value"], InterruptedError)
    assert 200 < channel["actual_position"] < 800 and channel["target_position"] == channel["actual_position"]  # stopped on the way (the whole move takes 2 s)
    assert not channel["is_moving"]
    device.set_position(0, 100.0)  # a stop before does not stop the next move
    assert channel["actual_position"] == pytest.approx(100.0, abs=0.05)

    fake.lost = True  # the USB cable is pulled: offline, and the framework connects again
    with pytest.raises(ConnectionLost):
        device.update_positions()
    device.close()


def test_rack_bays_move_at_the_same_time_and_a_stepper_needs_its_stage():
    with pytest.raises(ValueError, match="Set the option 'stage' to what the KST101 drives \\(.*ZSTxx"):
        kinesis("KST101")
    m, device = kinesis("BSC203", stage="ZST25, ZST25, NR360")  # the rack answers at 0x11 only: found after the single-controller address
    assert [c["bay"] for c in device.state["channels"]] == [1, 2, 3] and device.state["channels"][2]["unit"] == "deg"
    for i in (0, 1):
        device.set_velocity(i, 1000.0)
    moves = [in_thread(lambda i=i: device.set_position(i, 1000.0)) for i in (0, 1)]  # 1 s each
    time.sleep(0.3)
    assert [c["is_moving"] for c in device.state["channels"][:2]] == [True, True], "the second bay waited for the first"  # both at once: a time limit would be a race on a busy machine
    for thread, _ in moves:
        thread.join()
    assert [r["value"] for _, r in moves] == [None, None]
    assert [c["actual_position"] for c in device.state["channels"][:2]] == [pytest.approx(1000.0, abs=0.01)] * 2
    device.set_velocity(2, 90.0)  # degrees per second
    device.set_position(2, 45.0)
    assert device.state["channels"][2]["actual_position"] == pytest.approx(45.0, abs=1e-4)
    device.close()


def test_a_kim_moves_in_steps_one_channel_at_a_time_and_a_flipper_has_two_slots():
    m, device = kinesis("KIM101")
    channels = device.state["channels"]
    assert len(channels) == 4 and channels[2]["mode"] == "step" and channels[2]["unit"] == "steps"
    device.set_velocity(2, 2000)
    device.set_position(2, 400)
    assert device._fake.enabled == 3 and channels[2]["actual_position"] == 400.0  # the channel was enabled for its move
    device.move_by(0, -300)
    assert channels[0]["actual_position"] == -300.0 and device._fake.enabled == 1
    with pytest.raises(ValueError, match="whole steps"):
        device.set_position(1, 0.5)
    with pytest.raises(ValueError, match="1 to 2000"):
        device.set_velocity(1, 5000)
    device.set_velocity(1, 200)
    mover, result = in_thread(lambda: device.set_position(1, 1000))
    time.sleep(0.3)
    device.stop(1)
    mover.join()
    assert isinstance(result["value"], InterruptedError) and 20 < channels[1]["actual_position"] < 200
    device.set_zero(1)
    assert channels[1]["actual_position"] == 0.0
    device.close()

    m, flipper = kinesis("MFF102")
    channel = flipper.state["channels"][0]
    assert (channel["type"], channel["unit"], channel["actual_position"]) == ("discrete", "slot", 1.0)
    flipper.set_position(0, 2)
    assert channel["actual_position"] == 2.0
    with pytest.raises(ValueError, match="slots are 1 and 2"):
        flipper.set_position(0, 3)
    with pytest.raises(ValueError, match="no home"):
        flipper.home(0)
    flipper.close()


def test_a_model_the_driver_does_not_drive_is_an_error_that_names_it(monkeypatch):
    module = load()
    monkeypatch.setattr(module, "SIMULATED_MODELS", (*module.SIMULATED_MODELS, "KPZ101"))
    device = module.ThorlabsKinesis()
    device._setup("stage", coerce_config(module.ThorlabsKinesis, {"simulate": True, "simulate_model": "KPZ101", "timeout_s": 0.3}))
    with pytest.raises(ValueError, match="The controller is a KPZ101 \\(serial number \\d+\\), which this driver does not drive"):
        device.connect()
    device = module.ThorlabsKinesis()
    device._setup("stage", coerce_config(module.ThorlabsKinesis, {}))
    with pytest.raises(ValueError, match="Set the option 'port'"):
        device.connect()
