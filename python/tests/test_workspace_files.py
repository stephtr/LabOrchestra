"""The server makes the workspace's folders and .gitignore, and keeps .vscode/launch.json and the guides for AI assistants in the workspace up to date by itself."""

import json
import shutil
import subprocess

import laborchestra
from helpers import DEVICES, PASSPHRASE, build_server, free_port, launch, stop_server, wait_for


def test_the_workspace_gets_its_debug_configurations_and_ai_guides_and_keeps_them_current(tmp_path):
    build_server()
    workspace, data = tmp_path / "ws", tmp_path / "data"
    (workspace / "devices").mkdir(parents=True)
    shutil.copy(DEVICES / "knob.py", workspace / "devices" / "knob.py")
    (workspace / "devices.json").write_text(json.dumps({"devices": {"knob": {"file": "devices/knob.py"}}}))
    (workspace / "AGENTS.md").write_text("# our lab\n")
    own = {"permissions": {"allow": ["Bash(ls)"]}, "hooks": {"PostToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"}]}]}}
    (workspace / ".claude").mkdir()
    (workspace / ".claude" / "settings.local.json").write_text(json.dumps(own))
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
            # the folders of a workspace, and a .gitignore for what each computer makes
            assert all((workspace / f).is_dir() for f in ("devices", "services", "procedures", "widgets", "views", "plugins"))
            ignored = (workspace / ".gitignore").read_text()
            assert "typings/laborchestra_lab.pyi" in ignored and "widgets/laborchestra-devices.d.ts" in ignored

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
            # Claude Code checks every file it writes: a hook in the file of this computer, next to what the user had there
            local = workspace / ".claude" / "settings.local.json"
            wait_for(lambda: "check --hook" in local.read_text(), 60, "the hook for Claude Code")
            tools = json.loads((workspace / ".laborchestra" / "tools.json").read_text())  # laborchestra check run by hand finds the server's tools
            assert tools["esbuild"] and "--esbuild" in local.read_text()
            hooks = json.loads(local.read_text())
            assert hooks["permissions"] == own["permissions"] and hooks["hooks"]["PostToolUse"][0] == own["hooks"]["PostToolUse"][0]
            ours = hooks["hooks"]["PostToolUse"][1]
            assert ours["matcher"] == "Write|Edit|MultiEdit" and len(hooks["hooks"]["PostToolUse"]) == 2
            (workspace / "devices" / "knob2.py").write_text((workspace / "devices" / "knob2.py").read_text() + "\n\nclass Another(Device):\n    pass\n")
            hook = subprocess.run(ours["hooks"][0]["command"], shell=True, input=json.dumps({"tool_input": {"file_path": str(workspace / "devices" / "knob2.py")}}), capture_output=True, text=True)
            assert hook.returncode == 2 and "2 Device classes" in hook.stderr, hook  # what the assistant is told
            before = launch_json.stat().st_mtime_ns
            lab.knob2.wait_ready(60)
            assert launch_json.stat().st_mtime_ns == before  # nothing changed: the file is not rewritten
    finally:
        print(stop_server(process, log, workspace, url))
