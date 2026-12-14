"""The ported drivers of drivers/ (simulated) working together, through the real server."""

import json
import shutil
import time

import pytest

import laborchestra
from helpers import DEVICES, PASSPHRASE, ROOT, build_server, free_port, launch, stop_server, wait_for
from laborchestra import RemoteError

CHANNELS = [{"type": "rotation", "address": "A"}, {"type": "rotation", "address": "B"}, {"type": "slider", "address": "9"}]


@pytest.fixture(scope="module")
def drivers_server(tmp_path_factory):
    build_server()
    workspace, data = tmp_path_factory.mktemp("workspace"), tmp_path_factory.mktemp("data")
    (workspace / "devices").mkdir()
    for name in ("thorlabs_elliptec.py", "thorlabs_pax.py", "pfeiffer_tpg.py", "smaract_mcs2.py", "rohde_schwarz_sma100b.py", "scpi_frequency_generator.py", "pfeiffer_turbo_pump.py", "newport_picomotor.py"):
        shutil.copy(ROOT / "drivers" / name, workspace / "devices" / name)
    for name in ("physics_polarimeter.py", "polarization_lock.py", "switched_off.py"):  # test devices: a lab-internal control loop and some physics
        shutil.copy(DEVICES / name, workspace / "devices" / name)
    devices = {
        "elliptec": {"file": "devices/thorlabs_elliptec.py", "config": {"simulate": True, "channels": CHANNELS, "poll_s": 1}},
        "elliptec_quiet": {"file": "devices/thorlabs_elliptec.py", "config": {"simulate": True, "channels": CHANNELS[:1], "poll_s": 3600}},
        "elliptec_linear": {"file": "devices/thorlabs_elliptec.py", "config": {"simulate": True, "channels": [{"type": "linear", "address": "7"}, {"type": "rotation", "address": "A"}], "poll_s": 3600}},
        "elliptec_flaky": {"file": "devices/thorlabs_elliptec.py", "config": {"simulate": True, "channels": CHANNELS[:1], "poll_s": 3600, "simulate_timeouts": 2, "attempts": 3, "retry_delay_s": 0.01, "timeout_s": 0.2}},
        "elliptec_hopeless": {"file": "devices/thorlabs_elliptec.py", "config": {"simulate": True, "channels": CHANNELS[:1], "simulate_timeouts": 3, "attempts": 2, "retry_delay_s": 0.01, "timeout_s": 0.2}},
        "tweezer_polarization": {"file": "devices/physics_polarimeter.py"},
        "real_polarimeter": {"file": "devices/thorlabs_pax.py", "config": {"simulate": True}},
        "polarization_lock": {"file": "devices/polarization_lock.py"},
        "pressure": {"file": "devices/pfeiffer_tpg.py", "config": {"simulate": True}},
        "pressure_faulty": {"file": "devices/pfeiffer_tpg.py", "config": {"simulate": True, "simulate_fault": True}},
        "stage": {"file": "devices/smaract_mcs2.py", "config": {"simulate": True}},
        "picomotor": {"file": "devices/newport_picomotor.py", "config": {"simulate": True, "axes": ["linear", "rotation"], "poll_s": 0.2, "inverted_channels": [False, True]}},
        "rf": {"file": "devices/rohde_schwarz_sma100b.py", "config": {"simulate": True, "poll_s": 0.2}},
        "scpi_rf": {"file": "devices/scpi_frequency_generator.py", "config": {"simulate": True, "poll_s": 0.2, "timeout_s": 0.5}},
        "turbo": {"file": "devices/pfeiffer_turbo_pump.py", "config": {"simulate": True, "poll_s": 0.1, "pumps": [{}, {}], "channel_names": ["Turbo 1", "Turbo 2"]}},
        "switched_off": {"file": "devices/switched_off.py", "config": {"switch_file": str(tmp_path_factory.getbasetemp() / "switch_on")}},
        "no_hardware": {"file": "devices/thorlabs_elliptec.py"},  # neither a port nor simulate
    }
    (workspace / "devices.json").write_text(json.dumps({"devices": devices}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url)
    try:
        yield url, data
    finally:
        print(stop_server(process, log, workspace, url))


@pytest.fixture()
def lab(drivers_server):
    with laborchestra.connect(drivers_server[0], PASSPHRASE) as lab:
        for name in ("elliptec", "elliptec_linear", "elliptec_quiet", "elliptec_flaky", "tweezer_polarization", "real_polarimeter", "polarization_lock", "pressure", "pressure_faulty", "stage", "picomotor", "rf", "scpi_rf", "turbo"):
            lab[name].wait_ready(30)
        yield lab


def test_elliptec_moves_channels_and_keeps_its_state_honest(lab):
    state = lab.elliptec.state
    assert state["simulated"] is True and [c["type"] for c in state["channels"]] == ["rotation", "rotation", "discrete"]  # Thorlabs' slider is a discrete channel
    assert set(state["channels"][0]) == {"name", "label", "type", "unit", "target_position", "actual_position", "status", "is_moving", "model", "serial_number", "speed"}
    assert [c["model"] for c in state["channels"]] == ["ELL14", "ELL14", "ELL9"]  # what each stage said it is
    assert [c["name"] for c in state["channels"]] == ["channel_0", "channel_1", "channel_2"]  # the framework's default: the driver does not have to say anything

    assert lab.elliptec.channels[0].set_position(12.5) is None  # returns when the stage got there
    assert lab.elliptec.state["channels"][0]["target_position"] == 12.5 and lab.elliptec.state["channels"][0]["status"] == "ok"
    lab.elliptec.channels[2].set_position(3)
    assert lab.elliptec.state["channels"][2]["target_position"] == 3
    with pytest.raises(RemoteError, match="whole number"):
        lab.elliptec.channels[2].set_position(2.5)  # no half slots

    with pytest.raises(IndexError, match="no channel 7"):
        lab.elliptec.channels[7]
    with pytest.raises(RemoteError) as e:
        lab.elliptec.set_position("x", 1.0)
    assert e.value.type == "TypeError"
    lab.elliptec.update_positions()


def test_the_bus_is_not_asked_after_every_move_unless_requested(lab):
    # the Elliptec bus times out when it is asked too often: by default only the poll reads positions
    lab.elliptec_quiet.channels[0].set_position(12.5)  # never polled again here: the position is the one in the move's reply
    channel = lab.elliptec_quiet.state["channels"][0]
    assert channel["target_position"] == 12.5 and channel["actual_position"] == pytest.approx(12.5, abs=0.01)  # the stage's own steps


def test_timeouts_of_the_bus_are_ridden_out_and_counted(lab):
    # every access to this simulated bus times out twice before it works; three attempts are enough
    # at the start: asking who it is, its speed and its position (2 timeouts each), and the first poll (2 more)
    wait_for(lambda: lab.elliptec_flaky.state["timeouts"] == 8, message="start finished")
    start = 8
    lab.elliptec_flaky.channels[0].set_position(9.0)  # works although the move timed out twice
    assert lab.elliptec_flaky.state["channels"][0]["target_position"] == 9.0 and lab.elliptec_flaky.state["channels"][0]["status"] == "ok"
    assert lab.elliptec_flaky.state["timeouts"] == start + 2
    lab.elliptec_flaky.update_positions()
    assert lab.elliptec_flaky.state["channels"][0]["actual_position"] == pytest.approx(9.0, abs=0.01) and lab.elliptec_flaky.state["timeouts"] == start + 4
    assert not lab.elliptec_flaky.get_logs(level="WARNING")  # nothing to complain about: the attempts did their job

    # too many timeouts for the attempts: the bus does not answer, so the device is offline (it tries again by itself), and says why
    wait_for(lambda: lab.elliptec_hopeless.status == "offline", 20, "offline status")
    assert "No answer from the stage at address A" in lab.elliptec_hopeless.error


def test_a_driver_that_cannot_work_says_what_to_set(lab):
    wait_for(lambda: lab.no_hardware.status == "error", 20, "error status")
    assert "Set the option 'port'" in lab.no_hardware.error
    assert any("Set the option 'port'" in e["message"] + (e.get("traceback") or "") for e in lab.no_hardware.get_logs())  # also in its log (the head line, or the traceback of its entry)


def test_simulated_polarimeter_says_it_is_simulated(lab):
    state = lab.real_polarimeter.state
    assert state["simulated"] is True and state["status"] == "ok" and state["dop"] == 0.95
    assert abs(state["theta"] - 0.04) < 0.01
    assert state["wavelength"] == 1550.0  # what the (simulated) instrument has
    lab.real_polarimeter.set_wavelength(1064)
    assert lab.real_polarimeter.state["wavelength"] == 1064.0
    with pytest.raises(RemoteError, match="nanometres"):
        lab.real_polarimeter.set_wavelength(1.064e-6)  # metres by mistake
    lab.real_polarimeter.set_wavelength(1550)


def test_the_lock_brings_the_polarization_to_zero_and_its_actions_are_attributed(drivers_server, lab):
    lab.elliptec.channels[1].set_position(42.0)  # half-wave plate
    lab.elliptec.channels[0].set_position(11.0)  # quarter-wave plate
    wait_for(lambda: lab.polarization_lock.state["out_of_lock_range"] is False, 20, "measurement in range")
    assert lab.polarization_lock.state["is_locking"] is False

    with lab.recording(f"lock {int(time.time() * 1000)}") as _:
        lab.polarization_lock.start_lock()
        lab.elliptec.wait_for(
            lambda s: abs(s["channels"][1]["target_position"] - 40) < 0.05 and abs(s["channels"][0]["target_position"] - 10) < 0.05,
            timeout=40,
        )
        lab.polarization_lock.stop_lock()
        name = lab.get_recording()["name"]
    rec = laborchestra.load_recording(drivers_server[1] / "recordings" / name)

    moves = [e for e in rec.changes(device="elliptec") if e["kind"] == "action"]
    assert moves and all(e["by"] == "device:polarization_lock" and e["action"] == "set_position" for e in moves)
    assert any(e["device"] == "polarization_lock" and e["by"] == "script" and e.get("field") == "is_locking" for e in rec.events)
    t, target = rec.series("elliptec.channels.1.target_position")
    assert target[0] == 42.0 and abs(target[-1] - 40) < 0.05 and all(a != b for a, b in zip(target, target[1:]))


def test_the_lock_does_nothing_outside_its_range_and_says_so_once(lab):
    lab.elliptec.channels[1].set_position(70.0)  # far away: theta is about -60 degrees
    lab.polarization_lock.wait_for(lambda s: s["out_of_lock_range"] is True, 10)
    since = (lab.polarization_lock.get_logs() or [{"seq": 0}])[-1]["seq"]
    lab.polarization_lock.start_lock()
    try:
        time.sleep(3.5)
        assert lab.elliptec.state["channels"][1]["target_position"] == 70.0  # untouched
        warnings = [e for e in lab.polarization_lock.get_logs(level="WARNING", since=since) if "out of the lock range" in e["message"]]
        assert len(warnings) == 1
    finally:
        lab.polarization_lock.stop_lock()


# --- Pfeiffer pressure controller -----------------------------------------------------------------------------------------
import importlib.util
import threading

from laborchestra._channels import name_channels
from laborchestra._state import plain
from laborchestra.worker import coerce_config


from laborchestra.transport import Transport


class FakeController:
    """What the serial port of a gauge controller does: acknowledges commands, answers ENQ, and in continuous mode sends lines."""

    def __init__(self, lines=(), refuse=(), lose_first_reset=False):
        self.lines, self.refuse, self.written = list(lines), set(refuse), []
        self._out, self._continuous, self._lose_reset = b"", False, lose_first_reset

    def write(self, data):
        self.written.append(data)
        command = data.decode().strip()
        if data == b"\x05":
            self._out += (self._answer + "\r\n").encode()
        elif command == "RES" and self._lose_reset:
            self._lose_reset = False  # no answer at all: the first reset is lost
        elif command in self.refuse:
            self._out += b"\x15\r\n"
            self._answer = "Unknown command"
        else:
            self._out += b"\x06\r\n"
            self._answer = {"UNI": "0"}.get(command.split(",")[0], "")
            if command == "COM,1":
                self._continuous = True

    def read(self, count):
        if not self._out and self._continuous and self.lines:
            self._out = (self.lines.pop(0) + "\r\n").encode()
        data, self._out = self._out, b""
        if not data:
            time.sleep(0.01)
        return data


def pfeiffer(controller, **config):
    spec = importlib.util.spec_from_file_location("pfeiffer_tpg", ROOT / "drivers" / "pfeiffer_tpg.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class Port(Transport):  # the driver's own line settings, on the fake controller instead of a serial port
        def _open(self): pass
        def _close(self): pass
        def _send(self, data): controller.write(data)
        def _recv_some(self, timeout): return controller.read(64)

    class Device(module.PfeifferTpg):
        def _open_port(self):
            return Port(**module.LINE)

    device = Device()
    device._setup("pressure", coerce_config(Device, {"port": "COM1", "silence_s": 0.3, **config}))
    return device


def run_until(device, condition, timeout=5):
    thread = threading.Thread(target=device.run)
    thread.start()
    try:
        wait_for(condition, timeout, "the driver to publish")
    finally:
        device._stop.set()
        thread.join(5)
    assert not thread.is_alive()


def test_pfeiffer_reads_the_continuous_lines_and_never_reports_zero_for_a_bad_gauge():
    controller = FakeController(["0,1.5e-07,2,1.0e+03", "0,1.6e-07,3,0.0e+00"], lose_first_reset=True)  # also rides out a lost first reset
    device = pfeiffer(controller)
    device.connect()
    assert b"RES\r\n" in controller.written and controller.written[-1] == b"COM,1\r\n"
    run_until(device, lambda: device.state["channels"] and device.state["channels"][1]["status"] == "error")
    assert [(c["pressure"], c["status"]) for c in device.state["channels"]] == [(1.6e-07, "ok"), (None, "error")]
    assert device.state["status"] == "check gauges"


def test_pfeiffer_leaves_out_empty_sockets_at_the_end_and_keeps_the_numbering():
    """A TPG 261 sends a second pair for the gauge it does not have (status 5, no sensor): one channel, and the controller is fine."""
    device = pfeiffer(FakeController(["0,1.5e-07,5,2.0e-02"]))
    device.connect()
    run_until(device, lambda: device.state["channels"])
    assert [(c["pressure"], c["status"]) for c in device.state["channels"]] == [(1.5e-07, "ok")] and device.state["status"] == "ok"
    device = pfeiffer(FakeController(["5,2.0e-02,0,3.0e-05"]))  # an empty socket before a gauge stays a channel: gauge 2 is still channel 1
    device.connect()
    run_until(device, lambda: device.state["channels"])
    assert [(c["pressure"], c["status"]) for c in device.state["channels"]] == [(None, "no sensor"), (3.0e-05, "ok")]
    assert device.state["status"] == "ok"


def test_pfeiffer_converts_torr_and_refuses_volts_naming_the_unit():
    unit = ["1"]  # 1 = Torr
    controller = FakeController(["0,1.0000E-06"])
    original = controller.write

    def write(data):
        original(data)
        if data.strip() == b"UNI":
            controller._answer = unit[0]

    controller.write = write
    device = pfeiffer(controller)
    device.connect()
    run_until(device, lambda: device.state["channels"])
    assert device.state["channels"][0]["pressure"] == pytest.approx(1.33322368e-06) and device.state["display_unit"] == "Torr"
    unit[0] = "5"  # volts (a TPG 36x)
    with pytest.raises(ValueError, match=r"unit 5 \(V\)"):
        pfeiffer(controller).connect()


def test_pfeiffer_restarts_a_silent_controller_and_says_so_once():
    controller = FakeController(["0,1.0e-06"])
    device = pfeiffer(controller)
    device.connect()
    warnings = []
    device.log = type("Log", (), {"warning": lambda self, *a: warnings.append(a[0]), "debug": lambda self, *a: None, "info": lambda self, *a: None})()
    controller.written.clear()
    run_until(device, lambda: device.state["status"] == "no data" and controller.written.count(b"COM,1\r\n") >= 2)  # restarted more than once
    assert [(c["pressure"], c["status"]) for c in device.state["channels"]] == [(None, "error")]  # not the last value, which would be a lie
    assert [w for w in warnings if "silent" in w] == ["The controller is silent; starting it again"]


def test_pfeiffer_a_lost_port_makes_the_device_offline():
    """An unplugged USB adapter: run() raises ConnectionLost (a ConnectionError), which the worker turns into offline and a reconnect."""
    controller = FakeController(["0,1.0e-06"])
    device = pfeiffer(controller)
    device.connect()

    def unplugged(count):
        raise OSError("device reports readiness to read but returned no data")

    controller.read = unplugged
    with pytest.raises(ConnectionError):
        device.run()


def test_pfeiffer_without_a_port_says_what_to_set():
    device = pfeiffer(FakeController(), port="")
    with pytest.raises(ValueError, match="'port'"):
        device.connect()


def test_pfeiffer_simulated_runs_in_the_server_and_a_fault_is_none(lab):
    assert lab.pressure.state["simulated"] is True
    wait_for(lambda: len(lab.pressure.state["channels"]) == 2, 10, "readings")
    assert all(c["status"] == "ok" and c["pressure"] > 0 for c in lab.pressure.state["channels"])
    wait_for(lambda: len(lab.pressure_faulty.state["channels"]) == 2, 10, "readings")
    assert lab.pressure_faulty.state["channels"][1] == {"name": "channel_1", "label": "Channel 1", "pressure": None, "status": "error", "gauge": "TPR", "is_on": None}  # named by the framework on its way out
    assert lab.pressure_faulty.state["status"] == "check gauges"


# --- SmarAct positioners --------------------------------------------------------------------------------------------------
from concurrent.futures import ThreadPoolExecutor


def test_smaract_returns_when_the_stage_has_arrived_and_the_state_says_so(lab):
    lab.stage.channels[0].set_mode("closed_loop")
    lab.stage.channels[0].set_velocity(2000)
    lab.stage.channels[0].set_position(0)
    started = time.monotonic()
    lab.stage.channels[0].set_position(400)  # 0.2 s at 2000 um/s
    assert 0.15 < time.monotonic() - started < 3
    channel = lab.stage.state["channels"][0]
    assert channel["actual_position"] == pytest.approx(400, abs=1) and channel["target_position"] == 400 and channel["is_moving"] is False
    lab.stage.channels[0].set_position(0)


def test_stop_ends_a_move_in_progress_and_the_move_fails_with_stopped(lab):
    lab.stage.channels[1].set_mode("closed_loop")
    lab.stage.channels[1].set_velocity(10)
    lab.stage.channels[1].set_position(0)
    with ThreadPoolExecutor(1) as pool:
        move = pool.submit(lab.stage.channels[1].set_position, 1000)  # 100 s at 10 um/s
        wait_for(lambda: lab.stage.state["channels"][1]["is_moving"], 5, "the move to start")
        time.sleep(0.3)
        lab.stage.channels[1].stop()
        with pytest.raises(RemoteError, match="stopped"):
            move.result(10)
    channel = lab.stage.state["channels"][1]
    assert channel["is_moving"] is False and 0 < channel["actual_position"] < 20
    time.sleep(0.4)
    assert lab.stage.state["channels"][1]["actual_position"] == pytest.approx(channel["actual_position"], abs=0.01)  # it stays where it stopped
    lab.stage.channels[1].set_velocity(1000)
    lab.stage.channels[1].set_position(0)  # and moves again afterwards


def test_smaract_modes_have_their_own_moves_and_units(lab):
    """The modes of the Positioner profile: closed loop (the sensor), voltage (the piezo), step (counted); set_position and move_by in each."""
    channel = lambda: lab.stage.state["channels"][0]
    assert channel()["modes"] == ["closed_loop", "voltage", "step"] and channel()["unit"] == "um" and channel()["is_referenced"] is False
    assert lab.stage.state["channels"][1]["unit"] == "deg"  # a rotary axis in closed loop
    lab.stage.channels[0].set_mode("step")
    assert channel()["unit"] == "steps" and channel()["target_position"] == 0  # counted from where the mode was set
    lab.stage.channels[0].move_by(50)
    lab.stage.channels[0].move_by(-20)
    assert channel()["target_position"] == 30 and channel()["actual_position"] == 30
    lab.stage.channels[0].set_position(100)  # to a step count
    assert channel()["target_position"] == 100
    with pytest.raises(RemoteError, match="20000"):
        lab.stage.channels[0].set_velocity(50000)
    lab.stage.channels[0].set_mode("voltage")
    assert channel()["unit"] == "V"
    with pytest.raises(RemoteError, match="between 0 and 100 V"):
        lab.stage.channels[0].set_position(120)
    lab.stage.channels[0].set_velocity(500)
    lab.stage.channels[0].set_position(50)
    lab.stage.channels[0].move_by(-10)
    assert channel()["actual_position"] == pytest.approx(40, abs=0.5)
    lab.stage.channels[0].set_mode("closed_loop")
    assert channel()["unit"] == "um"
    lab.stage.channels[0].set_position(30)
    lab.stage.channels[0].home()  # finds the reference mark
    assert channel()["is_referenced"] is True and channel()["actual_position"] == pytest.approx(0, abs=0.01)


def test_smaract_checks_its_arguments(lab):
    with pytest.raises(IndexError, match="no channel 7"):
        lab.stage.channels[7]
    with pytest.raises(RemoteError, match="Invalid move mode"):
        lab.stage.channels[0].set_mode("fast")


FAKE_SMARACTCTL = r"""
/* A stand-in for SmarAct's SmarActCTL with the signatures of SmarActControl.h: two channels, 0 linear and 1 rotary, stick-slip with a
   sensor; a move arrives at once. Values are kept per channel and property key. */
#include <stdint.h>
#include <stddef.h>
static int64_t values[2][64]; static uint32_t keys[64]; static int nkeys = 0;
static int slot(uint32_t key) { for (int i = 0; i < nkeys; i++) if (keys[i] == key) return i; keys[nkeys] = key; return nkeys++; }
static int bad(int8_t idx) { return idx < 0 || idx > 1; }
const char *SA_CTL_GetResultInfo(uint32_t r) { return r == 0xF01A ? "device not found" : r == 0x0022 ? "invalid channel index" : "error"; }
uint32_t SA_CTL_Open(uint32_t *h, const char *locator, const char *config) {
    if (locator[0] != 'u') return 0xF01A;
    *h = 7; values[0][slot(0x020F0017)] = 2; values[1][slot(0x0309003F)] = 1; values[0][slot(0x0309003F)] = 0;
    for (int c = 0; c < 2; c++) { values[c][slot(0x02020066)] = 1; values[c][slot(0x0305000F)] = 0x20; values[c][slot(0x03050029)] = 1000000000; }
    return 0; }
uint32_t SA_CTL_Close(uint32_t h) { return 0; }
uint32_t SA_CTL_FindDevices(const char *options, char *list, size_t *n) {
    const char *found = "usb:sn:MCS2-00001234\nnetwork:sn:MCS2-00005678"; size_t i = 0;
    for (; found[i] && i + 1 < *n; i++) list[i] = found[i];
    list[i] = 0; *n = i; return 0; }
uint32_t SA_CTL_GetProperty_i32(uint32_t h, int8_t idx, uint32_t key, int32_t *v, size_t *n) { if (bad(idx)) return 0x22; *v = (int32_t)values[idx][slot(key)]; return 0; }
uint32_t SA_CTL_SetProperty_i32(uint32_t h, int8_t idx, uint32_t key, int32_t v) { if (bad(idx)) return 0x22; values[idx][slot(key)] = v; return 0; }
uint32_t SA_CTL_GetProperty_i64(uint32_t h, int8_t idx, uint32_t key, int64_t *v, size_t *n) { if (bad(idx)) return 0x22; *v = values[idx][slot(key)]; return 0; }
uint32_t SA_CTL_SetProperty_i64(uint32_t h, int8_t idx, uint32_t key, int64_t v) { if (bad(idx)) return 0x22; values[idx][slot(key)] = v; return 0; }
uint32_t SA_CTL_Move(uint32_t h, int8_t idx, int64_t to, uint32_t t) {
    if (bad(idx)) return 0x22;
    if (values[idx][slot(0x03050087)] == 2) values[idx][slot(0x0305001F)] = to;  /* scan mode: the voltage */
    else { values[idx][slot(0x0305001E)] = to; values[idx][slot(0x0305001D)] = to; }
    return 0; }
uint32_t SA_CTL_Stop(uint32_t h, int8_t idx, uint32_t t) { return bad(idx) ? 0x22 : 0; }
uint32_t SA_CTL_Reference(uint32_t h, int8_t idx, uint32_t t) {
    if (bad(idx)) return 0x22; values[idx][slot(0x0305001D)] = 0; values[idx][slot(0x0305000F)] |= 0x80; return 0; }
uint32_t SA_CTL_Calibrate(uint32_t h, int8_t idx, uint32_t t) { return bad(idx) ? 0x22 : 0; }
"""


def test_smaract_calls_smaractctl_as_its_header_declares_it(tmp_path):
    """No MCS2 here: a compiled stand-in with SmarActCTL's C signatures checks the ctypes calls (int8 channel, int64 positions in pm and
    n°, error codes and their texts), which a simulation never reaches."""
    import subprocess
    import sys

    from laborchestra._load import load_file

    compiler = shutil.which("cc") or shutil.which("gcc")
    if not compiler or sys.platform == "win32":
        pytest.skip("needs a C compiler (macOS, Linux)")
    library = tmp_path / ("libsmaractctl.dylib" if sys.platform == "darwin" else "libsmaractctl.so")
    (tmp_path / "fake.c").write_text(FAKE_SMARACTCTL)
    subprocess.run([compiler, "-shared", "-fPIC", "-o", str(library), str(tmp_path / "fake.c")], check=True)
    driver = load_file(ROOT / "drivers" / "smaract_mcs2.py", "lab_test_smaract")
    with pytest.raises(ConnectionError, match="device not found"):  # the controller is not there: offline, tried again
        driver._Hardware("network:sn:MCS2-0", str(library))
    assert driver._Ctl(str(library)).find() == ["usb:sn:MCS2-00001234", "network:sn:MCS2-00005678"]  # the list for the option locator
    hardware = driver._Hardware("usb:ix:0", str(library))
    assert hardware.count == 2
    assert [hardware.info(i) for i in (0, 1)] == [{"type": "linear", "modes": ["closed_loop", "voltage", "step"], "mode": "closed_loop"},
                                                  {"type": "rotation", "modes": ["closed_loop", "voltage", "step"], "mode": "closed_loop"}]
    hardware.move(1, -300.25)  # degrees: -3.0025e11 n°, beyond 32 bits
    assert hardware.position(1) == -300.25 and hardware.target(1) == -300.25
    hardware.move(0, 12.5)  # micrometers: pm
    assert hardware.position(0) == 12.5
    assert hardware.velocity(0) == 1000.0  # 1e9 pm/s
    hardware.set_mode(0, "voltage")
    hardware.move(0, 50)  # 50 V of 100: half the 16-bit range
    assert hardware.position(0) == pytest.approx(50, abs=0.001)
    hardware.reference(1)
    assert hardware.state(1) & driver.IS_REFERENCED
    with pytest.raises(RuntimeError, match="invalid channel index"):
        hardware.stop(5)
    hardware.close()
    with pytest.raises(RuntimeError, match="option 'library'"):
        driver._Ctl(str(tmp_path / "missing.so"))


# --- Newport Picomotor 8742 ----------------------------------------------------------------------------------------------
def test_picomotor_counts_steps_moves_by_and_to_a_count_and_stops(lab):
    """Open loop: the position is the controller's step count (the profile's step mode), set_position goes to a count, move_by by steps."""
    motor = lab.picomotor
    assert motor.state["identity"].startswith("New_Focus 8742")  # the controller's telnet greeting is not part of the reply
    channel = lambda: motor.state["channels"][0]
    assert (channel()["unit"], channel()["mode"], channel()["modes"], channel()["motor"]) == ("steps", "step", ["step"], "standard")
    assert motor.state["channels"][1]["type"] == "rotation"
    # turned round on the screen by the option inverted_channels: the host marks it, the driver never sees it
    assert motor.state["channels"][1]["is_inverted"] is True and "is_inverted" not in channel()
    motor.channels[0].set_velocity(2000)
    motor.channels[0].set_zero()
    motor.channels[0].set_position(400)  # 0.2 s at 2000 steps/s
    assert channel()["actual_position"] == 400 and channel()["is_moving"] is False
    motor.channels[0].move_by(-150)
    assert channel()["target_position"] == 250 and channel()["actual_position"] == 250
    for call, text in ((lambda: motor.channels[0].move_by(0.5), "whole steps"), (lambda: motor.channels[0].set_velocity(5000), "1 to 2000")):
        with pytest.raises(RemoteError, match=text):
            call()
    motor.channels[0].set_velocity(100)
    with ThreadPoolExecutor(1) as pool:
        move = pool.submit(motor.channels[0].move_by, 10000)  # 100 s at 100 steps/s
        wait_for(lambda: channel()["is_moving"], 5, "the move to start")
        motor.channels[0].stop()
        with pytest.raises(RemoteError, match="stopped"):
            move.result(10)
    assert channel()["is_moving"] is False and channel()["target_position"] == channel()["actual_position"] < 10000  # the next move counts from here
    motor.channels[0].set_zero()
    assert channel()["actual_position"] == 0


@pytest.mark.parametrize("device", ["stage", "picomotor"])
def test_a_jog_moves_while_it_is_renewed_and_stops_by_itself_when_the_calls_stop(lab, device):
    """The Positioner profile's jog: a caller that holds a button calls it every 0.1 s; when the calls stop (a closed page), so does the stage."""
    stage = lab[device]
    channel = lambda: stage.state["channels"][0]
    if device == "stage":
        stage.channels[0].set_mode("closed_loop")
    stage.channels[0].set_velocity(1000)
    stage.channels[0].set_position(0)
    started = time.monotonic()
    while time.monotonic() - started < 0.6:
        stage.channels[0].jog(0.5)  # returns at once: 500 per second
        time.sleep(0.1)
    wait_for(lambda: not channel()["is_moving"], 2, "the jog to stop by itself")
    stopped = channel()["actual_position"]
    assert 250 < stopped < 600 and channel()["target_position"] == stopped and channel()["velocity"] == 1000
    time.sleep(0.4)
    stage.channels[0].wait_for(lambda s: s["actual_position"] is not None)
    assert channel()["actual_position"] == pytest.approx(stopped, abs=0.01)  # it stays where it stopped
    stage.channels[0].jog(-1)
    time.sleep(0.15)
    stage.channels[0].jog(0)  # a button let go: at once
    assert channel()["is_moving"] is False and channel()["actual_position"] < stopped
    with pytest.raises(RemoteError, match="-1 to 1"):
        stage.channels[0].jog(2)
    stage.channels[0].set_position(0)


def test_picomotor_usb_puts_a_reply_together_from_its_packets():
    """No 8742 on USB here: a fake device with the two bulk endpoints checks what the driver does with the packets it gets."""
    from laborchestra._load import load_file
    from laborchestra.transport import ConnectionLost, TransportTimeout

    driver = load_file(ROOT / "drivers" / "newport_picomotor.py", "lab_test_picomotor")

    class FakeDevice:
        def __init__(self):
            self.packets, self.written = [b"stale reply\r\n"], []  # left from an earlier session

        def write(self, endpoint, data, timeout):
            assert endpoint == driver.OUT
            self.written.append(bytes(data))
            if data.startswith(b"*IDN?"):
                self.packets += [b"New_Focus 8742 v2.2 08/01/13 SN1234", b"5\r\n"]  # one reply, split across two packets

        def read(self, endpoint, size, timeout):
            assert endpoint == driver.IN and size == 64
            if not self.packets:
                raise TimeoutError
            if self.packets[0] == "unplugged":
                raise OSError("No such device")
            return self.packets.pop(0)

    device = FakeDevice()
    usb = driver._Usb(0, timeout=0.2)
    usb._find = lambda: [device]
    usb.open()
    assert usb.query("*IDN?") == "New_Focus 8742 v2.2 08/01/13 SN12345"  # without the stale bytes
    assert device.written == [b"*IDN?\n\r"]
    with pytest.raises(TransportTimeout):
        usb.query("1TP?")
    device.packets.append("unplugged")
    with pytest.raises(ConnectionLost):
        usb.query("1TP?")
    second = driver._Usb(1, timeout=0.2)
    second._find = lambda: [device]
    with pytest.raises(ConnectionLost, match="usb_index 1"):
        second.open()


# --- Rohde & Schwarz SMA100B ----------------------------------------------------------------------------------------------
def test_the_generator_takes_frequency_power_and_output_and_says_what_the_instrument_says(lab):
    assert lab.rf.state["simulated"] is True
    lab.rf.channels[0].set_frequency(2.5e9)
    lab.rf.channels[0].set_power(-12.5)
    assert lab.rf.state["channels"][0]["frequency"] == 2.5e9 and lab.rf.state["channels"][0]["power"] == -12.5
    assert lab.rf.state["channels"][0]["is_on"] is False
    lab.rf.channels[0].set_on(True)  # the legacy driver lacked this
    assert lab.rf.state["channels"][0]["is_on"] is True
    with pytest.raises(IndexError, match="no channel 1"):
        lab.rf.channels[1]
    with pytest.raises(RemoteError, match="positive"):
        lab.rf.channels[0].set_frequency(-5)
    assert lab.rf.state["channels"][0]["frequency"] == 2.5e9


def test_the_generator_follows_changes_made_at_the_instrument_and_reports_a_lost_connection_once():
    spec = importlib.util.spec_from_file_location("rohde_schwarz_sma100b", ROOT / "drivers" / "rohde_schwarz_sma100b.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    instrument = module._Simulated()

    class Generator(module.RohdeSchwarzSma100b):
        def _open(self):
            return instrument

    device = Generator()
    device._setup("rf", coerce_config(Generator, {"address": "10.0.0.1", "poll_s": 0.05}))
    warnings = []
    device.log = type("Log", (), {"warning": lambda self, *a: warnings.append(a[0] % a[1:])})()
    device.connect()
    thread = threading.Thread(target=device.run)
    thread.start()
    try:
        instrument.write(frequency=123e6)  # somebody turns the knob
        wait_for(lambda: device.state["channels"][0]["frequency"] == 123e6, 5, "the change at the instrument")
        instrument.read = lambda: (_ for _ in ()).throw(OSError("link down"))
        wait_for(lambda: device.state["status"] == "error", 5, "the error")
        time.sleep(0.3)
    finally:
        device._stop.set()
        thread.join(5)
    assert warnings == ["Could not read the generator: link down"]


def test_the_generator_without_an_address_says_what_to_set():
    spec = importlib.util.spec_from_file_location("rohde_schwarz_sma100b", ROOT / "drivers" / "rohde_schwarz_sma100b.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    device = module.RohdeSchwarzSma100b()
    device._setup("rf", coerce_config(module.RohdeSchwarzSma100b, {}))
    with pytest.raises(ValueError, match="'address'"):
        device.connect()


# --- profiles in operation -------------------------------------------------------------------------------------------------
def test_every_running_device_with_a_profile_fits_it_and_says_so_in_its_schema(lab):
    from laborchestra.profiles import STANDARD, check_state

    by_name = {p.name: p for p in STANDARD}
    checked = 0
    for device in ("elliptec", "elliptec_linear", "stage", "pressure", "pressure_faulty", "rf", "real_polarimeter", "tweezer_polarization"):
        schema = lab[device].schema
        assert schema["profiles"], device
        for named in schema["profiles"]:
            assert check_state(by_name[named["name"]], lab[device].state) == [], device  # what the server holds is what the profile says
            checked += 1
        assert not [e for e in lab[device].get_logs() if "does not fit the profile" in e["message"]], device
    assert checked == 8
    assert lab.pressure.schema["units"] == {"channels.*.pressure": "mbar"}
    assert lab.rf.schema["units"] == {"channels.*.frequency": "Hz", "channels.*.power": "dBm", **{f"channels.*.{k}": u for k, u in (("frequency_min", "Hz"), ("frequency_max", "Hz"), ("power_min", "dBm"), ("power_max", "dBm"))}}


def test_positions_have_the_unit_of_the_profile_whatever_the_stage_counts_in(lab):
    linear, rotation = lab.elliptec_linear.state["channels"]
    assert (linear["unit"], rotation["unit"]) == ("um", "deg")
    lab.elliptec_linear.channels[0].set_position(12500.0)  # micrometres; the stage counts pulses per millimetre
    lab.elliptec_linear.update_positions()
    assert lab.elliptec_linear.state["channels"][0]["actual_position"] == pytest.approx(12500.0)
    assert lab.elliptec_linear.state["channels"][0]["target_position"] == 12500.0
    lab.elliptec_linear.channels[1].set_position(33.0)  # degrees stay degrees
    lab.elliptec_linear.update_positions()
    assert lab.elliptec_linear.state["channels"][1]["actual_position"] == pytest.approx(33.0, abs=0.01)  # in the stage's own steps
    assert [c["unit"] for c in lab.stage.state["channels"]] in (["um", "deg"], ["steps", "deg"], ["V", "deg"])  # a stage with modes follows its mode
    lab.stage.channels[0].set_mode("voltage")
    assert lab.stage.state["channels"][0]["unit"] == "V"
    lab.stage.channels[0].set_mode("closed_loop")
    assert lab.stage.state["channels"][0]["unit"] == "um"


# --- Pfeiffer turbo pumps ---------------------------------------------------------------------------------------------------

def test_turbo_pumps_run_up_and_down_and_the_state_shows_the_effect_when_the_action_returns(lab):
    pumps = lab.turbo
    assert pumps.state["simulated"] is True and [(c["name"], c["label"]) for c in pumps.state["channels"]] == [("turbo_1", "Turbo 1"), ("turbo_2", "Turbo 2")]
    assert pumps.state["channels"][0]["is_running"] is False and pumps.state["channels"][0]["status"] == "ok"
    pumps.channels[0].set_speed(600)
    pumps.channels[0].start()
    assert pumps.state["channels"][0]["is_running"] is True and pumps.state["channels"][0]["target_speed"] == 600
    assert pumps.state["channels"][1]["is_running"] is False  # the other pump is not affected
    wait_for(lambda: pumps.state["channels"][0]["actual_speed"] >= 590, 10, "the pump to reach its speed")
    assert pumps.state["channels"][0]["power"] > 0 and pumps.state["channels"][0]["error_code"] is None
    pumps.channels[0].set_standby(True)
    assert pumps.state["channels"][0]["is_standby"] is True
    pumps.channels[0].stop()
    assert pumps.state["channels"][0]["is_running"] is False
    wait_for(lambda: pumps.state["channels"][0]["actual_speed"] == 0, 10, "the pump to stand still")


def test_turbo_pumps_refuse_nonsense_and_say_why(lab):
    with pytest.raises(IndexError, match="no channel 5"):
        lab.turbo.channels[5]
    with pytest.raises(RemoteError, match="between 0 and 1500"):
        lab.turbo.channels[0].set_speed(5000)


class FakeDriveUnit:
    """What a TM 700 does, with faults that can be switched on."""

    def __init__(self, fail_reading=False, garble=0):
        self.fail_reading, self.garble, self.running, self.speed = fail_reading, garble, False, 0

    def read_fast(self):
        if self.fail_reading:
            raise OSError("no answer from the drive unit")
        return float(self.speed), 0.2, 50, self.running

    def read_slow(self):
        return 24.0, 99, "Err043", False, 800

    def set_running(self, running):
        self.running = running
        self.speed = 800 if running else 0

    def set_target(self, speed):
        pass

    def set_standby(self, standby):
        pass

    def close(self):
        pass


def turbo(units, **config):
    spec = importlib.util.spec_from_file_location("pfeiffer_turbo_pump", ROOT / "drivers" / "pfeiffer_turbo_pump.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class Device(module.PfeifferTurboPump):
        def _open(self, channel):  # the real one would open the serial port; here the unit is given (or missing)
            unit = units[channel]
            if isinstance(unit, Exception):
                self._units[channel] = None
                self._next_try[channel] = time.monotonic() + self.reconnect_s
                self._fail(channel, f"not connected: {unit}")
            else:
                self._units[channel] = unit
                self._poll(channel, slow=True)

    device = Device()
    pumps = [{"name": f"Pump {i}", "port": f"COM{i}"} for i in range(len(units))]
    device._setup("turbo", coerce_config(Device, {"pumps": pumps, "poll_s": 0.05, "reconnect_s": 0.2, "attempts": 2, **config}))
    device.connect()
    return device


def test_turbo_pumps_speak_the_pfeiffer_protocol_and_share_one_bus():
    """Two drive units on one RS-485 port (one transport), a third address where nobody answers, a garbled reply that is asked
    again, and a value the drive unit refuses."""
    spec = importlib.util.spec_from_file_location("pfeiffer_turbo_pump", ROOT / "drivers" / "pfeiffer_turbo_pump.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert m.telegram(1, m.ACTUAL_SPEED) == "0010030902=?107"  # the example of the drive units' manuals

    class Bus(Transport):
        def __init__(self, **kw):
            super().__init__(**kw)
            self.units = {a: {m.STANDBY: False, m.PUMPING: False, m.ERROR_CODE: "000000", m.SET_SPEED: 1000, m.ACTUAL_SPEED: 0,
                              m.CURRENT: 0.25, m.HOURS: 99, m.VOLTAGE: 24.0, m.POWER: 0} for a in (1, 2)}
            self.out, self.garble, self.sent = b"", 1, []

        def _open(self): pass
        def _close(self): pass

        def _send(self, data):
            self.sent.append(data)
            address, parameter, value = m.answer(data.decode())
            if address not in self.units:
                return  # nobody at that address
            kind, unit = m.TYPES[parameter], self.units[address]
            if value == "=?":
                reply = unit[parameter] if kind == "text" else m.encode(kind, unit[parameter])
            elif parameter == m.SET_SPEED and int(value) > 1200:
                reply = "_RANGE"
            else:
                unit[parameter], reply = m.decode(kind, value), value
                if parameter == m.PUMPING:
                    unit[m.ACTUAL_SPEED] = 800 if unit[m.PUMPING] else 0
            line = m.telegram(address, parameter, reply)
            if self.garble:
                self.garble, line = self.garble - 1, line[:-3] + ("001" if line[-3:] != "001" else "002")
            self.out += (line + "\r").encode()

        def _recv_some(self, timeout):
            data, self.out = self.out, b""
            if not data:
                time.sleep(min(timeout, 0.01))
            return data

    buses = []

    class Device(m.PfeifferTurboPump):
        def _open_port(self, name):
            buses.append(Bus(timeout=0.2, termination="\r", read_termination="\r", min_interval=self.pause_s))
            return buses[-1]

    device = Device()
    pumps = [{"port": "COM3", "address": 1}, {"port": "COM3", "address": 2}, {"port": "COM3", "address": 5}]
    device._setup("turbo", coerce_config(Device, {"pumps": pumps, "pause_s": 0.0}))
    device.connect()
    assert len(buses) == 1  # one port for the bus
    first, second, missing = device.state["channels"]
    assert first["status"] == "ok" and first["voltage"] == 24.0 and first["current"] == 0.25 and first["error_code"] is None
    assert second["status"] == "ok" and missing["status"].startswith("not connected") and missing["actual_speed"] is None
    device.start(1)
    assert device.state["channels"][1]["is_running"] is True and device.state["channels"][1]["actual_speed"] == 800.0
    assert buses[0].units[1][m.PUMPING] is False  # the other pump was not touched
    assert b"0021001006111111" in b"".join(buses[0].sent)  # address 2, set, parameter 010, six characters of yes
    with pytest.raises(ValueError, match="out of range"):
        device.set_speed(0, 1400)
    device.close()


def test_a_pump_that_is_not_connected_does_not_stop_the_other_and_is_connected_later():
    unit = FakeDriveUnit()
    units = [OSError("port COM0 not found"), unit]
    device = turbo(units)
    first, second = device.state["channels"]
    assert first["status"] == "not connected: port COM0 not found" and first["actual_speed"] is None and first["is_running"] is None
    assert second["status"] == "ok" and second["actual_speed"] == 0.0
    assert second["error_code"] == "Err043"  # the unit's own error is reported as it is
    with pytest.raises(RuntimeError, match="Pump 0 is not connected"):
        device.start(0)
    device.start(1)
    assert device.state["channels"][1]["is_running"] is True
    units[0] = FakeDriveUnit()  # the cable is plugged in
    run_until(device, lambda: device.state["channels"][0]["status"] == "ok", 5)


def test_reading_errors_become_a_channel_status_with_no_old_values_and_are_logged_once(caplog):
    unit = FakeDriveUnit()
    device = turbo([unit])
    assert device.state["channels"][0]["status"] == "ok"
    unit.fail_reading = True
    with caplog.at_level("WARNING"):
        run_until(device, lambda: device.state["channels"][0]["status"].startswith("error"))
        time.sleep(0.3)
    channel = device.state["channels"][0]
    assert channel["status"] == "error: no answer from the drive unit"
    assert channel["actual_speed"] is None and channel["is_running"] is None and channel["power"] is None  # never the old numbers
    assert len([r for r in caplog.records if "no answer" in r.getMessage()]) == 1
    unit.fail_reading = False
    device._stop.clear()  # run_until stopped the device
    run_until(device, lambda: device.state["channels"][0]["status"] == "ok")
    assert device.state["channels"][0]["actual_speed"] == 0.0


def test_channel_names_come_from_the_framework_and_the_driver_knows_nothing_about_them():
    controller = FakeController(["0,1.5e-07,2,1.0e+03", "0,1.6e-07,3,0.0e+00"])
    device = pfeiffer(controller, channel_names=["Fore vacuum", "Chamber"])
    device.connect()
    run_until(device, lambda: len(device.state["channels"]) == 2)
    assert "name" not in device.state["channels"][0]  # the driver did nothing for it
    snapshot = plain(device.state)
    name_channels(snapshot, device.channel_names)  # what the worker sends
    assert [(c["name"], c["label"]) for c in snapshot["channels"]] == [("fore_vacuum", "Fore vacuum"), ("chamber", "Chamber")]


def test_scpi_generator_goes_offline_when_the_link_drops_and_comes_back(lab):
    rf = lab.scpi_rf
    assert rf.state["simulated"] is True and rf.state["identity"].startswith("Simulated")
    rf.channels[0].set_frequency(2.5e9)
    rf.channels[0].set_power(-12.5)
    rf.channels[0].set_on(True)
    assert rf.state["channels"][0] == {"name": "channel_0", "label": "Channel 0", "frequency": 2.5e9, "power": -12.5, "is_on": True,
                                       "frequency_min": 9e3, "frequency_max": 6e9, "power_min": -120.0, "power_max": 25.0}  # the optional limits
    with pytest.raises(RemoteError, match="outside"):
        rf.channels[0].set_frequency(1e12)
    rf.simulate_connection_loss(3.0)
    wait_for(lambda: rf.status == "offline", 15, "offline")
    assert rf.error  # the reason
    assert rf.state["channels"][0]["frequency"] == 2.5e9  # the last values stay
    with pytest.raises(RemoteError, match="offline"):
        rf.channels[0].set_frequency(1e9)
    wait_for(lambda: rf.status == "ready", 30, "back online")
    assert rf.state["channels"][0]["frequency"] == 2.5e9
    assert rf.state["channels"][0]["is_on"] is True  # read back from the instrument, which kept it; a reconnect never switches anything on
    rf.channels[0].set_frequency(1e9)
    assert rf.state["channels"][0]["frequency"] == 1e9


def test_an_instrument_that_is_off_at_start_is_offline_not_an_error_and_starts_when_it_is_on(lab, tmp_path_factory):
    device = lab.switched_off
    wait_for(lambda: device.status == "offline", 20, "offline")
    device.restart()  # the waits between attempts double up to 30 s and this device has been off since the first test: from a fresh start the next attempt is a second or two away
    wait_for(lambda: device.status != "offline", 10, "the restart")
    wait_for(lambda: device.status == "offline", 20, "offline again")
    assert "refused" in device.error
    with pytest.raises(RemoteError, match="offline"):
        device.get_value()
    (tmp_path_factory.getbasetemp() / "switch_on").write_text("on")
    wait_for(lambda: device.status == "ready", 30, "ready once the instrument is on")
    assert device.get_value() == 1.0


def elliptec(channels, **config):
    spec = importlib.util.spec_from_file_location("thorlabs_elliptec", ROOT / "drivers" / "thorlabs_elliptec.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    device = module.ThorlabsElliptec()
    device._setup("stages", coerce_config(module.ThorlabsElliptec, {"simulate": True, "channels": channels, "retry_delay_s": 0.01, "min_interval_s": 0.0, **config}))
    device.connect()
    return module, device


def test_elliptec_speaks_the_ellx_protocol_and_reports_the_stages_errors():
    """The simulated stages answer the protocol as the real ones do, so this runs the driver's own protocol code."""
    module, device = elliptec([{"address": "a"}, {"type": "linear", "address": "3"}, {"type": "slider", "address": "9"}, {"type": "iris", "address": "F"}])
    assert [(c["type"], c["model"]) for c in device.state["channels"]] == [("rotation", "ELL14"), ("linear", "ELL20"), ("discrete", "ELL9"), ("linear", "ELL15")]  # a type left out comes from the model
    assert module.hex32(-1) == "FFFFFFFF" and module.signed32("FFFFFFFF") == -1  # positions are signed 32-bit
    assert module.parse_info("0E11400123201717000168" + "00023000")["pulses"] == 143360

    device.set_position(0, 90.0)
    assert device.state["channels"][0]["actual_position"] == pytest.approx(90.0, abs=0.01) and device.state["channels"][0]["is_moving"] is False
    device.move_by(0, -100.0)  # a rotation stage goes on from 360
    assert device.state["channels"][0]["actual_position"] == pytest.approx(350.0, abs=0.01)
    device.set_position(1, 12500.0)
    device.home(1)
    assert device.state["channels"][1]["actual_position"] == 0.0 and device.state["channels"][1]["target_position"] == 0.0
    device.set_position(2, 4)
    assert device.state["channels"][2]["actual_position"] == 4.0
    with pytest.raises(ValueError, match="slots 1 to 4"):
        device.set_position(2, 5)
    device.move_by(2, -1)  # a slider goes a slot back
    assert device.state["channels"][2]["actual_position"] == 3.0 and device.state["channels"][2]["target_position"] == 3.0
    with pytest.raises(ValueError, match="whole number"):
        device.move_by(2, 0.5)
    device.set_position(3, 5360.0)  # the ELL15's guide: "Move device to 5.36 mm" is ma000014F0
    assert device._transport.stages["F"]["position"] == 0x14F0 and device.state["channels"][3]["actual_position"] == 5360.0
    with pytest.raises(ValueError, match="1000 to 11500 um"):
        device.set_position(3, 500.0)  # the aperture closes to Ø1 mm, no further
    with pytest.raises(ValueError, match="1000 to 11500 um"):
        device.move_by(3, 7000.0)
    device.set_speed(0, 60)
    assert device.state["channels"][0]["speed"] == 60

    bus = device._transport
    bus.fail_next["A"] = 4  # value out of range: a refusal, the stage is fine
    with pytest.raises(ValueError, match="status 4: value out of range"):
        device.set_position(0, 10.0)
    assert device.state["channels"][0]["status"] == "ok"
    bus.fail_next["A"] = 11  # a motor error: the caller and the channel say so
    with pytest.raises(RuntimeError, match="motor error"):
        device.set_position(0, 10.0)
    assert device.state["channels"][0]["status"].startswith("error: ") and "motor error" in device.state["channels"][0]["status"]
    device.set_position(0, 10.0)
    assert device.state["channels"][0]["status"] == "ok"

    bus._out = b"3PO00000010\r\nAB\r\n"  # another stage's line and noise before the answer: read past
    device.update_positions()
    assert device.state["channels"][0]["actual_position"] == pytest.approx(10.0, abs=0.01)
    device.close()


def test_elliptec_channels_move_at_the_same_time_and_stop():
    import threading
    module, device = elliptec([{"address": "0"}, {"address": "1"}])
    device._transport.move_s = 3.0  # long, so that the moves overlap even when a busy CI runner starts the second thread late
    results = {}

    def run(name, call):
        try:
            results[name] = call()
        except Exception as e:
            results[name] = e

    moves = [threading.Thread(target=run, args=(i, lambda i=i: device.set_position(i, 90.0))) for i in (0, 1)]
    for t in moves:
        t.start()
    time.sleep(0.2)
    assert [c["is_moving"] for c in device.state["channels"]] == [True, True]
    device.update_positions()  # leaves the moving channels alone instead of waiting for them
    for t in moves:
        t.join()
    (_, start0, end0), (_, start1, end1) = device._transport.moves[-2:]
    assert max(start0, start1) < min(end0, end1), "the second move waited for the first"
    assert results == {0: None, 1: None} and [c["actual_position"] for c in device.state["channels"]] == [pytest.approx(90.0, abs=0.01)] * 2

    device._transport.move_s = 4.0  # the stop comes long before the end, even on a slow runner
    mover = threading.Thread(target=run, args=("move", lambda: device.set_position(0, 0.0)))
    mover.start()
    time.sleep(0.4)
    device.stop(0)  # returns when the move has ended and the state says where
    channel = device.state["channels"][0]
    assert not channel["is_moving"] and 0 < channel["actual_position"] < 90 and channel["target_position"] == channel["actual_position"]
    mover.join()
    assert isinstance(results["move"], InterruptedError)
    device._transport.move_s = 0.05
    device.stop()  # nothing moves: nothing happens
    device.set_position(0, 10.0)  # a stop before does not stop the next move
    assert device.state["channels"][0]["actual_position"] == pytest.approx(10.0, abs=0.01)

    device._transport.cannot_stop.add("1")
    device._transport.move_s = 1.5
    mover = threading.Thread(target=run, args=("move", lambda: device.set_position(1, 0.0)))
    mover.start()
    time.sleep(0.3)
    with pytest.raises(ValueError, match="channel 1 \\(ELL14\\) cannot stop a move"):
        device.stop(1)
    mover.join()
    assert results["move"] is None and device.state["channels"][1]["actual_position"] == 0.0


def test_elliptec_drops_a_late_reply_and_refuses_a_type_that_does_not_fit_the_stage():
    module, device = elliptec([{"type": "rotation", "address": "0"}], move_timeout_s=0.01, attempts=1)
    with pytest.raises(TimeoutError, match="The stage at address 0 did not report the end of 'ma'"):
        device.set_position(0, 45.0)  # the stage needs longer than that: its reply comes late
    time.sleep(0.1)
    device.update_positions()  # not answered by the late reply of the move, which is read away first
    assert device.state["channels"][0]["actual_position"] == pytest.approx(45.0, abs=0.01) and device.state["channels"][0]["status"] == "ok"

    bus = module._Bus(module._FakeBus({"5": "rotation"}, timeout=0.5, termination="", read_termination="\r\n").open(), lambda what, access, attempts=None: access())
    with pytest.raises(ValueError, match="ELL14 \\(rotation\\), not linear"):
        module._Stage(bus, "5", "linear", 1.0, "Channel 0")


