"""The Elektro-Automatik PS 2000 B driver against its simulated supply (EA's binary telegrams, bytes in, bytes out), without a server."""

import importlib.util

import pytest

from helpers import ROOT
from laborchestra._channels import name_channels
from laborchestra._state import plain
from laborchestra.profiles import PowerSupply, check_state
from laborchestra.transport import ConnectionLost
from laborchestra.worker import coerce_config


def load():
    spec = importlib.util.spec_from_file_location("elektro_automatik_ps2000b", ROOT / "drivers" / "elektro_automatik_ps2000b.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def supply(module):
    device = module.ElektroAutomatikPs2000b()
    device._setup("supply", coerce_config(module.ElektroAutomatikPs2000b, {"simulate": True, "min_interval_s": 0.0, "timeout_s": 0.3}))
    device.connect()
    return device, module.ElektroAutomatikPs2000b._fake


def test_telegrams_are_those_of_the_programming_guide():
    m = load()
    assert m.telegram(m.ACTUAL, node=0, query=True) == bytes.fromhex("75 00 47 00 BC")  # query the actual values of output 1
    assert m.telegram(m.ACTUAL, node=1, query=True) == bytes.fromhex("75 01 47 00 BD")
    assert m.telegram(m.CONTROL, m.REMOTE_ON) == bytes.fromhex("F1 00 36 10 10 01 47")  # remote on
    assert m.telegram(m.CONTROL, m.REMOTE_OFF) == bytes.fromhex("F1 00 36 10 00 01 37")
    answer = bytes.fromhex("85 00 47 01 01 64 00 1E 00 01 50")  # status 0x0101, U 100 %, I 30 % of a PS 2042-06 B
    assert m.checksum(answer[:-2]) == answer[-2:]
    status = m.decode_status(answer[3:9], 42.0, 6.0)
    assert (status["is_remote"], status["is_on"], status["is_cc"], status["voltage"], status["current"]) == (True, True, False, 42.0, pytest.approx(1.8))
    assert m.percent(25.5, 42.0) == 0x3CB7  # the guide's example: 25.5 V on a 42 V model
    assert m.decode_status(bytes([1, 0x05, 0, 0, 0, 0]), 42, 6)["is_cc"] is True  # "0x05: the output is on and ... CC"


def test_simulated_supply_regulates_trips_and_refuses():
    m = load()
    device, fake = supply(m)
    try:
        ch = device.state["channels"][0]
        assert (device.state["model"], device.state["simulated"], ch["voltage_max"], ch["current_max"]) == ("PS 2042-06B", True, 42.0, 6.0)
        assert ch["is_remote"] is True and fake.remote and ch["is_on"] is False and ch["mode"] is None
        assert bytes.fromhex("F1 00 36 10 10 01 47") in fake.telegrams  # connect took remote and did nothing to the output
        assert not any(t[2] == m.CONTROL and t[3] == 0x01 for t in fake.telegrams)
        state = plain(device.state)
        name_channels(state)
        assert check_state(PowerSupply, state) == []

        device.set_voltage(0, 5.0)
        device.set_current_limit(0, 1.0)
        device.set_on(0, True)  # 5 V into 10 ohm
        assert (ch["actual_voltage"], ch["actual_current"], ch["mode"]) == (pytest.approx(5.0, abs=0.01), pytest.approx(0.5, abs=0.001), "constant_voltage")
        device.set_current_limit(0, 0.2)  # the load would draw more: constant current
        assert ch["mode"] == "constant_current" and ch["actual_current"] == pytest.approx(0.2, abs=0.001)
        assert ch["actual_voltage"] == pytest.approx(2.0, abs=0.01)

        sent = len(fake.telegrams)
        with pytest.raises(ValueError, match="outside 0 to 42 V"):
            device.set_voltage(0, 50)
        with pytest.raises(ValueError, match="outside 0 to 6 A"):
            device.set_current_limit(0, 7)
        with pytest.raises(ValueError, match="cannot be switched off"):
            device.set_over_voltage_limit(0, None)
        assert len(fake.telegrams) == sent  # refused before anything was sent

        device.set_current_limit(0, 1.0)
        device.set_over_voltage_limit(0, 4.0)  # below the 5 V the output gives: the protection trips
        assert ch["is_tripped"] is True and ch["alarms"] == ["over_voltage"] and ch["is_on"] is False and ch["mode"] is None
        with pytest.raises(ValueError, match="clear_trip first"):
            device.set_on(0, True)
        device.set_over_voltage_limit(0, 10.0)
        device.clear_trip(0)
        assert ch["is_tripped"] is False and ch["is_on"] is False  # acknowledged, still off
        device.set_on(0, True)
        assert ch["is_on"] is True

        fake.remote = False  # given back at the front panel: a setting takes remote again
        device.set_voltage(0, 6.0)
        assert fake.remote and ch["target_voltage"] == pytest.approx(6.0, abs=0.001)

        device.close()  # gives the front panel back and leaves the output on
        assert fake.remote is False and fake.on is True
        device.connect()  # a restart switches nothing
        assert device.state["channels"][0]["is_on"] is True and fake.on is True

        fake.unplugged = True
        with pytest.raises(ConnectionLost):  # in run(): the device goes offline and reconnects
            device._read_all()
        with pytest.raises(ConnectionLost):
            device.connect()
        fake.unplugged = False
        device.connect()
        assert device.state["channels"][0]["is_on"] is True
    finally:
        device._stop.set()
        device.close()


def test_the_supplys_refusal_reaches_the_caller():
    m = load()
    device, fake = supply(m)
    try:
        fake._write = lambda obj, payload: 0x30  # "upper limit of the object exceeded"
        with pytest.raises(ValueError, match="upper limit"):
            device.set_voltage(0, 1.0)
        del fake._write
        bad = bytearray(m.telegram(m.ACTUAL, query=True))
        bad[-1] ^= 1
        fake._send(bytes(bad))
        assert fake._recv_some(0.1) == bytes.fromhex("80 00 FF 03 01 82")  # checksum incorrect, as the guide's error telegram
    finally:
        device.close()
