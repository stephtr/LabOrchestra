"""laborchestra check: mistakes in device, procedure and widget files are found without hardware or a server."""

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from laborchestra import check

GOOD_DEVICE = '''
from laborchestra import Device, action
from laborchestra.profiles import PressureSensor


class Gauge(Device):
    """Two simulated channels."""

    profiles = [PressureSensor]
    simulate = True
    state = {"simulated": True, "channels": [{"pressure": 1e-3, "status": "ok"}, {"pressure": 2e-3, "status": "ok"}]}

    @action
    def set_pressure(self, channel: int, pressure: float):
        self.state["channels"][channel]["pressure"] = pressure
'''


def workspace(tmp_path: Path, files: dict[str, str], devices: dict | None = None) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "devices.json").write_text(json.dumps({"devices": devices or {}}))
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(textwrap.dedent(text))
    return tmp_path


def run(capsys, *args) -> tuple[int, str]:
    code = check.main([*map(str, args)])
    return code, capsys.readouterr().out


def results(capsys, *args) -> tuple[int, dict]:
    code, out = run(capsys, "--json", *args)
    return code, {f["file"]: f for f in json.loads(out)["files"]}


def messages(found: dict) -> str:
    return "\n".join(f"{p['level']}: {p['message']}" for p in found["problems"])


def test_a_good_device_passes_and_says_what_it_is(tmp_path, capsys):
    ws = workspace(tmp_path, {"devices/gauge.py": GOOD_DEVICE})
    code, found = results(capsys, ws / "devices/gauge.py")
    assert code == 0
    gauge = found["devices/gauge.py"]
    assert gauge["ok"] and gauge["kind"] == "device" and "fits pressure_sensor" in gauge["summary"]
    assert not [p for p in gauge["problems"] if p["level"] != "note"], gauge  # the channel names are the worker's: no false "name is missing"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (GOOD_DEVICE.replace("def set_pressure", "def SetPressure"), "snake_case"),  # a name the wire would refuse
        (GOOD_DEVICE.replace("profiles = [PressureSensor]", "profiles = [Positioner]").replace("import PressureSensor", "import Positioner"), "set_position"),  # the profile's action is missing
        (GOOD_DEVICE.replace('state = {', 'persist = ["setpoint"]\n    state = {'), "Persisted key 'setpoint'"),
        (GOOD_DEVICE.replace('"simulated": True,', '"simulated": True, "history": list(range(1000)),'), "too large"),
        (GOOD_DEVICE + "\nclass Second(Gauge):\n    pass\n", "2 Device classes"),
        ("x = 1\n", "no Device class and no @procedure"),
    ],
)
def test_mistakes_of_a_device_are_errors_that_say_what(tmp_path, capsys, source, expected):
    ws = workspace(tmp_path, {"devices/gauge.py": source})
    code, found = results(capsys, ws / "devices/gauge.py")
    assert code == 1 and not found["devices/gauge.py"]["ok"]
    assert expected in messages(found["devices/gauge.py"])


def test_parts_are_checked_and_a_misnamed_channel_parameter_is_noted(tmp_path, capsys):
    source = '''
from laborchestra import Device, Part, action
from laborchestra.profiles import AnalogOutput


class Outputs(Part):
    profiles = [AnalogOutput]
    state = {"channels": [{"target_voltage": 0.0}]}

    @action
    def set_voltage(self, channel: int, voltage: float):
        self.state["channels"][channel]["target_voltage"] = voltage

    @action
    def ramp(self, ch: int, to: float):
        pass


class Laser(Device):
    simulate = True
    outputs = Outputs()
    more_outputs = Outputs()
    state = {"simulated": True}

    @action
    def set_power(self, channel: int, power: float):
        pass
'''
    ws = workspace(tmp_path, {"devices/laser.py": source})
    code, found = results(capsys, ws / "devices/laser.py")
    text = messages(found["devices/laser.py"])
    assert code == 0 and "fits analog_output" in found["devices/laser.py"]["summary"], text  # the part's profile, at its mount
    assert "warning: Laser.set_power: its first parameter 'channel'" in text and "cannot be called" in text  # no channels of its own
    assert "note: Laser.outputs.ramp: its first parameter 'ch' looks like a channel" in text
    assert "warning: Laser: the profile analog_output is declared 2 times (more_outputs, outputs)" in text, text  # widgets would show only the first

    # an annotated attribute on a part reads like an option and is none: an error that says where it belongs
    ws = workspace(tmp_path / "b", {"devices/laser.py": source.replace("    profiles = [AnalogOutput]", "    profiles = [AnalogOutput]\n    gain: float = 2.0")})
    code, found = results(capsys, ws / "devices/laser.py")
    assert code == 1 and "a part has no options" in messages(found["devices/laser.py"]) and "self.device.gain" in messages(found["devices/laser.py"])

    # `channel` is the first parameter or nothing: anywhere else it would silently be an ordinary argument
    ws = workspace(tmp_path / "c", {"devices/laser.py": source.replace("def set_voltage(self, channel: int, voltage: float):", "def set_voltage(self, voltage: float, channel: int):")})
    code, found = results(capsys, ws / "devices/laser.py")
    assert code == 1 and "must be the first parameter" in messages(found["devices/laser.py"]), messages(found["devices/laser.py"])


def test_a_file_that_does_not_load_names_the_line_and_a_missing_library_the_header(tmp_path, capsys):
    ws = workspace(tmp_path, {"devices/broken.py": "from laborchestra import Device\n\nclass Broken(Device)\n    pass\n",
                              "devices/needs.py": "import no_such_library_here\n", "devices/fails.py": "x = 1\nraise RuntimeError('opened the port at import')\n"})
    code, found = results(capsys, ws / "devices/broken.py", ws / "devices/needs.py", ws / "devices/fails.py")
    assert code == 1
    assert found["devices/broken.py"]["problems"][0]["line"] == 3
    assert "# /// script" in messages(found["devices/needs.py"]) and "no_such_library_here" in messages(found["devices/needs.py"])
    assert found["devices/fails.py"]["problems"][0]["line"] == 2 and "opened the port at import" in messages(found["devices/fails.py"])


def test_a_file_that_receives_an_array_without_numpy_in_its_header_is_warned(tmp_path, capsys):
    service = """
        from laborchestra import Service


        class Watch(Service):
            def run(self):
                while self.running:
                    frequencies, values = self.lab.scope.get_fft(0, 0, 0)
                    self.sleep(1)
        """
    ws = workspace(tmp_path, {"services/plain.py": service, "services/with_numpy.py": '# /// script\n# dependencies = ["numpy"]\n# ///\n' + textwrap.dedent(service)})
    code, found = results(capsys, ws / "services/plain.py", ws / "services/with_numpy.py")
    assert 'dependencies = ["numpy"]' in messages(found["services/plain.py"]) and found["services/plain.py"]["problems"][0]["line"] == 8
    assert "numpy" not in messages(found["services/with_numpy.py"])


def test_a_procedure_may_use_only_what_it_declares_and_should_sleep_through_the_lab(tmp_path, capsys):
    ws = workspace(tmp_path, {"procedures/scan.py": '''
        import asyncio
        from laborchestra import procedure


        @procedure(devices=["rf", "ghost"])
        async def scan(lab, values: list[float]):
            for v in lab.progress(values):
                await lab.rf.set_frequency(v)
                await lab.pressure.channels[0].set_pressure(1.0)
                await lab.laser.set_power(1)
                await asyncio.sleep(1)
                await lab.sleep(1)
    '''}, devices={"rf": {"file": "devices/rf.py"}})
    code, found = results(capsys, ws / "procedures/scan.py")
    scan = found["procedures/scan.py"]
    assert code == 1 and scan["kind"] == "procedure"
    errors = {p["message"].split(" but ")[0]: p["line"] for p in scan["problems"] if p["level"] == "error"}
    assert errors == {"The procedure scan uses lab.pressure": 10, "The procedure scan uses lab.laser": 11}
    text = messages(scan)
    assert "calls asyncio.sleep" in text and "declares the device 'ghost', which devices.json does not have" in text
    assert "lab.rf" not in text and "lab.progress" not in text


def test_the_procedure_decorator_s_own_rules_are_reported(tmp_path, capsys):
    ws = workspace(tmp_path, {"procedures/p.py": "from laborchestra import procedure\n\n@procedure(on='recording.done')\nasync def p(lab):\n    pass\n"})
    code, found = results(capsys, ws / "procedures/p.py")
    assert code == 1 and "'recording.done' is not an event" in messages(found["procedures/p.py"])


def test_without_files_the_whole_workspace_is_checked(tmp_path, capsys, monkeypatch):
    ws = workspace(tmp_path, {"devices/gauge.py": GOOD_DEVICE, "procedures/p.py": "from laborchestra import procedure\n\n@procedure\nasync def p(lab):\n    await lab.sleep(1)\n",
                              "services/_helper.py": "raise RuntimeError('not a device')\n"})
    monkeypatch.chdir(ws / "devices")
    code, out = run(capsys)
    assert code == 0
    assert "devices/gauge.py: ok" in out and "procedures/p.py: ok" in out and "_helper" not in out


def test_a_widget_is_built_as_the_server_builds_it(tmp_path, capsys):
    if not check.find_esbuild():
        pytest.skip("no esbuild here")
    ws = workspace(tmp_path, {
        "widgets/good.tsx": "import { useDevice } from '@laborchestra/widget';\nexport const meta = { title: 'Good', size: 'S' };\nexport default function Good({ id }: { id: string }) { const d = useDevice(id); return <div>{String(d.status)}</div>; }\n",
        "widgets/no_meta.tsx": "export default function X() { return <div/>; }\n",
        "widgets/broken.tsx": "export const meta = {title: 'x', size: 'S'};\nexport default function X() { return <div>; }\n",
    })
    code, found = results(capsys, ws / "widgets/good.tsx", ws / "widgets/no_meta.tsx", ws / "widgets/broken.tsx")
    assert code == 1
    assert found["widgets/good.tsx"]["ok"] and found["widgets/good.tsx"]["kind"] == "widget"
    assert "no meta" in messages(found["widgets/no_meta.tsx"])
    assert "does not build" in messages(found["widgets/broken.tsx"]) and found["widgets/broken.tsx"]["problems"][0]["line"] == 2


def hook(payload: dict) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "laborchestra.cli", "check", "--hook"], input=json.dumps(payload), capture_output=True, text=True)


def test_as_a_claude_code_hook_it_reports_a_mistake_and_leaves_other_files_alone(tmp_path):
    ws = workspace(tmp_path / "ws", {"devices/gauge.py": GOOD_DEVICE, "devices/bad.py": GOOD_DEVICE.replace("def set_pressure", "def SetPressure"), "notes.py": "raise SystemExit"})
    good = hook({"tool_name": "Write", "tool_input": {"file_path": str(ws / "devices/gauge.py")}})
    assert good.returncode == 0 and good.stderr == ""
    bad = hook({"tool_name": "Edit", "cwd": str(ws), "tool_input": {"file_path": "devices/bad.py"}})
    assert bad.returncode == 2 and "SetPressure" in bad.stderr and "laborchestra check found mistakes" in bad.stderr
    assert hook({"tool_input": {"file_path": str(ws / "notes.py")}}).returncode == 0  # not a device, procedure or widget folder
    elsewhere = tmp_path / "elsewhere.py"
    elsewhere.write_text("raise SystemExit")
    assert hook({"tool_input": {"file_path": str(elsewhere)}}).returncode == 0  # not in a workspace
    assert hook({}).returncode == 0 and subprocess.run([sys.executable, "-m", "laborchestra.cli", "check", "--hook"], input="not json", capture_output=True, text=True).returncode == 0


def test_a_file_with_its_own_dependencies_is_checked_in_an_environment_that_has_them(tmp_path, capsys):
    import shutil

    if not shutil.which("uv"):
        pytest.skip("no uv here")
    source = "# /// script\n# dependencies = [\"tomli-w\"]\n# ///\nimport tomli_w\n" + GOOD_DEVICE
    ws = workspace(tmp_path, {"devices/gauge.py": source})
    code, found = results(capsys, ws / "devices/gauge.py")
    assert code == 0, found
    assert "fits pressure_sensor" in found["devices/gauge.py"]["summary"]
