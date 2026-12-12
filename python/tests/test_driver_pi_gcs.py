"""The PI GCS driver against its simulated controller, which answers GCS 2.0 on a real socket (so the driver's own protocol code runs)."""
import importlib.util
import threading
import time

import pytest

from helpers import ROOT
from laborchestra.transport import ConnectionLost
from laborchestra.worker import coerce_config


def pi(**config):
    spec = importlib.util.spec_from_file_location("physik_instrumente_gcs", ROOT / "drivers" / "physik_instrumente_gcs.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    device = module.PhysikInstrumenteGcs()
    device._setup("stage", coerce_config(module.PhysikInstrumenteGcs, {"simulate": True, **config}))
    device.connect()
    return module, device


def test_gcs_replies_units_and_numbers_as_the_manual_writes_them():
    module, device = pi()
    try:
        assert module.reply_value("2=-1158.4405") == "-1158.4405" and module.reply_value("+0000.0000", "A") == "+0000.0000"  # the E-516 leaves the axis out
        assert module.format_number(10.0) == "10" and module.format_number(0.0005) == "0.0005" and module.format_number(-2.05) == "-2.05"
        assert module.convert_unit("mm", "1") == ("linear", 1000.0) and module.convert_unit("µm", "2") == ("linear", 1.0)
        assert module.convert_unit("MRAD", "3")[1] == pytest.approx(0.0572958, rel=1e-5)
        with pytest.raises(ValueError, match="axis_units"):
            module.convert_unit("counts", "1")
        # a reply of several lines: each but the last ends with a space, in the order asked (PZ283E, example 5: "TSP? 2 1")
        assert device._gcs.ask("POS? 2 1") == ["2=20.000000", "1=3.200000"]
        ch = device.state["channels"]
        assert [(c["axis"], c["type"], c["unit"], c["controller_unit"]) for c in ch] == [("1", "linear", "um", "mm"), ("2", "linear", "um", "µm")]
        assert ch[0]["actual_position"] == 3200.0 and (ch[0]["position_min"], ch[0]["position_max"]) == (0.0, 25000.0)
        assert ch[0]["is_referenced"] is False and ch[0]["velocity"] == 10000.0 and ch[1]["modes"] == ["closed_loop"]
        assert device.state["simulated"] is True and "Physik Instrumente" in device.state["identity"]
    finally:
        device.close()


def test_pi_refuses_moves_references_moves_and_stops():
    module, device = pi()
    fake, ch = device._fake, device.state["channels"]
    commands = fake.server.commands
    try:
        with pytest.raises(ValueError, match="error 5: .*home first"):  # a motor stage moves only once it is referenced
            device.set_position(0, 5000.0)
        assert device._gcs.error() == 0  # the driver read the error, so nothing is left for the next command
        device.set_velocity(0, 50000.0)  # 50 mm/s
        assert commands[-3:] == ["VEL 1 50", "ERR?", "VEL? 1"]
        device.home(0)
        assert ch[0]["is_referenced"] is True and ch[0]["actual_position"] == pytest.approx(12500.0)
        device.set_position(0, 5000.0)
        assert "MOV 1 5" in commands and ch[0]["actual_position"] == pytest.approx(5000.0) and ch[0]["is_moving"] is False
        device.move_by(0, -1500.0)
        assert ch[0]["target_position"] == pytest.approx(3500.0) and ch[0]["actual_position"] == pytest.approx(3500.0)
        sent = len(commands)
        with pytest.raises(ValueError, match="0 to 25000 um"):
            device.set_position(0, 30000.0)
        assert not any(c.startswith("MOV") for c in commands[sent:])  # refused before anything was sent

        device.set_velocity(0, 1000.0)  # 1 mm/s: 20 s for the move below
        errors = []

        def move():
            try:
                device.set_position(0, 23500.0)
            except InterruptedError as e:
                errors.append(e)

        mover = threading.Thread(target=move)
        mover.start()
        deadline = time.monotonic() + 5
        while not ch[0]["is_moving"] and time.monotonic() < deadline:
            time.sleep(0.01)
        device.set_position(1, 60.0)  # the other axis moves meanwhile
        assert ch[1]["actual_position"] == pytest.approx(60.0) and ch[0]["is_moving"] is True
        time.sleep(0.2)
        device.stop(0)
        mover.join(5)
        assert errors and "stopped" in str(errors[0])
        assert ch[0]["is_moving"] is False and 3500.0 < ch[0]["actual_position"] < 23500.0
        assert ch[0]["target_position"] == ch[0]["actual_position"]  # the next move_by counts from where it stopped
        assert "HLT 1" in commands and fake.error == 0  # the error 10 of the stop was read and cleared
        device.update_positions()
        assert ch[0]["status"] == "ok"
    finally:
        device.close()


def test_pi_piezo_voltage_mode_and_a_lost_connection():
    module, device = pi(open_loop_volts=True)
    ch = device.state["channels"]
    try:
        assert ch[1]["modes"] == ["closed_loop", "voltage"] and ch[1]["mode"] == "voltage" and ch[1]["unit"] == "V"  # the servo is off at power-on
        assert (ch[1]["voltage_min"], ch[1]["voltage_max"]) == (-20.0, 120.0) and "velocity" not in ch[1]
        device.set_position(1, 50.0)
        assert device._fake.server.commands[-3:-1] == ["SVA 2 50", "ERR?"] and ch[1]["actual_position"] == 50.0
        with pytest.raises(ValueError, match="-20 to 120 V"):
            device.set_position(1, 150.0)
        device.set_mode(1, "closed_loop")
        assert (ch[1]["unit"], ch[1]["is_servo_on"]) == ("um", True) and ch[1]["velocity"] == 2000.0
        device.set_position(1, 75.0)
        assert ch[1]["actual_position"] == pytest.approx(75.0)
        with pytest.raises(ValueError, match="modes closed_loop"):
            device.set_mode(0, "voltage")  # a motor stage has no voltage
        device._fake.server.drop()
        with pytest.raises(ConnectionLost):
            device.update_positions()  # in run() this makes the device offline, and it connects again
    finally:
        device.close()


def test_pi_without_port_or_host_says_what_to_set():
    spec = importlib.util.spec_from_file_location("physik_instrumente_gcs", ROOT / "drivers" / "physik_instrumente_gcs.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    device = module.PhysikInstrumenteGcs()
    device._setup("stage", coerce_config(module.PhysikInstrumenteGcs, {}))
    with pytest.raises(ValueError, match="'port'.*'host'.*'simulate'"):
        device.connect()
