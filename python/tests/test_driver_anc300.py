"""The Attocube ANC300 driver against its simulated controller (a fake telnet console on a real socket), without a server."""

import importlib.util
import threading
import time

import pytest

from helpers import ROOT
from laborchestra.profiles import Positioner
from laborchestra.transport import ConnectionLost
from laborchestra.worker import coerce_config


def anc300(**config):
    spec = importlib.util.spec_from_file_location("attocube_anc300", ROOT / "drivers" / "attocube_anc300.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    device = module.AttocubeAnc300()
    device._setup("piezos", coerce_config(module.AttocubeAnc300, {"simulate": True, "timeout_s": 1.0, **config}))
    device.connect()
    return module, device


def test_anc300_replies_are_read_as_the_console_writes_them():
    from laborchestra._load import load_file

    module = load_file(ROOT / "drivers" / "attocube_anc300.py", "lab_test_anc300")
    assert module.parse_value("voltage = 30.000000 V", "voltage") == 30.0  # the manual's form: name = value unit
    assert module.parse_value("frequency = 1000 Hz", "frequency") == 1000.0
    assert module.parse_value("capacitance = ?", "capacitance") is None  # not measured yet
    assert module.parse_mode("mode = stp+") == "stp+"
    assert module._clean("��> OK") == "OK"  # telnet negotiation and the prompt are not part of a reply
    with pytest.raises(ValueError, match="should say frequency"):
        module.parse_value("voltage = 1 V", "frequency")


def test_anc300_logs_in_steps_counts_sets_voltages_and_refuses():
    module, device = anc300()
    try:
        channels = device.state["channels"]
        assert [(c["axis"], c["module"], c["modes"]) for c in channels] == [(1, "ANM300", ["step", "voltage"]), (2, "ANM300", ["step", "voltage"]), (3, "ANM150", ["step"])]
        assert device.state["simulated"] is True and device._fake.echo is False  # logged in with the password, echo switched off
        assert Positioner.validate(device.state) == []
        assert channels[0]["axis_mode"] == "gnd"  # nothing switched on at the start

        device.move_by(0, 50)  # 1000 steps per second: 50 ms
        assert channels[0]["actual_position"] == 50.0 and channels[0]["axis_mode"] == "stp" and channels[0]["is_moving"] is False
        assert device._fake.axes[1]["position"] == 50
        device.set_position(0, 20)
        assert device._fake.axes[1]["position"] == 20 and channels[0]["target_position"] == 20.0
        assert "stepd 1 30" in device._fake.server.commands

        device.set_mode(1, "voltage")
        device.set_position(1, 12.5)
        assert channels[1]["unit"] == "V" and channels[1]["target_position"] == 12.5 and channels[1]["actual_position"] == 12.5
        assert device._fake.axes[2]["mode"] == "off" and "velocity" not in channels[1]
        assert Positioner.validate(device.state) == []

        with pytest.raises(ValueError, match="0 to 150 V"):
            device.set_step_voltage(0, 200)
        with pytest.raises(ValueError, match="0 to 150 V"):
            device.move_by(1, 140)
        with pytest.raises(ValueError, match=r"modes \['step'\], not 'voltage'"):
            device.set_mode(2, "voltage")  # an ANM150 has no offset
        device._fake.axes[1]["module"] = "ANM200"  # the controller itself refuses what the module cannot do
        with pytest.raises(ValueError, match="refused 'setf 1 500': Parameter out of range"):
            device.set_velocity(0, 500)
        device._fake.axes[1]["module"] = "ANM300"
        device.set_velocity(0, 2000)
        assert channels[0]["velocity"] == 2000.0
        assert device.measure_capacitance(2) == pytest.approx(1024.5)
        assert channels[2]["axis_mode"] == "gnd"
    finally:
        device._stop.set()
        device.close()


def test_anc300_stop_ends_a_move_and_says_where_it_is_then_a_lost_link_is_offline():
    module, device = anc300(channels=[{"axis": 1}, {"axis": 2, "type": "rotation"}])
    try:
        device.set_velocity(0, 100)
        results = {}

        def move():
            try:
                device.move_by(0, 1000)  # 10 s at 100 steps per second
            except Exception as e:
                results["move"] = e

        mover = threading.Thread(target=move)
        mover.start()
        time.sleep(0.3)
        device.move_by(1, 10)  # the other channel moves meanwhile
        assert device.state["channels"][1]["actual_position"] == 10.0
        device.stop(0)
        mover.join(5)
        assert isinstance(results["move"], InterruptedError)
        channel = device.state["channels"][0]
        assert channel["is_moving"] is False and 10 <= channel["actual_position"] < 1000  # estimated from the time it ran
        assert channel["target_position"] == channel["actual_position"]
        assert abs(device._fake.axes[1]["position"] - channel["actual_position"]) <= 5

        device._fake.server.drop()
        with pytest.raises(ConnectionLost):
            device._poll()  # in run(): the device goes offline and reconnects
    finally:
        device._stop.set()
        device.close()


def test_anc300_says_what_to_set():
    with pytest.raises(ValueError, match="'port'.*'host'"):
        anc300(simulate=False)
    module, device = anc300()
    try:
        device.close()
        device.password = "654321"
        with pytest.raises(ValueError, match="did not accept the password"):
            device.connect()
    finally:
        device._stop.set()
        device.close()
