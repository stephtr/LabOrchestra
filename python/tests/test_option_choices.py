from typing import Annotated

import pytest

from laborchestra import Choices, Device, DeviceRef, SerialPort
from laborchestra._schema import SchemaError, config_options
from laborchestra.profiles import Camera


def test_an_option_says_which_list_it_is_picked_from():
    class Tracker(Device):
        port: SerialPort = ""
        camera: DeviceRef[Camera]
        other: DeviceRef | None = None
        speed = 3

    options = {o["name"]: o for o in config_options(Tracker, Device)}
    assert options["port"]["choices"] == "serial_ports" and options["port"]["type"] == "str"
    assert options["camera"]["choices"] == "devices:camera" and options["camera"]["type"] == "str" and options["camera"]["required"]
    assert options["other"]["choices"] == "devices" and options["other"]["type"] == "str" and options["other"]["nullable"]
    assert "choices" not in options["speed"]
    with pytest.raises(TypeError, match="profile class"):
        DeviceRef[int]


def test_the_older_table_is_still_read_and_may_not_contradict_the_option():
    class Stage(Device):
        port: str = ""
        option_choices = {"port": "serial_ports"}

    options = {o["name"]: o for o in config_options(Stage, Device)}
    assert options["port"]["choices"] == "serial_ports" and "option_choices" not in options  # the table itself is not an option

    class Both(Device):
        port: SerialPort = ""
        option_choices = {"port": "devices"}

    with pytest.raises(SchemaError, match="twice"):
        config_options(Both, Device)


def test_a_list_that_does_not_exist_is_an_error_that_names_the_ones_that_do():
    class Stage(Device):
        port: Annotated[str, Choices("usb_ports")] = ""

    with pytest.raises(SchemaError, match="serial_ports"):
        config_options(Stage, Device)


def test_a_driver_can_find_its_own_choices_with_a_static_method():
    from laborchestra._schema import list_choices

    class Stage(Device):
        serial: Annotated[str, Choices("find_units")] = ""

        @staticmethod
        def find_units():
            return [("83812345", "KDC101 · 83812345"), "83800001", {"value": "x", "label": "Unit X"}]

    options = {o["name"]: o for o in config_options(Stage, Device)}
    assert options["serial"]["choices"] == "lookup"
    assert list_choices(Stage, "serial") == [
        {"value": "83812345", "label": "KDC101 · 83812345"},
        {"value": "83800001", "label": "83800001"},
        {"value": "x", "label": "Unit X"},
    ]


def test_a_fixed_list_is_offered_with_its_labels_and_nothing_else_is_taken():
    from laborchestra.worker import coerce_config

    FAMILIES = {"rigol_dp800": None, "aim_tti": None}  # a driver's table: the list is not written twice

    class Supply(Device):
        family: Annotated[str, Choices([("auto", "From *IDN?"), *FAMILIES])] = "auto"

    option = {o["name"]: o for o in config_options(Supply, Device)}["family"]
    assert option["values"] == ["auto", "rigol_dp800", "aim_tti"] and option["labels"] == ["From *IDN?", "rigol_dp800", "aim_tti"]
    assert option["type"] == "str" and not option.get("choices")  # nothing of the driver runs for it
    assert coerce_config(Supply, {"family": "aim_tti"})["family"] == "aim_tti"
    with pytest.raises(ValueError, match="one of"):
        coerce_config(Supply, {"family": "keithley"})


def test_a_lookup_that_is_not_a_static_method_is_an_error_that_says_so():
    class Stage(Device):
        serial: Annotated[str, Choices("find_units")] = ""

        def find_units(self):  # needs an instance: the device does not exist yet when the list is asked for
            return []

    with pytest.raises(SchemaError, match="staticmethod"):
        config_options(Stage, Device)


def test_the_worker_asks_a_device_file_for_its_choices(tmp_path):
    import json
    import subprocess
    import sys

    device = tmp_path / "stage.py"
    device.write_text(
        "from __future__ import annotations\n"  # the annotation is text, read in the file's module
        "from typing import Annotated\n"
        "from laborchestra import Choices, Device\n"
        "class Stage(Device):\n"
        "    serial: Annotated[str, Choices('find_units')] = ''\n"
        "    @classmethod\n"
        "    def find_units(cls):\n"
        "        return [('1', 'Unit one')]\n"
        "    @classmethod\n"
        "    def broken(cls):\n"
        "        raise RuntimeError('no library')\n"
    )

    def ask(option: str) -> dict:
        out = subprocess.run([sys.executable, "-m", "laborchestra.worker", str(device), "--list-choices", option], capture_output=True, text=True, timeout=60).stdout
        return json.loads(next(line for line in out.splitlines() if line.startswith("LABORCHESTRA-CHOICES "))[len("LABORCHESTRA-CHOICES "):])

    assert ask("serial") == {"choices": [{"value": "1", "label": "Unit one"}]}
    assert "no list of its own" in ask("nothing")["error"]


def test_the_server_asks_a_python_device_for_its_choices_in_its_own_environment(tmp_path):
    import laborchestra
    from helpers import PASSPHRASE, build_server, free_port, launch, stop_server

    build_server()
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    (workspace / "devices").mkdir(parents=True)
    (workspace / "devices" / "stage.py").write_text(
        "from typing import Annotated\n"
        "from laborchestra import Choices, Device\n"
        "class Stage(Device):\n"
        "    serial: Annotated[str, Choices('find_units')] = ''\n"
        "    @staticmethod\n"
        "    def find_units():\n"
        "        return [('83812345', 'KDC101 · 83812345')]\n",
        encoding="utf-8",  # (Windows would write its own codepage, and Python reads source as UTF-8)
    )
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            call = lambda method, *args: lab._run(lab._async._hub.invoke(method, *args))
            schema = call("describe_device_file", "devices/stage.py")
            assert {o["name"]: o for o in schema["config"]}["serial"]["choices"] == "lookup"
            assert call("list_choices", {"file": "devices/stage.py", "option": "serial"}) == [{"value": "83812345", "label": "KDC101 · 83812345"}]
            with pytest.raises(Exception, match="no list of its own"):
                call("list_choices", {"file": "devices/stage.py", "option": "nothing"})
    finally:
        stop_server(process, log, workspace, url)
