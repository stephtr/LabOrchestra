"""The server keeps .vscode/launch.json and the guides for AI assistants in the workspace up to date by itself."""

import json
import shutil

import laborchestra
from helpers import DEVICES, PASSPHRASE, build_server, free_port, launch, stop_server, wait_for


def test_the_workspace_gets_its_debug_configurations_and_ai_guides_and_keeps_them_current(tmp_path):
    build_server()
    workspace, data = tmp_path / "ws", tmp_path / "data"
    (workspace / "devices").mkdir(parents=True)
    shutil.copy(DEVICES / "knob.py", workspace / "devices" / "knob.py")
    (workspace / "devices.json").write_text(json.dumps({"devices": {"knob": {"file": "devices/knob.py"}}}))
    (workspace / "AGENTS.md").write_text("# our lab\n")
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url, env={"LABORCHESTRA_WORKSPACE_FILES": "true"})
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            lab.knob.wait_ready(60)
            launch_json = workspace / ".vscode" / "launch.json"
            wait_for(lambda: launch_json.exists(), 60, "launch.json written by itself")
            names = [c["name"] for c in json.loads(launch_json.read_text())["configurations"]]
            assert names == ["LabOrchestra: debug knob"]
            skill = workspace / ".claude" / "skills" / "laborchestra-device" / "SKILL.md"
            wait_for(lambda: skill.exists(), 30, "the skills")
            assert (workspace / "CLAUDE.md").read_text().strip() == "@AGENTS.md"
            assert (workspace / "AGENTS.md").read_text() == "# our lab\n"  # the lab's own file stays

            # a new device: its configuration follows without anybody asking
            shutil.copy(DEVICES / "knob.py", workspace / "devices" / "knob2.py")
            lab.add_device("knob2", file="devices/knob2.py")
            wait_for(lambda: "LabOrchestra: debug knob2" in launch_json.read_text(), 90, "the configuration of the new device")
            settings = workspace / ".vscode" / "settings.json"
            wait_for(lambda: settings.exists(), 30, "settings.json with the interpreter")
            interpreter = json.loads(settings.read_text())["python.defaultInterpreterPath"]
            assert (workspace / ".vscode").is_dir() and __import__("pathlib").Path(interpreter).exists()  # an interpreter that has laborchestra: the editor stops complaining
            settings.write_text(json.dumps({"python.defaultInterpreterPath": "/the/users/own/python", "editor.tabSize": 2}))
            shutil.copy(DEVICES / "knob.py", workspace / "devices" / "knob3.py")
            lab.add_device("knob3", file="devices/knob3.py")
            wait_for(lambda: "LabOrchestra: debug knob3" in launch_json.read_text(), 90, "the next change")
            assert json.loads(settings.read_text()) == {"python.defaultInterpreterPath": "/the/users/own/python", "editor.tabSize": 2}  # the user's choice stays
            before = launch_json.stat().st_mtime_ns
            lab.knob2.wait_ready(60)
            assert launch_json.stat().st_mtime_ns == before  # nothing changed: the file is not rewritten
    finally:
        print(stop_server(process, log, workspace, url))
