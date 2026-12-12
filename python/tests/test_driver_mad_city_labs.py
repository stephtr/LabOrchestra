"""Mad City Labs Nano-Drive driver (drivers/mad_city_labs_nanodrive.py) against its stand-in for Madlib, and against a compiled stand-in
with Madlib.h's C signatures. No hardware here."""

import shutil
import subprocess
import sys

import pytest

from helpers import ROOT
from laborchestra._load import load_file
from laborchestra.transport import ConnectionLost
from laborchestra.worker import coerce_config


def nanodrive(**config):
    driver = load_file(ROOT / "drivers" / "mad_city_labs_nanodrive.py", "lab_test_nanodrive")
    device = driver.MadCityLabsNanodrive()
    device._setup("nanodrive", coerce_config(driver.MadCityLabsNanodrive, {"simulate": True, "settle_seconds": 0.02, **config}))
    return driver, device


def test_nanodrive_moves_within_the_calibrated_range_and_refuses_beyond_it():
    driver, device = nanodrive()
    device.connect()
    x, y, z = device.state["channels"]
    assert [(c["axis"], c["position_max"], c["unit"], c["mode"]) for c in (x, y, z)] == [("X", 100.0, "um", "closed_loop"), ("Y", 100.0, "um", "closed_loop"), ("Z", 50.0, "um", "closed_loop")]
    assert x["actual_position"] == pytest.approx(0, abs=0.001) and x["status"] == "ok"  # reads a little below 0: no error code
    assert device.state["serial_number"] == 2850 and device.state["resolution_bits"] == 20

    device.set_position(0, 25.5)
    assert x["target_position"] == 25.5 and x["actual_position"] == pytest.approx(25.5, abs=0.001)
    device.move_by(0, -5)
    assert x["target_position"] == 20.5
    for call in (lambda: device.set_position(2, 50.1), lambda: device.move_by(0, 80), lambda: device.set_position(1, -1)):
        with pytest.raises(ValueError, match="out of range"):
            call()  # refused, never clamped
    assert device._fake.setpoint[3] == 0 and x["target_position"] == 20.5

    device.run_waveform(2, [1.0, 2.0, 3.0, 4.0], 0.5)
    assert device._fake.waveforms[-1] == (3, [1.0, 2.0, 3.0, 4.0], 0.5) and z["target_position"] == 4.0
    with pytest.raises(ValueError, match="argument out of range"):  # the controller's own refusal reaches the caller
        device.run_waveform(2, [1.0, 2.0], 20)

    device.close()  # a restart keeps the setpoint the controller holds and moves nothing
    device.connect()
    assert device.state["channels"][0]["target_position"] == 20.5 and device._fake.setpoint[1] == 20.5
    device.close()
    with pytest.raises(RuntimeError, match="option 'library'"):
        driver.load_library(str(ROOT / "missing" / "Madlib.dll"))


def test_nanodrive_missing_or_unplugged_is_offline():
    driver, device = nanodrive(serial=1234)
    with pytest.raises(ConnectionError, match="serial number 1234"):
        device.connect()  # not there at the start: offline, tried again
    driver, device = nanodrive()
    device.connect()
    device._fake.unplugged = True
    with pytest.raises(ConnectionLost, match="device not attached"):
        device._poll()  # what run() does: the framework then shows the device offline and connects again
    device.close()
    with pytest.raises(ConnectionLost):
        device.connect()
    device._fake.unplugged = False
    device.connect()
    assert [c["status"] for c in device.state["channels"]] == ["ok"] * 3
    device.close()


FAKE_MADLIB = r"""
#include <string.h>
#pragma pack(push, 1)
struct ProductInformation { unsigned char axis_bitmap; short ADC_resolution; short DAC_resolution; short Product_id; short FirmwareVersion; short FirmwareProfile; };
#pragma pack(pop)
static int held = 0; static double setpoint[5]; static double last_ms;
static int ok(int h, unsigned int axis) { if (h != 5 || !held) return -8; if (axis && axis != 1 && axis != 3) return -7; return 0; }
int MCL_InitHandle(void) { if (held) return 0; held = 1; return 5; }
int MCL_GrabAllHandles(void) { held = 1; return 1; }
int MCL_GetAllHandles(int *handles, int size) { if (size > 0) handles[0] = 5; return held; }
int MCL_GetHandleBySerial(short serial) { return held && serial == 1234 ? 5 : 0; }
void MCL_ReleaseHandle(int h) { if (h == 5) held = 0; }
void MCL_DLLVersion(short *version, short *revision) { *version = 2; *revision = 7; }
int MCL_GetSerialNumber(int h) { return ok(h, 0) ? ok(h, 0) : 1234; }
int MCL_GetProductInfo(struct ProductInformation *pi, int h) {
    if (ok(h, 0)) return ok(h, 0);
    pi->axis_bitmap = 0x5; pi->ADC_resolution = 16; pi->DAC_resolution = 16; pi->Product_id = 0x2501; pi->FirmwareVersion = 9; pi->FirmwareProfile = 0;
    return 0; }
double MCL_GetCalibration(unsigned int axis, int h) { return ok(h, axis) ? ok(h, axis) : (axis == 1 ? 75.0 : 200.0); }
double MCL_SingleReadN(unsigned int axis, int h) { return ok(h, axis) ? ok(h, axis) : setpoint[axis]; }
int MCL_SingleWriteN(double position, unsigned int axis, int h) {
    if (ok(h, axis)) return ok(h, axis); if (position < 0 || position > (axis == 1 ? 75.0 : 200.0)) return -6; setpoint[axis] = position; return 0; }
int MCL_GetCommandedPosition(double *x, double *y, double *z, int h) { return -4; }
int MCL_LoadWaveFormN(unsigned int axis, unsigned int points, double ms, double *waveform, int h) {
    if (ok(h, axis)) return ok(h, axis); if (!points || ms <= 0) return -6; last_ms = ms; setpoint[axis] = waveform[points - 1]; return 0; }
double last_interval(void) { return last_ms; }
"""


def test_nanodrive_calls_madlib_as_its_header_declares_it(tmp_path):
    """A compiled stand-in with Madlib.h's C signatures checks what the Python stand-in cannot: the packed product information, results
    that are doubles, a short serial number, the axis numbers of a stage without Y."""
    compiler = shutil.which("cc") or shutil.which("gcc")
    if not compiler or sys.platform == "win32":
        pytest.skip("needs a C compiler (macOS, Linux)")
    library = tmp_path / ("libmadlib.dylib" if sys.platform == "darwin" else "libmadlib.so")
    (tmp_path / "fake.c").write_text(FAKE_MADLIB)
    subprocess.run([compiler, "-shared", "-fPIC", "-o", str(library), str(tmp_path / "fake.c")], check=True)
    driver, device = nanodrive(simulate=False, library=str(library), serial=1234)
    device.connect()
    x, z = device.state["channels"]  # bitmap 0b101: X and Z, so channel 1 is Madlib's axis 3
    assert (x["axis"], x["position_max"], z["axis"], z["position_max"]) == ("X", 75.0, "Z", 200.0)
    assert (device.state["serial_number"], device.state["product_id"], device.state["resolution_bits"], device.state["library_version"]) == (1234, "0x2501", 16, "2.7")
    device.set_position(1, 123.456)
    assert z["actual_position"] == 123.456
    device.run_waveform(0, [10.0, 20.0, 30.25], 2.5)
    device._mcl.lib.last_interval.restype = driver.D
    assert x["actual_position"] == 30.25 and device._mcl.lib.last_interval() == 2.5
    with pytest.raises(ValueError, match="out of range"):
        device.set_position(0, 80)
    device.close()
    driver, device = nanodrive(simulate=False, library=str(library), serial=99)
    with pytest.raises(ConnectionError, match="serial number 99"):
        device.connect()
