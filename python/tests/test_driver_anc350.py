"""The Attocube ANC350 driver against its simulated controller (a fake USB device that answers the binary protocol), without a server."""

import importlib.util
import threading
import time

import pytest

from helpers import ROOT
from laborchestra.profiles import Positioner
from laborchestra.transport import ConnectionLost
from laborchestra.worker import coerce_config


def anc350(**config):
    spec = importlib.util.spec_from_file_location("attocube_anc350", ROOT / "drivers" / "attocube_anc350.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    device = module.AttocubeAnc350()
    device._setup("closed_loop", coerce_config(module.AttocubeAnc350, {"simulate": True, "timeout_s": 0.5, **config}))
    device.connect()
    return module, device


def test_anc350_telegrams_are_little_endian_words():
    module, device = anc350()
    # length of the rest (16), opcode get (1), address 0x0415 (position), index 1 (axis), correlation number 5
    assert module.encode(module.GET, module.POSITION, 1, 5) == bytes.fromhex("10000000" "01000000" "15040000" "01000000" "05000000")
    assert module.decode(module.encode(module.ACK, 0x0408, 2, 7, bytes.fromhex("00000000" "e8030000"))[4:]) == (3, 0x0408, 2, 7, bytes.fromhex("00000000e8030000"))
    # at the start: pushed values read past, then switched off
    assert device._fake.updates is False and device.state["hardware_id"] == -1
    assert device._fake.written[1] == module.encode(module.GET, module.HARDWARE_ID, 0, 1)
    channels = device.state["channels"]
    assert [c["is_referenced"] for c in channels] == [True, False, False] and channels[0]["actual_position"] == 0.0
    assert Positioner.validate(device.state) == []


def test_anc350_approaches_a_target_steps_stops_and_refuses():
    module, device = anc350(channels=[{"axis": 0}, {"axis": 1, "type": "rotation"}, {"axis": 2}])
    fake, channels = device._fake, device.state["channels"]
    try:
        assert channels[0]["is_output_on"] is False
        device.set_position(0, 3.0)  # um: 3000 nm, within the target range of 1 um
        assert abs(fake.axes[0]["position"] - 3000) <= 1000 and channels[0]["actual_position"] == pytest.approx(3.0, abs=1.0)
        assert channels[0]["is_output_on"] is True and fake.axes[0]["run"] == 0 and channels[0]["is_moving"] is False
        device.set_position(1, 0.01)  # degrees: 10000 micro-degrees
        assert abs(fake.axes[1]["target"] - 10000) < 1 and channels[1]["unit"] == "deg"

        device.set_frequency(0, 10)  # 0.6 um/s: a long way
        results = {}

        def move():
            try:
                device.set_position(0, 100.0)
            except Exception as e:
                results["move"] = e

        mover = threading.Thread(target=move)
        mover.start()
        time.sleep(0.3)
        device.stop(0)
        mover.join(5)
        assert isinstance(results["move"], InterruptedError)
        assert channels[0]["is_moving"] is False and fake.axes[0]["run"] == 0
        assert channels[0]["target_position"] == channels[0]["actual_position"] < 10

        fake.travel = 20000  # 20 um: the end of travel comes before the target
        device.set_frequency(0, 5000)
        with pytest.raises(ValueError, match="end of its travel at 20"):
            device.set_position(0, 50.0)

        device.set_mode(2, "step")
        start = fake.axes[2]["position"]
        device.move_by(2, 20)
        assert channels[2]["actual_position"] == 20.0 and channels[2]["unit"] == "steps"
        assert fake.axes[2]["position"] - start == pytest.approx(20 * 60)  # 60 nm a step at 30 V
        assert Positioner.validate(device.state) == []

        with pytest.raises(ValueError, match="1 to 5000"):
            device.set_velocity(2, 6000)
        device.set_velocity(2, 2000)
        assert channels[2]["velocity"] == 2000.0
        with pytest.raises(ValueError, match="0 to 70 V"):
            device.set_amplitude(0, 80)
        with pytest.raises(ValueError, match="closed loop"):
            device.set_velocity(0, 100)
        assert device.measure_capacitance(0) == pytest.approx(1024.5)

        fake.unplugged = True
        with pytest.raises(ConnectionLost):
            device._poll()  # in run(): the device goes offline and reconnects
    finally:
        device._stop.set()
        device.close()


def test_anc350_without_the_controller_says_what_is_needed():
    spec = importlib.util.spec_from_file_location("attocube_anc350", ROOT / "drivers" / "attocube_anc350.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    usb = module._Usb(1, timeout=0.2)
    usb._find = lambda: [module._FakeAnc350()]
    with pytest.raises(ConnectionLost, match="usb_index 1.*libusb"):
        usb.open()
