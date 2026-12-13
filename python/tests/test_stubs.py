"""The server writes the types of the lab's devices for editors: typings/laborchestra_lab.pyi (Python) and widgets/laborchestra-devices.d.ts (TypeScript)."""

import inspect
import json
import shutil
import subprocess
import sys
import types
import time
import typing

import laborchestra
from helpers import DEVICES, PASSPHRASE, ROOT, build_server, free_port, launch, stop_server, wait_for

TSC = ROOT / "client" / "node_modules" / ".bin" / ("tsc.cmd" if sys.platform == "win32" else "tsc")

PROCEDURE = '''from typing import TYPE_CHECKING

from laborchestra import procedure

if TYPE_CHECKING:
    from laborchestra_lab import ProcedureLab


@procedure(devices=["gauge"])
async def typed(lab: "ProcedureLab", pressure: float = 1e-3, channel: int = 0):
    await lab.gauge.channels[channel].set_pressure(pressure)
    return lab.gauge.state["channels"][channel]["pressure"]
'''


CRYO = '''from laborchestra import Device, action


class Cryo(Device):
    persist = ["setpoint"]
    state = {"setpoint": 4.5, "inputs": [{"temperature": 4.2, "status": "ok"}], "heater_power": 0.5, "faults": 0}

    @action
    def set_setpoint(self, kelvin: float):
        self.state["setpoint"] = kelvin

    @action
    def lose_heater(self):
        self.state["heater_power"] = None
'''


def load_stub(path) -> types.ModuleType:
    """The stub is plain Python as well (inner types first): run it, so that its classes can be looked at."""
    module = types.ModuleType("laborchestra_lab")
    exec(compile(path.read_text(), str(path), "exec"), module.__dict__)
    return module


def test_the_types_of_the_devices_are_written_for_editors(tmp_path):
    build_server()
    workspace, data = tmp_path / "ws", tmp_path / "data"
    for folder in ("devices", "procedures", "widgets"):
        (workspace / folder).mkdir(parents=True)
    shutil.copy(DEVICES / "demo_pressure.py", workspace / "devices" / "demo_pressure.py")
    (workspace / "procedures" / "typed.py").write_text(PROCEDURE)
    (workspace / "devices" / "cryo.py").write_text(CRYO)
    (workspace / "devices.json").write_text(json.dumps({"devices": {
        "gauge": {"file": "devices/demo_pressure.py"},
        "counter": {"driver": "demo_counter", "config": {"tick_s": 0.1}},
        "cryo": {"file": "devices/cryo.py"},
        "get_logs": {"file": "devices/demo_pressure.py"},  # a name of the lab itself (refused for a new device): it runs, and the log says to rename it
    }}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url, env={"LABORCHESTRA_WORKSPACE_FILES": "true"})
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            lab.gauge.wait_ready(60)
            lab.counter.wait_ready(60)
            stub = workspace / "typings" / "laborchestra_lab.pyi"
            dts = workspace / "widgets" / "laborchestra-devices.d.ts"
            wait_for(lambda: stub.exists() and "class GaugeDevice" in stub.read_text() and "class CounterDevice" in stub.read_text(), 60, "the Python stub")
            wait_for(lambda: dts.exists() and "counter:" in dts.read_text(), 30, "the TypeScript types")

            # Python: devices, actions with their parameters, the state as TypedDicts
            module = load_stub(stub)
            hints = typing.get_type_hints(module.Lab)
            assert hints["gauge"] is module.GaugeDevice and hints["counter"] is module.CounterDevice
            assert "get_logs" not in module.Lab.__dict__.get("__annotations__", {})  # lab.get_logs is the lab's method
            assert typing.get_type_hints(module.AsyncLab)["gauge"] is module.GaugeAsyncDevice
            assert typing.get_type_hints(module.ProcedureLab)["gauge"] is module.GaugeProcedureDevice
            assert issubclass(module.Lab, laborchestra.Lab) and issubclass(module.ProcedureLab, laborchestra.procedures.Run)
            # a channel action is on the channel, without its channel parameter: lab.gauge.chamber.set_pressure(1e-3)
            assert "set_pressure" not in vars(module.GaugeDevice)
            signature = inspect.signature(module.GaugeChannel.set_pressure)
            assert [(p.name, p.annotation) for p in list(signature.parameters.values())[1:]] == [("pressure", float)]
            assert typing.get_type_hints(module.GaugeDevice)["chamber"] is module.GaugeChannel  # the channels' names, from their labels
            # an optional parameter has its real default, not "..." (which Pylance reports as a value of the wrong type)
            assert inspect.signature(module.CounterDevice.fail).parameters["message"].default == "failed on purpose"
            assert "= ...)" not in stub.read_text()
            assert inspect.iscoroutinefunction(module.GaugeAsyncChannel.set_pressure) and not inspect.iscoroutinefunction(module.GaugeChannel.set_pressure)
            state = typing.get_type_hints(module.GaugeState)
            assert set(state) == {"simulated", "process_id", "channels"} and state["simulated"] is bool
            channel = typing.get_args(state["channels"])[0]
            # the profile says what a field may be: an invalid pressure is None, even if every reading so far was valid
            assert typing.get_type_hints(channel) == {"pressure": float | None, "status": str, "name": str, "label": str}  # the channel's name and label are part of what leaves the worker
            assert "set_channel" in vars(module.CounterChannel) and "increment" in vars(module.CounterProcedureDevice)

            # without a profile: a number beside a status may be None (the device contract's rule for an invalid reading); the rest is as seen
            lab.cryo.wait_ready(60)
            wait_for(lambda: "class CryoDevice" in stub.read_text(), 30, "the cryo's types")
            cryo = typing.get_type_hints(load_stub(stub).CryoState)
            assert typing.get_type_hints(typing.get_args(cryo["inputs"])[0])["temperature"] == float | None
            assert cryo["heater_power"] is float and cryo["faults"] is int and cryo["setpoint"] is float
            # a value seen later is remembered: heater_power was None once, so it is typed as such
            lab.cryo.lose_heater()
            lab.restart_device("gauge")  # a device that starts makes the types be written again (and every minute)
            wait_for(lambda: typing.get_type_hints(load_stub(stub).CryoState)["heater_power"] == float | None, 30, "None was seen")
            # a remembered float stays a float after a restart (the settings file wrote 20.0 as 20, which came back as an int)
            lab.cryo.set_setpoint(20)
            wait_for(lambda: (data / "settings" / "cryo.json").exists() and "20.0" in (data / "settings" / "cryo.json").read_text(), 10, "saved")
            lab.restart_device("cryo")
            wait_for(lambda: lab.cryo.status == "ready" and lab.cryo.state.get("heater_power") == 0.5, 30, "cryo again")
            assert lab.cryo.state["setpoint"] == 20 and isinstance(lab.cryo.state["setpoint"], float)
            lab.gauge.wait_ready(60)

            # a procedure that names the lab's type from the stub still has its form, and runs
            [described] = [p for p in lab.list_procedures() if p["name"] == "typed"]
            assert not described.get("error"), described
            assert [p["name"] for p in described["params"]] == ["pressure", "channel"] and described["params"][0]["type"] == "float"
            run = lab.start_procedure("typed", pressure=2e-3)
            assert lab.wait_for_run(run["id"], 60)["status"] == "finished"

            # TypeScript: the devices join the SDK's Devices, so useDevice('gauge') knows them
            text = dts.read_text()
            assert text.startswith("// Generated by LabOrchestra") and "set_pressure: (pressure: number) => unknown;" in text
            if TSC.exists():
                shutil.copy(ROOT / "templates" / "widget" / "laborchestra-widget.d.ts", workspace / "widgets" / "laborchestra-widget.d.ts")
                types_dir = ROOT / "client" / "node_modules" / "@types"
                config = {"compilerOptions": {"strict": True, "noEmit": True, "skipLibCheck": False, "types": [], "typeRoots": [str(types_dir)],
                                              "paths": {"react": [str(types_dir / "react")]}, "module": "esnext", "moduleResolution": "bundler", "target": "es2022"},
                          "files": ["laborchestra-widget.d.ts", "laborchestra-devices.d.ts", "check.ts"]}
                (workspace / "widgets" / "tsconfig.json").write_text(json.dumps(config))

                def tsc(code: str) -> subprocess.CompletedProcess:
                    (workspace / "widgets" / "check.ts").write_text("import { useDevice } from '@laborchestra/widget';\n" + code)
                    return subprocess.run([str(TSC), "-p", str(workspace / "widgets" / "tsconfig.json")], capture_output=True, text=True)

                good = tsc("const d = useDevice('gauge');\nconst p: number | null | undefined = d?.state.channels[0].pressure;\n"
                           "d?.channelAction(0, 'set_pressure', 1e-3);\nd?.channelAction('chamber', 'set_pressure', 1e-3);\nconst other = useDevice('not_typed');\nconst x: unknown = other?.state.anything;\n")
                assert good.returncode == 0, good.stdout + good.stderr
                for wrong in ("useDevice('gauge')?.state.chanels;", "useDevice('gauge')?.channelAction(0, 'set_presure', 1);",
                              "useDevice('gauge')?.channelAction(0, 'set_pressure', 'one');", "useDevice('counter')?.action('increment', 1);"):
                    bad = tsc(wrong + "\n")
                    assert bad.returncode != 0, wrong

            # the lab's own file of that name is left alone
            dts.write_text("// mine\n")
            stub_before = stub.read_text()
            lab.restart_device("gauge")
            lab.gauge.wait_ready(60)
            wait_for(lambda: stub.read_text() == stub_before, 10, "the stub stays the same")
            time.sleep(4)
            assert dts.read_text() == "// mine\n"
    finally:
        server_log = stop_server(process, log, workspace, url)
    assert "Device get_logs should be renamed in devices.json" in server_log
