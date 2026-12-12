"""The PI E-515 driver against its simulated module, which answers the module's SCPI-like commands on a real socket."""
import importlib.util

import pytest

from helpers import ROOT
from laborchestra.transport import ConnectionLost
from laborchestra.worker import coerce_config


def e515(**config):
    spec = importlib.util.spec_from_file_location("physik_instrumente_e515", ROOT / "drivers" / "physik_instrumente_e515.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    device = module.PhysikInstrumenteE515()
    device._setup("piezo", coerce_config(module.PhysikInstrumenteE515, {"simulate": True, "settle_s": 0.0, **config}))
    device.connect()
    return module, device


def test_e515_goes_remote_without_a_jump_and_sets_positions_and_voltages():
    module, device = e515(channels=[1, 3], position_units={"3": "urad"})
    commands, ch = device._fake.server.commands, device.state["channels"]
    try:
        remote = commands.index("DEV:CONT REM")
        assert "SOUR:POS 1.428570E+01" in commands[:remote]  # the set point where the axis is, before remote control takes over
        assert device.state["is_remote"] is True
        assert [(c["module_channel"], c["type"], c["mode"], c["unit"]) for c in ch] == [(1, "linear", "voltage", "V"), (3, "rotation", "voltage", "V")]
        device.set_position(0, 50.0)
        sent = commands.index("SOUR:VOLT 5.000000E+01")
        assert commands[sent - 1:sent + 2] == ["INST:SEL CH1", "SOUR:VOLT 5.000000E+01", "SOUR:VOLT?"] and ch[0]["actual_position"] == 50.0  # read back
        with pytest.raises(ValueError, match="-20 to 120 V"):
            device.set_position(0, 130.0)
        device.set_mode(0, "closed_loop")
        assert (ch[0]["mode"], ch[0]["unit"], ch[0]["is_servo_on"]) == ("closed_loop", "um", True)
        device.set_position(0, 42.5)
        assert "SOUR:POS 4.250000E+01" in commands and ch[0]["actual_position"] == 42.5
        device.move_by(0, -2.5)
        assert ch[0]["target_position"] == ch[0]["actual_position"] == 40.0
        with pytest.raises(ValueError, match="0 to 100 um"):
            device.set_position(0, 101.0)
        device.set_mode(1, "closed_loop")
        assert ch[1]["unit"] == "deg" and ch[1]["position_max"] == pytest.approx(100e-6 * 180 / 3.141592653589793)
        device._fake.server.drop()
        with pytest.raises(ConnectionLost):
            device.update_positions()
    finally:
        device.close()
