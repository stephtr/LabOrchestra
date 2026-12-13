"""The NKT Koheras driver: Interbus telegrams against the SDK manual's examples, and the simulated BASIK (bytes in, bytes out), without a
server."""

import importlib.util

import pytest

from helpers import ROOT
from laborchestra._channels import name_channels
from laborchestra._state import plain
from laborchestra.profiles import Laser, check_state
from laborchestra.transport import ConnectionLost
from laborchestra.worker import coerce_config


def load():
    spec = importlib.util.spec_from_file_location("nkt_koheras", ROOT / "drivers" / "nkt_koheras.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def laser(module, **config):
    module.NktKoheras._fake = None
    device = module.NktKoheras()
    device._setup("laser", coerce_config(module.NktKoheras, {"simulate": True, "timeout_s": 0.2, **config}))
    device.connect()
    return device, module.NktKoheras._fake


def test_telegrams_are_those_of_the_sdk_manual():
    m = load()
    # example 1: emission on (3) in a module at 0x0F, and its acknowledge
    assert m.telegram(0x0F, m.WRITE, 0x30, b"\x03") == bytes.fromhex("0D 0F A2 05 30 03 BC E1 0A")
    assert m.parse(bytes.fromhex("0D A2 0F 03 30 48 2F 0A")) == (0xA2, 0x0F, m.ACK, 0x30, b"")
    # example 2: 5000 x 10 uW to register 0x23 at address 0x0A (a special character, escaped)
    assert m.telegram(0x0A, m.WRITE, 0x23, m.pack("u16", 5000)) == bytes.fromhex("0D 5E 4A A2 05 23 88 13 3B 55 0A")
    # example 3: read 0x11, the answer 37214 has 0x5E in its data
    assert m.telegram(0x0A, m.READ, 0x11) == bytes.fromhex("0D 5E 4A A2 04 11 75 83 0A")
    destination, source, kind, register, data = m.parse(bytes.fromhex("0D A2 5E 4A 08 11 5E 9E 91 63 7E 0A"))
    assert (destination, source, kind, register, m.unpack("u16", data)) == (0xA2, 0x0A, m.DATAGRAM, 0x11, 37214)
    with pytest.raises(ValueError, match="CRC"):
        m.parse(bytes.fromhex("0D A2 5E 4A 08 11 5E 9E 91 63 7F 0A"))


def test_simulated_basik_switches_sets_tunes_and_refuses():
    m = load()
    device, fake = laser(m, power_max=0.04, settle_timeout_s=5.0)
    try:
        ch = device.state["channels"][0]
        assert (device.state["module_type"], device.state["serial_number"], device.state["standard_wavelength"]) == ("Koheras BASIK (K1x2)", "10000001", 1550.12)
        assert ch["is_on"] is False and ch["status"] == "ok" and ch["target_power"] == 0.02 and ch["temperature"] == 25.1
        assert not any(m.parse(t)[2] == m.WRITE for t in fake.received)  # connecting only read
        state = plain(device.state)
        name_channels(state)
        assert check_state(Laser, state) == []

        device.set_power(0, 0.03338)  # 3338 = 0x0D0A: both data bytes are special characters
        assert any(t.startswith(bytes.fromhex("0D 01 A2 05 22 5E 4A 5E 4D")) for t in fake.received)
        assert fake.power == 3338 and ch["target_power"] == pytest.approx(0.03338)
        device.set_on(0, True)
        assert fake.emission == 1 and ch["is_on"] is True and ch["actual_power"] == pytest.approx(0.03338)

        device.set_wavelength(0, 1550.3)  # +180 pm: waits until the readout is there
        assert fake.offset == 1800 and ch["tuning"]["target_wavelength"] == pytest.approx(1550.3)
        assert ch["tuning"]["actual_wavelength"] == pytest.approx(1550.3, abs=0.001) and device.state["is_settling"] is False

        sent = len(fake.received)
        with pytest.raises(ValueError, match="between 0 and 0.04 W"):
            device.set_power(0, 0.05)
        with pytest.raises(ValueError, match="outside the tuning range 1549.6200 to 1550.6200"):
            device.set_wavelength(0, 1551.0)
        with pytest.raises(ValueError, match="one channel"):
            device.set_on(1, True)
        assert len(fake.received) == sent  # nothing was sent

        device.simulate_interlock(True)  # the interlock opens: emission stops, switching on is refused
        assert ch["is_on"] is False and ch["status"] == "interlock open" and ch["is_interlock_ok"] is False
        with pytest.raises(ValueError, match="interlock open"):
            device.set_on(0, True)
        device.simulate_interlock(False)

        fake.error_code, fake.status_bytes = 12, 4  # status bit 15 with its code (33.txt); a status of 4 bytes, as the register files allow
        device._refresh()
        assert ch["status"] == "error 12 (pump temperature out of range)"
        fake.error_code = 0

        fake.corrupt_next = 1  # a damaged answer is asked again
        device.set_on(0, True)
        assert ch["is_on"] is True

        device.close()  # a restart reads and leaves the emission as it is
        device.connect()
        assert device.state["channels"][0]["is_on"] is True and fake.emission == 1

        fake.unplugged = True
        with pytest.raises(ConnectionLost):  # in run(): the device goes offline and connects again
            device._refresh()
        device.close()
        with pytest.raises(ConnectionError):  # still unplugged at the start: offline, not an error
            device.connect()
    finally:
        device._stop.set()
        device.close()
        m.NktKoheras._fake = None


def test_refusals_of_the_module_and_a_wrong_module():
    m = load()
    device, fake = laser(m, mainboard_address=128)
    try:
        assert device.state["modulation_gain"] == 50.0
        device.set_modulation_gain(0, 12.5)
        assert fake.gain == (39 << 16) | 125 and device.state["modulation_gain"] == 12.5
        with pytest.raises(ValueError, match="refused .*register 0x99"):  # the module's Nack reaches the caller
            device._write(device.address, 0x99, "u8", 1, "register 0x99")
    finally:
        device.close()
    m.NktKoheras._fake = None
    with pytest.raises(ValueError, match="mainboard of a Koheras ADJUSTIK"):
        laser(m, address=128, mainboard_address=128)
    m.NktKoheras._fake = None
