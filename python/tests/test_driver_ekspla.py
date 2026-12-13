"""EKSPLA driver (drivers/ekspla.py) against its stand-in for REMOTECONTROL, and against a compiled stand-in with the C signatures the
author's earlier driver declared. No hardware here."""

import shutil
import subprocess
import sys
import time

import pytest

from helpers import ROOT
from laborchestra._load import load_file
from laborchestra.profiles import Laser
from laborchestra.transport import ConnectionLost
from laborchestra.worker import coerce_config


def ekspla(**config):
    driver = load_file(ROOT / "drivers" / "ekspla.py", "lab_test_ekspla")
    device = driver.Ekspla()
    device._setup("laser", coerce_config(driver.Ekspla, {"simulate": True, **config}))
    return driver, device


def test_ekspla_switches_modes_and_bursts_and_refuses_what_the_laser_refuses():
    """The registers of the author's laser (REMOTECONTROL.CSV export): two CPU8000 controllers, an OPO without WaveLength, two ovens."""
    driver, device = ekspla()
    fake = driver._FakeRemoteControl()
    fake.registers[("CPU8000:16", "Power")][0] = "ON"  # left on by EKSPLA's own program: connecting must not change it
    fake.registers[("CPU8000:16", "Frequency divider")][0] = 5
    device._fake = fake
    device.connect()
    assert fake.writes == []
    laser = device.state["channels"][0]
    assert Laser.validate({**device.state, "channels": [{**laser, "name": "channel_0", "label": "Channel 0"}]}) == []
    assert laser["is_on"] and laser["status"] == "ok" and laser["is_interlock_ok"] and laser["energy_level"] == "MAX"
    assert laser["actual_current"] == 145.3 and laser["opo_status"] == "Ok." and "tuning" not in laser
    assert laser["ovens"] == {"sh": {"temperature": 48.66, "is_stable": True}, "th": {"temperature": 57.11, "is_stable": True}}
    assert laser["pulses"] == {"repetition_rate": pytest.approx(20.1), "mode": "continuous", "modes": ["continuous", "burst"], "divider": 5,
                               "burst": {"size": 1, "size_max": 50000, "remaining": 0}}

    device.set_on(0, False)
    device.set_divider(0, 2)
    assert not laser["is_on"] and laser["pulses"]["repetition_rate"] == pytest.approx(50.25)
    with pytest.raises(ValueError, match="fire_burst needs burst mode"):
        device.fire_burst(0)
    device.set_pulse_mode(0, "burst")
    device.set_burst_size(0, 20)
    assert device.fire_burst(0) == 20 and laser["pulses"]["mode"] == "burst"  # the register now says "Trigger": still burst mode
    assert laser["pulses"]["burst"]["remaining"] > 0
    with pytest.raises(ValueError, match="still running"):
        device.fire_burst(0)
    time.sleep(0.5)  # 20 pulses at 50 Hz
    device.set_burst_size(0, 1)
    device.fire_burst(0)  # armed again ("Burst") before the next "Trigger"
    assert fake.bursts == [20, 1]
    assert fake.writes[-2:] == [("Continuous / Burst mode / Trigger burst", "Burst"), ("Continuous / Burst mode / Trigger burst", "Trigger")]

    for call, match in ((lambda: device.set_divider(0, 5001), "above the upper limit"), (lambda: device.set_burst_size(0, 0), "at least 1"),
                        (lambda: device.set_pulse_mode(0, "external"), "synchronization is internal"), (lambda: device.set_power(0, 50), "fixed 100 %"),
                        (lambda: device.set_on(1, True), "one channel"), (lambda: device.set_wavelength(0, 532), "no WaveLength")):
        with pytest.raises(ValueError, match=match):
            call()
    assert laser["pulses"]["divider"] == 2

    fake.registers[("CPU8000:16", "Flow interlock state")][0] = "NOT OK"
    device._refresh()
    assert laser["status"] == "interlock open: flow" and laser["is_interlock_ok"] is False
    with pytest.raises(ValueError, match="cannot switch on: interlock open: flow"):
        device.set_on(0, True)
    fake.registers[("CPU8000:16", "Flow interlock state")][0] = "OK"
    fake.registers[("CPU8000:17", "Fault source")][0] = "COOLING"  # the second pump controller
    with pytest.raises(ValueError, match="fault on CPU8000:17: COOLING"):
        device.set_on(0, True)
    fake.registers[("CPU8000:17", "Fault source")][0] = "NONE"
    fake.registers[("CPU8000:16", "Fault source")][0] = "INTERLOCK"
    with pytest.raises(ValueError, match="fault: INTERLOCK"):
        device.set_on(0, True)
    assert not laser["is_on"] and laser["status"] == "fault: INTERLOCK" and laser["is_interlock_ok"] is False
    assert ("Power", "ON") not in fake.writes
    device.close()


def test_ekspla_second_controller_is_synchronised_externally_and_an_older_configuration_can_tune():
    driver, device = ekspla(controller="CPU8000:17")
    device.connect()
    laser = device.state["channels"][0]
    assert laser["pulses"]["mode"] == "external" and laser["pulses"]["modes"] == ["external", "burst"]
    assert laser["pulses"]["repetition_rate"] is None  # the trigger input sets the rate
    with pytest.raises(ValueError, match="synchronization is external"):
        device.set_pulse_mode(0, "continuous")
    device.set_pulse_mode(0, "burst")
    device.set_pulse_mode(0, "external")
    assert device._fake.registers[("CPU8000:17", "Continuous / Burst mode / Trigger burst")][0] == "Continuous"
    device.close()

    driver, device = ekspla(tuning_timeout_s=5)
    device._fake = driver._FakeRemoteControl(tuning=True)  # the configuration of 2013 had the OPO's WaveLength
    device.connect()
    laser = device.state["channels"][0]
    assert Laser.validate({**device.state, "channels": [{**laser, "name": "channel_0", "label": "Channel 0"}]}) == []
    assert laser["tuning"]["actual_wavelength"] == 450 and "pulse_energy" not in laser["pulses"]
    with pytest.raises(ValueError, match="3 to 2600 nm"):
        device.set_wavelength(0, 3000)
    assert device.set_wavelength(0, 532) == 532 and laser["tuning"]["target_wavelength"] == 532
    device.close()

    with pytest.raises(RuntimeError, match="'controller'"):
        ekspla(controller="CPU8000:18")[1].connect()


def test_ekspla_without_an_answer_is_offline_and_connects_again():
    driver, device = ekspla()
    device.connect()
    device._fake.unplugged = True
    with pytest.raises(ConnectionLost, match="timeout"):
        device._refresh()  # what run() does: the framework shows the device offline and connects again
    device.close()
    with pytest.raises(ConnectionError, match="cannot connect"):
        device.connect()
    device._fake.unplugged = False
    device.connect()
    assert device.state["channels"][0]["status"] == "ok"
    device.close()
    if sys.platform != "win32":
        with pytest.raises(RuntimeError, match="Windows only"):
            driver.load_library()


FAKE_REMOTECONTROL = r"""
#include <stdio.h>
#include <string.h>
static int connected = 0; static double divider = 1; static char mode[32] = "Continuous";
unsigned int rcConnect(int type, int com) {
    FILE *f = fopen("REMOTECONTROL.CSV", "r"); if (!f) return 2; fclose(f);  /* read from the current folder */
    if (connected) return 17; connected = 1; return 0; }
unsigned int rcDisconnect(void) { connected = 0; return 0; }
unsigned int rcGetFirstDeviceName(char *name, int size) { strncpy(name, "CPU8000:16", size); return 0; }
unsigned int rcGetNextDeviceName(char *name, int size) { return 1; }
static int known(const char *dev, const char *reg) { return strcmp(dev, "CPU8000:16") ? 5 : 0; }
unsigned int rcGetRegAsString(const char *dev, const char *reg, char *value, int size, int timeout, int *stamp) {
    if (!connected) return 18; if (known(dev, reg)) return 5; *stamp = 1;
    if (!strcmp(reg, "Power")) strncpy(value, "OFF", size);
    else if (!strcmp(reg, "Continuous / Burst mode / Trigger burst")) strncpy(value, mode, size);
    else return 6;
    return 0; }
unsigned int rcSetRegFromString(const char *dev, const char *reg, const char *value) {
    if (!strcmp(reg, "Continuous / Burst mode / Trigger burst")) { strncpy(mode, value, 31); return 0; } return 9; }
unsigned int rcGetRegAsDouble(const char *dev, const char *reg, double *value, int timeout, int *stamp) {
    if (!connected) return 18; if (!strcmp(reg, "Frequency divider")) *value = divider; else if (!strcmp(reg, "Burst length")) *value = 7; else return 6;
    return 0; }
unsigned int rcSetRegFromDouble(const char *dev, const char *reg, double value) {
    if (value > 5000) return 11; divider = value; return 0x80000000u; }  /* the log-overflow flag on a success */
"""


def test_ekspla_calls_remotecontrol_with_its_c_signatures(tmp_path):
    """Strings, buffers, double and int pointers, unsigned results, the configuration file read from the current folder."""
    compiler = shutil.which("cc") or shutil.which("gcc")
    if not compiler or sys.platform == "win32":
        pytest.skip("needs a C compiler (macOS, Linux)")
    library = tmp_path / "libremotecontrol.so"
    (tmp_path / "fake.c").write_text(FAKE_REMOTECONTROL)
    subprocess.run([compiler, "-shared", "-fPIC", "-o", str(library), str(tmp_path / "fake.c")], check=True)
    config = tmp_path / "laser"
    config.mkdir()
    driver, device = ekspla(simulate=False, library=str(library), config_folder=str(config))  # registers it lacks are left out
    with pytest.raises(RuntimeError, match="no REMOTECONTROL.CSV"):
        device.connect()
    (config / "REMOTECONTROL.CSV").write_text("Device: UCP\n")
    device.connect()
    laser = device.state["channels"][0]
    assert (laser["is_on"], laser["pulses"]["divider"], laser["pulses"]["burst"]["size"]) == (False, 1, 7)
    device.set_divider(0, 40)
    device.set_pulse_mode(0, "burst")
    assert laser["pulses"]["divider"] == 40 and laser["pulses"]["mode"] == "burst"
    with pytest.raises(ValueError, match="upper limit"):
        device.set_divider(0, 6000)
    with pytest.raises(ValueError, match="read only"):
        device.set_on(0, True)
    device.close()
