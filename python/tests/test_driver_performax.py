"""Arcus Performax driver (drivers/arcus_performax.py) against its simulated controller, which answers the ASCII protocol, and its USB
transport against a stand-in for PerformaxCom.dll. No hardware here."""

import threading
import time

import pytest

from helpers import ROOT
from laborchestra._load import load_file
from laborchestra.transport import ConnectionLost
from laborchestra.worker import coerce_config


def performax(**config):
    driver = load_file(ROOT / "drivers" / "arcus_performax.py", "lab_test_performax")
    device = driver.ArcusPerformax()
    device._setup("stage", coerce_config(driver.ArcusPerformax, {"simulate": True, "timeout_s": 0.3, **config}))
    device.connect()
    return driver, device


def in_thread(call):
    result = {}

    def run():
        try:
            result["value"] = call()
        except Exception as e:
            result["error"] = e

    thread = threading.Thread(target=run)
    thread.start()
    return thread, result


def test_performax_speaks_the_rs485_ascii_protocol_and_moves_in_steps_or_units():
    driver, device = performax(address=3, axes=[{}, {"scale": 10}])  # axis Y: 10 pulses per micrometre
    fake, sent = device._fake, []
    original = fake._send
    fake._send = lambda data: (sent.append(data), original(data))
    # the manual's format: @[DeviceName][ASCII Command][CR], the device name being the two digits of DN (its example: @00POX)
    assert device.state["device_number"] == "4EX03" and device.state["model"] == "4EX"
    x, y = device.state["channels"]
    assert (x["axis"], x["unit"], x["mode"], x["modes"], x["is_enabled"]) == ("X", "steps", "step", ["step"], True)
    assert (y["axis"], y["unit"], "mode" in y) == ("Y", "um", False)
    assert list(fake.received)[:3] == ["DN", "VER", "ABS"] and "IERR=1" in fake.received and "EO2=1" in fake.received

    device.set_velocity(0, 5000)
    device.set_position(0, 400)
    assert b"@03HSX=5000\r" in sent and b"@03X400\r" in sent
    assert x["actual_position"] == 400 and x["target_position"] == 400 and x["is_moving"] is False
    device.move_by(0, -150)
    assert x["actual_position"] == 250 and b"@03X250\r" in sent  # relative moves go to a position: the controller stays in ABS mode
    device.set_position(1, 2.5)  # micrometres
    assert b"@03Y25\r" in sent and y["actual_position"] == 2.5
    assert y["velocity"] == 100.0  # the global high speed of 1000 pulses/s, in um/s

    # the 4EX's MST answers for all axes, then the buffer and the move mode (manual 6.15)
    fake._move[0] = (time.monotonic(), 0.0, 1e6, 10.0)
    assert device._statuses()[0] & driver.MOVING and fake.handle("MST").split(":")[-1] == "0"
    device.stop(0)
    device.close()


def test_performax_moves_axes_at_the_same_time_and_stop_interrupts_one():
    driver, device = performax()
    device.set_velocity(0, 1000)
    device.set_velocity(1, 1000)
    start = time.monotonic()
    t0, r0 = in_thread(lambda: device.set_position(0, 20000))  # 20 s at 1000 pulses/s
    t1, r1 = in_thread(lambda: device.set_position(1, 300))
    t1.join(5)
    assert r1 == {"value": None} and time.monotonic() - start < 10, "the second axis waited for the first"  # the first takes 20 s
    assert device.state["channels"][0]["is_moving"] is True
    device.stop(0)  # returns when the axis stands
    t0.join(5)
    assert isinstance(r0.get("error"), InterruptedError)
    x = device.state["channels"][0]
    assert x["is_moving"] is False and 0 < x["actual_position"] < 20000 and x["target_position"] == x["actual_position"]
    assert "STOPX" in device._fake.received
    device.set_position(0, 0)  # a stop before does not stop the next move
    assert x["actual_position"] == 0
    device.close()


def test_performax_refuses_what_it_cannot_do_and_says_why():
    driver, device = performax()
    with pytest.raises(ValueError, match="1 to 6000000 pulses per second"):
        device.set_velocity(0, 10_000_000)
    with pytest.raises(ValueError, match="whole steps"):
        device.set_position(0, 0.5)
    device.set_enabled(2, False)
    assert device.state["channels"][2]["is_enabled"] is False and "EO3=0" in device._fake.received
    with pytest.raises(ValueError, match="switched off"):
        device.set_position(2, 10)
    with pytest.raises(ValueError, match="'model' is one of"):
        performax(model="9EX")
    with pytest.raises(ValueError, match="'port'.*'usb'.*'simulate'"):
        performax(simulate=False)

    device._fake.travel = 500  # a limit switch at +500
    device.set_velocity(0, 100_000)
    with pytest.raises(RuntimeError, match="ran into its \\+ limit switch at 500 steps"):
        device.set_position(0, 800)
    x = device.state["channels"][0]
    assert x["limit"] == "+" and x["target_position"] == 500 and x["status"] == "ok"
    device.set_position(0, -100)  # away from the switch: fine
    assert x["limit"] is None and x["actual_position"] == -100
    device.home(0)  # the home switch is at 0
    assert x["actual_position"] == 0 and x["is_referenced"] is True and "HX-0" in device._fake.received
    device.close()


def test_performax_a_pulled_cable_makes_the_device_offline():
    driver, device = performax()
    device._fake.unplugged = True
    with pytest.raises(ConnectionLost):
        device.update()  # what run() does: the framework then shows the device offline and reconnects
    device.close()
    with pytest.raises(ConnectionLost):
        device.connect()
    device._fake.unplugged = False
    device.connect()
    assert device.state["channels"][0]["status"] == "ok"
    device.close()


def test_the_dmx_j_sa_has_one_motor_and_commands_without_an_axis():
    driver, device = performax(model="DMX-J-SA")
    assert len(device.state["channels"]) == 1 and device.state["device_number"] == "JSA00"
    device.set_velocity(0, 2000)
    device.set_position(0, 200)
    assert device.state["channels"][0]["actual_position"] == 200
    received = list(device._fake.received)
    assert {"EO=1", "HSPD=2000", "X200", "MST", "PX"} <= set(received) and not any(c.startswith("IERR") for c in received)
    with pytest.raises(ValueError, match="100 to 200000"):
        device.set_velocity(0, 50)
    device.close()


def test_performax_usb_goes_through_performaxcom_send_recv():
    """No controller on USB here: a stand-in for PerformaxCom.dll with the functions of the manual (5.1.2) checks what the transport
    hands to them, which a simulation never reaches."""
    driver = load_file(ROOT / "drivers" / "arcus_performax.py", "lab_test_performax")

    class FakeLib:
        def __init__(self):
            self.devices, self.sent, self.timeouts, self.broken = 1, [], None, False

        def fnPerformaxComGetNumDevices(self, count):
            count.contents.value = self.devices
            return 1

        def fnPerformaxComSetTimeouts(self, read, write):
            self.timeouts = (read, write)
            return 1

        def fnPerformaxComOpen(self, index, handle):
            handle.contents.value = 0x1234
            return 1

        def fnPerformaxComFlush(self, handle):
            return 1

        def fnPerformaxComClose(self, handle):
            return 1

        def fnPerformaxComSendRecv(self, handle, out, to_write, to_read, reply):
            assert (handle.value, to_write, to_read, len(out), len(reply)) == (0x1234, 64, 64, 64, 64)  # the manual: 64 characters each way
            if self.broken:
                return 0
            self.sent.append(out.value)
            reply.value = b"4EX00" if out.value == b"DN" else b"OK"
            return 1

    lib = FakeLib()
    usb = driver._PerformaxUsb(0, lib=lib, timeout=0.2)
    usb.open()
    assert lib.timeouts == (200, 200)
    assert usb.query("DN") == "4EX00" and usb.query("X100") == "OK" and lib.sent == [b"DN", b"X100"]  # no address, no CR over USB
    lib.broken = True
    with pytest.raises(ConnectionLost):
        usb.query("MST")
    lib.devices = 0
    with pytest.raises(ConnectionLost, match="usb_index 0"):
        driver._PerformaxUsb(0, lib=lib, timeout=0.2).open()
    with pytest.raises(ConnectionLost, match="PerformaxCom.dll"):
        driver._PerformaxUsb(0, library=str(ROOT / "missing" / "PerformaxCom.dll"), timeout=0.2).open()
