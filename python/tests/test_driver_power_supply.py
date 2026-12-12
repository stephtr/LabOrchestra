"""The SCPI power supply driver: the simulated Rigol DP832 (a real socket, the DP800's commands), and the commands of the other families
against a fake instrument that records what it is sent (syntax from the manuals), without a server."""

import importlib.util

import pytest

from helpers import ROOT
from laborchestra._channels import name_channels
from laborchestra._state import plain
from laborchestra.profiles import PowerSupply, check_state
from laborchestra.testing import FakeScpiServer
from laborchestra.transport import ConnectionLost
from laborchestra.worker import coerce_config


def load():
    spec = importlib.util.spec_from_file_location("scpi_power_supply", ROOT / "drivers" / "scpi_power_supply.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def supply(module, **config):
    device = module.ScpiPowerSupply()
    device._setup("supply", coerce_config(module.ScpiPowerSupply, {"timeout_s": 0.5, **config}))
    device.connect()
    return device


def fits(device):
    state = plain(device.state)
    name_channels(state)
    return check_state(PowerSupply, state)


def test_the_family_comes_from_the_identity():
    module = load()
    detect = module.detect
    assert detect("RIGOL TECHNOLOGIES,DP832A,DP8A000001,00.01.01") == "rigol_dp800"
    assert detect("Rigol Technologies, DP1116A, DP1A666666666, 00.01.00") == "rigol_dp1116a"
    assert detect("HEWLETT-PACKARD,E3631A,0,2.1-5.0-1.0") == "keysight_e3631a"
    assert detect("Keysight Technologies,E36311A,MY00000001,1.0.0") == "keysight_e36300"
    assert detect("Keysight Technologies,E36102B,MY87654321,0.3.2-0.32") == "keysight_e36100"
    assert detect("Rohde&Schwarz,HMC8043,000000000,HW42000000,SW01.000") == "rs_hmc804x"
    assert detect("Rohde&Schwarz,NGE103B,5601.1414k03/100421,1.20") == "rs_nge100"
    assert detect("Siglent Technologies, SPD3303X, SPD00001130025, 1.01.01.01.02,V3.0") == "siglent_spd3303x"
    assert detect("THURLBY THANDAR,CPX400DP,279730,1.00 - 1.00") == "aim_tti"
    assert detect("Keithley,2400,1,1") is None
    assert module.number("V1 5.000") == 5.0 and module.number("16.00V") == 16.0 and module.number("+1.23456789E+00") == pytest.approx(1.23456789)


def test_simulated_dp832_regulates_limits_trips_and_refuses():
    module = load()
    device = supply(module, simulate=True)
    fake = module.ScpiPowerSupply._fake
    try:
        assert device.state["family"] == "rigol_dp800" and device.state["model"] == "DP832" and device.state["simulated"] is True
        ch = device.state["channels"][0]
        assert [c["voltage_max"] for c in device.state["channels"]] == [32, 32, 5.3]
        assert ch["is_on"] is False and ch["mode"] is None and ch["over_voltage_limit"] is None
        assert fits(device) == []

        device.set_voltage(0, 5.0)
        device.set_current_limit(0, 1.0)
        assert ":SOUR1:VOLT 5" in fake.server.commands and ":SOUR1:CURR 1" in fake.server.commands
        device.set_on(0, True)  # 5 V into 10 ohm: 0.5 A, below the limit
        assert ":OUTP CH1,ON" in fake.server.commands
        assert (ch["actual_voltage"], ch["actual_current"], ch["mode"]) == (5.0, 0.5, "constant_voltage")
        device.set_current_limit(0, 0.2)  # the load would draw more than the limit: constant current
        assert (ch["actual_voltage"], ch["actual_current"], ch["mode"]) == (2.0, 0.2, "constant_current")
        assert device.state["channels"][1]["is_on"] is False  # the others are left alone

        sent = len(fake.server.commands)
        with pytest.raises(ValueError, match="outside 0 to 32 V"):
            device.set_voltage(0, 40)
        with pytest.raises(ValueError, match="outside 0 to 3.2 A"):
            device.set_current_limit(2, 5)
        with pytest.raises(ValueError, match="channels 0 to 2"):
            device.set_voltage(3, 1)
        assert len(fake.server.commands) == sent  # nothing was sent

        device.set_current_limit(0, 1.0)
        device.set_over_voltage_limit(0, 4.0)  # below the 5 V the output gives: the protection trips
        assert ":OUTP:OVP:VAL CH1,4" in fake.server.commands and ":OUTP:OVP CH1,ON" in fake.server.commands
        assert ch["is_tripped"] is True and ch["is_on"] is False and ch["over_voltage_limit"] == 4.0 and ch["mode"] is None
        with pytest.raises(ValueError, match="clear_trip first"):
            device.set_on(0, True)
        device.set_over_voltage_limit(0, None)
        device.clear_trip(0)
        assert ch["is_tripped"] is False and ch["is_on"] is False and ch["over_voltage_limit"] is None  # cleared, still off
        device.set_on(0, True)
        assert ch["is_on"] is True and fits(device) == []

        fake.server.push_error(-221, "Settings conflict")  # the instrument's own refusal reaches the caller
        with pytest.raises(ValueError, match="Settings conflict"):
            device.set_voltage(0, 3.0)

        fake.channels[1]["on"] = True  # switched on at the front panel: the next poll shows it
        device._read_all()
        assert device.state["channels"][1]["is_on"] is True
        device.close()  # a restart: connect reads, switches nothing on or off
        device.connect()
        assert device.state["channels"][0]["is_on"] is True and device.state["channels"][1]["is_on"] is True

        fake.server.refuse_for(5)
        fake.server.drop()
        with pytest.raises(ConnectionLost):  # in run(): the device goes offline and reconnects
            device._read_all()
    finally:
        device._stop.set()
        device.close()


# what each family's instrument says to the queries the driver makes (others answer 0); the commands checked are the manuals' syntax
FAMILIES = {
    "keysight_e3631a": ("HEWLETT-PACKARD,E3631A,0,2.1-5.0-1.0", {"STAT:QUES:INST:ISUM1:COND?": "2", "OUTP?": "1"}),
    "keysight_e36300": ("Keysight Technologies,E36312A,MY00000001,1.0.0", {"VOLT:PROT? (@1)": "+6.600000E+00"}),
    "keysight_e36100": ("Keysight Technologies,E36103B,MY87654321,0.3.2-0.32", {"STAT:OPER:COND?": "1024"}),
    "rs_hmc804x": ("Rohde&Schwarz,HMC8043,000000000,HW42000000,SW01.000", {"STAT:QUES:INST:ISUM1:COND?": "2"}),
    "rs_nge100": ("Rohde&Schwarz,NGE103B,5601.1414k03/100421,1.20", {"OUTP:MODE?": "CC"}),
    "siglent_spd3303x": ("Siglent Technologies, SPD3303X, SPD00001130025, 1.01.01.01.02,V3.0", {"SYST:STAT?": "0x0224", "SYST:ERR?": "0 No Error"}),
    "aim_tti": ("THURLBY THANDAR,CPX400DP,279730,1.00 - 1.00", {"V1?": "V1 5.000", "V1O?": "4.998V", "OVP1?": "VP1 30.00", "LSR1?": "4"}),
    "rigol_dp1116a": ("Rigol Technologies, DP1116A, DP1A666666666, 00.01.00", {"OUTP:RANG?": "16V/10A", "VOLT?": "16.00V", "OUTP?": "OFF"}),
}


@pytest.mark.parametrize("key", FAMILIES)
def test_each_family_sends_its_own_commands(key):
    identity, replies = FAMILIES[key]
    fake = FakeScpiServer(lambda c: replies.get(c, "0") if "?" in c else None, idn=identity)
    module = load()
    device = supply(module, host=fake.host, tcp_port=fake.port)
    try:
        assert device.state["family"] == key
        ch = device.state["channels"][0]
        assert fits(device) == []
        fake.commands.clear()
        device.set_voltage(0, 5.0)
        if key == "aim_tti":  # LSR1? = 4 said an OVP trip: switching on is refused before anything is sent, until it is cleared
            assert (ch["target_voltage"], ch["actual_voltage"], ch["over_voltage_limit"], ch["is_tripped"]) == (5.0, 4.998, 30.0, True)
            with pytest.raises(ValueError, match="clear_trip first"):
                device.set_on(0, True)
            assert "V1 5" in fake.commands and "OP1 1" not in fake.commands
            replies["LSR1?"] = "0"
            device.clear_trip(0)
            assert fake.commands[-12:].count("TRIPRST") == 1 and "OP1 0" in fake.commands and ch["is_tripped"] is False
            device.set_on(0, True)
            assert "OP1 1" in fake.commands
            return
        device.set_on(0, True)
        sent = fake.commands
        if key == "keysight_e3631a":
            assert sent[:2] == ["INST:NSEL 1", "VOLT 5"] and "OUTP ON" in sent and ch["mode"] == "constant_voltage"
            assert device.state["channels"][2]["voltage_min"] == -25.75
            device.set_voltage(2, -10)
            assert "INST:NSEL 3" in fake.commands and "VOLT -10" in fake.commands
            with pytest.raises(ValueError, match="-25.75 to 0 V"):
                device.set_voltage(2, 5)
            with pytest.raises(ValueError, match="no over-voltage protection"):
                device.set_over_voltage_limit(0, 5)
        elif key == "keysight_e36300":
            assert "VOLT 5,(@1)" in sent and "OUTP ON,(@1)" in sent and ch["over_voltage_limit"] == 6.6
            device.set_over_voltage_limit(0, 6.0)
            assert "VOLT:PROT 6,(@1)" in fake.commands
            with pytest.raises(ValueError, match="cannot be switched off"):
                device.set_over_voltage_limit(0, None)
        elif key == "keysight_e36100":
            assert "VOLT 5" in sent and "OUTP ON" in sent
            device.set_over_voltage_limit(0, None)
            assert "VOLT:PROT:STAT OFF" in fake.commands
        elif key == "rs_hmc804x":  # the master was off: the other channels are disarmed before it goes on
            assert sent[:2] == ["INST:NSEL 1", "VOLT 5"]
            on = sent.index("OUTP:CHAN ON")
            assert sent[on - 5:on + 2] == ["INST:NSEL 2", "OUTP:CHAN OFF", "INST:NSEL 3", "OUTP:CHAN OFF", "INST:NSEL 1", "OUTP:CHAN ON", "OUTP:MAST ON"]
        elif key == "rs_nge100":
            on = sent.index("OUTP:SEL ON")
            assert sent[on - 1:on + 2] == ["INST:NSEL 1", "OUTP:SEL ON", "OUTP:GEN ON"]
        elif key == "siglent_spd3303x":  # 0x0224: CH1 off and CV, CH2 on
            assert "CH1:VOLT 5" in sent and "OUTP CH1,ON" in sent
            assert device.state["channels"][1]["is_on"] is True and ch["mode"] is None
        elif key == "rigol_dp1116a":
            assert "VOLT 5" in sent and "OUTP ON" in sent and ch["target_voltage"] == 16.0 and ch["voltage_max"] == 16.8
    finally:
        device.close()
        fake.stop()


def test_a_model_the_table_does_not_know_needs_its_limits():
    fake = FakeScpiServer(lambda c: "0" if "?" in c else None, idn="Rohde&Schwarz,HMC8049,0,HW,SW")
    module = load()
    try:
        with pytest.raises(ValueError, match="option limits"):
            supply(module, host=fake.host, tcp_port=fake.port)
        device = supply(module, host=fake.host, tcp_port=fake.port, limits=[[20, 2], [20, 2]])
        assert [c["voltage_max"] for c in device.state["channels"]] == [20, 20]
        device.close()
    finally:
        fake.stop()
