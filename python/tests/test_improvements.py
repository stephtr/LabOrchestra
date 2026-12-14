"""Improvements of the lab's device files: what a newer LabOrchestra offers that a file does not use yet, listed in the workspace for a coding
agent (``.laborchestra/improvements.md``), never applied by the server itself."""

import json
import re
from pathlib import Path

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server, wait_for
from test_mcp import call, invoke
from laborchestra import Device, SerialPort
from laborchestra._improvements import CHECKS, find
from laborchestra._load import load_file
from laborchestra._schema import config_options

NOTES = Path(__file__).resolve().parents[2] / "docs" / "ai" / "improvements"

OLD_GAUGE = '''from laborchestra import Device, SerialPort


class OldGauge(Device):
    """A gauge written before option_choices existed."""

    port: str = ""
    baudrate: int = 9600
    state = {"pressure": 1.0}
'''


def _found(cls):
    return [i["id"] for i in find(cls, config_options(cls, Device))[0]]


def test_a_port_typed_by_hand_is_found_and_a_port_list_or_another_name_is_not():
    class Old(Device):
        port: str = ""

    class New(Device):
        port: SerialPort = ""

    class Table(Device):  # the older form: the list is offered, but it could be said on the option
        port: str = ""
        option_choices = {"port": "serial_ports"}

    class Network(Device):
        host: str = "192.168.0.10"

    class Bridge(Device):
        port: str = "192.168.1.20:4001"  # the address of a TCP-to-serial bridge, not a serial port

    assert _found(Old) == ["serial-port-choices"]
    assert _found(New) == []
    assert _found(Table) == ["choices-on-the-option"]
    assert _found(Network) == []
    assert _found(Bridge) == []


def test_a_file_can_keep_itself_as_it_is(tmp_path):
    path = tmp_path / "gauge.py"
    path.write_text(OLD_GAUGE.replace("    port: str", "    # laborchestra: skip serial-port-choices because the port is a TCP bridge\n    port: str"))
    module = load_file(path, "skipping_gauge")
    assert find(module.OldGauge, config_options(module.OldGauge, Device)) == ([], ["serial-port-choices"])  # kept on purpose, and said so
    path.write_text(OLD_GAUGE)  # without the comment it is found again
    assert _found(load_file(path, "plain_gauge").OldGauge) == ["serial-port-choices"]


def test_every_check_has_a_note_and_every_note_a_check():
    notes = {p.stem: p.read_text() for p in NOTES.glob("*.md")}
    assert set(notes) == set(CHECKS)
    for id_, text in notes.items():
        front = re.match(r"\A---\n(.*?)\n---\n", text, re.S)
        assert front, f"{id_}.md has no front matter"
        fields = dict(line.split(":", 1) for line in front.group(1).splitlines())
        assert fields.get("title", "").strip() and re.fullmatch(r"\s*\d+\.\d+\.\d+", fields.get("since", "")), f"{id_}.md needs a title and since: x.y.z"


def test_the_server_lists_what_a_running_device_file_could_use_and_forgets_it_when_the_file_is_done(tmp_path):
    build_server()
    workspace, data = tmp_path / "ws", tmp_path / "data"
    (workspace / "devices").mkdir(parents=True)
    gauge = workspace / "devices" / "old_gauge.py"
    gauge.write_text(OLD_GAUGE)
    (workspace / "devices" / "new_gauge.py").write_text(OLD_GAUGE.replace('port: str', 'port: SerialPort'))
    (workspace / "devices.json").write_text(json.dumps({"devices": {
        "gauge": {"file": "devices/old_gauge.py"}, "gauge2": {"file": "devices/old_gauge.py"}, "fine": {"file": "devices/new_gauge.py"},
    }}))
    listed = workspace / ".laborchestra" / "improvements.md"
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url, env={"LABORCHESTRA_WORKSPACE_FILES": "true"})
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            for device in ("gauge", "gauge2", "fine"):
                getattr(lab, device).wait_ready(60)
            wait_for(lambda: listed.exists() and "devices/old_gauge.py" in listed.read_text(), 60, "the list of improvements")
            text = listed.read_text()
            assert "Used by: `gauge`, `gauge2`" in text  # one file, two devices: listed once
            assert "`serial-port-choices`" in text and "the option `port` is typed by hand" in text
            assert "# What each item means" in text and 'port: SerialPort = ""' in text  # the note is in the list itself
            assert "new_gauge.py" not in text
            assert (workspace / ".laborchestra" / ".gitignore").read_text().strip().endswith("*")

            # an AI client sees it too, as information that is not a problem
            invoke(lab, "set_mcp_mode", "read_only")
            token = invoke(lab, "create_mcp_token", "improver", "read_only")["token"]
            problems = json.loads(call(url, token, "get_problems")[1])
            assert problems["ok"] is True
            assert problems["improvements"] == [{"file": "devices/old_gauge.py", "devices": ["gauge", "gauge2"],
                                                 "items": [{"id": "serial-port-choices", "title": "Offer the serial ports in a list", "reason": problems["improvements"][0]["items"][0]["reason"]}], "kept": []}]

            # the change is made (here: by hand), the devices start again: the list says that nothing is left
            gauge.write_text(OLD_GAUGE.replace('port: str', 'port: SerialPort'))
            lab.restart_device("gauge")
            lab.restart_device("gauge2")
            wait_for(lambda: "Nothing to do" in listed.read_text(), 90, "the list after the change")
            assert "Kept as they are" not in listed.read_text()

            # a file that keeps itself as it is: listed as kept, so a reviewer sees it
            gauge.write_text(OLD_GAUGE.replace("    port: str", "    # laborchestra: skip serial-port-choices (a TCP bridge)\n    port: str"))
            lab.restart_device("gauge")
            wait_for(lambda: "## Kept as they are" in listed.read_text(), 90, "the kept file in the list")
            assert "- devices/old_gauge.py: `serial-port-choices`" in listed.read_text()
    finally:
        print(stop_server(process, log, workspace, url))
