"""The Trinamic TMCM driver against its simulated module, which answers TMCL byte for byte: the driver's own encoding runs."""
import importlib.util
import threading
import time

import pytest

from helpers import ROOT
from laborchestra.transport import ConnectionLost
from laborchestra.worker import coerce_config


def tmcm(**config):
    spec = importlib.util.spec_from_file_location("trinamic_tmcm", ROOT / "drivers" / "trinamic_tmcm.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    device = module.TrinamicTmcm()
    device._setup("motors", coerce_config(module.TrinamicTmcm, {"simulate": True, "min_interval_s": 0.0, **config}))
    device.connect()
    return module, device


def test_tmcl_frames_and_the_module_it_finds():
    module, device = tmcm(axes=[{"axis": 0}, {"axis": 2, "type": "rotation", "scale": 1000}])
    # the manual's rule: nine bytes, the value most significant byte first, the checksum the sum of the eight before; MVP ABS motor 0 to 500
    assert module.encode(1, 4, 0, 0, 500) == bytes([0x01, 0x04, 0x00, 0x00, 0x00, 0x00, 0x01, 0xF4, 0xFA])
    assert module.encode(1, 4, 0, 0, -1)[4:8] == b"\xff\xff\xff\xff"  # signed 32 bits
    assert module.decode(bytes([0x02, 0x01, 0x64, 0x06, 0x00, 0x00, 0x01, 0xF4, 0x62])) == (2, 1, 100, 6, 500)
    with pytest.raises(module.TmclError, match="checksum"):
        module.decode(bytes([0x02, 0x01, 0x64, 0x06, 0x00, 0x00, 0x01, 0xF4, 0x63]))

    assert device.state["model"] == "TMCM-6110" and device.state["firmware"] == "1.47"
    c0, c1 = device.state["channels"]
    assert (c0["unit"], c0["mode"], c0["microsteps"]) == ("steps", "step", 64)
    assert (c1["type"], c1["unit"], c1["axis"]) == ("rotation", "deg", 2) and "mode" not in c1
    device.set_position(1, 3.5)  # degrees: 3500 microsteps on motor 2
    assert device._fake.motors[2]["to"] == 3500 and c1["actual_position"] == 3.5 and c1["is_moving"] is False
    device.move_by(0, 1000)
    device.move_by(0, -250)
    assert c0["actual_position"] == 750.0 and c0["target_position"] == 750.0
    with pytest.raises(ValueError, match="whole microsteps"):
        device.set_position(0, 0.5)
    with pytest.raises(ValueError, match="velocity is .* to .* steps/s"):
        device.set_velocity(0, 1e9)
    device.set_velocity(1, 10.0)  # deg/s
    assert c1["velocity"] == pytest.approx(10.0, rel=0.01)

    with pytest.raises(ValueError, match="status 4, invalid value"):
        device._ask(module.SAP, module.MAX_SPEED, 0, 3000)
    with pytest.raises(ValueError, match="axes 0 to 5"):
        tmcm(axes=[{"axis": 7}])


def test_tmcm_moves_axes_at_the_same_time_stops_homes_and_goes_offline():
    module, device = tmcm()
    fake = device._fake
    results = {}

    def run(name, call):
        try:
            results[name] = call()
        except Exception as e:
            results[name] = e

    start = time.monotonic()
    moves = [threading.Thread(target=run, args=(i, lambda i=i: device.set_position(i, 15000))) for i in (0, 1)]  # 0.5 s each
    for t in moves:
        t.start()
    time.sleep(0.2)
    assert [c["is_moving"] for c in device.state["channels"][:2]] == [True, True]
    for t in moves:
        t.join()
    assert time.monotonic() - start < 0.9, "the second move waited for the first"
    assert results == {0: None, 1: None} and [c["actual_position"] for c in device.state["channels"][:2]] == [15000.0, 15000.0]

    mover = threading.Thread(target=run, args=("move", lambda: device.set_position(0, 0)))
    mover.start()
    time.sleep(0.2)
    device.stop(0)  # returns when the motor is at rest and the state says where
    channel = device.state["channels"][0]
    mover.join()
    assert isinstance(results["move"], InterruptedError)
    assert not channel["is_moving"] and 0 < channel["actual_position"] < 15000 and channel["target_position"] == channel["actual_position"]
    assert channel["actual_position"] == fake.motors[0]["to"]

    fake.limits[1] = (-100, 20000)  # a limit switch on the way
    with pytest.raises(RuntimeError, match="stopped at the right limit switch, at 20000"):
        device.set_position(1, 25000)
    fake.limits.clear()

    device.home(1)
    assert device.state["channels"][1]["actual_position"] == 0.0 and device.state["channels"][1]["is_referenced"] is True

    fake.lost = True  # the USB cable is pulled: the device goes offline (the framework reconnects)
    with pytest.raises(ConnectionLost):
        device.update_positions()
