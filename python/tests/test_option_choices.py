import pytest

from laborchestra import Device
from laborchestra._schema import SchemaError, config_options


def test_an_option_can_be_picked_from_a_list_the_server_makes():
    class Stage(Device):
        port: str = ""
        speed = 3
        option_choices = {"port": "serial_ports"}

    options = {o["name"]: o for o in config_options(Stage, Device)}
    assert options["port"]["choices"] == "serial_ports"
    assert "choices" not in options["speed"] and "option_choices" not in options  # the table itself is not an option


def test_a_list_that_does_not_exist_is_an_error_that_names_the_ones_that_do():
    class Stage(Device):
        port: str = ""
        option_choices = {"port": "usb_ports"}

    with pytest.raises(SchemaError, match="serial_ports"):
        config_options(Stage, Device)


def test_a_driver_can_find_its_own_choices_with_a_static_method():
    from laborchestra._schema import list_choices

    class Stage(Device):
        serial: str = ""
        option_choices = {"serial": "find_units"}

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


def test_a_lookup_that_is_not_a_static_method_is_an_error_that_says_so():
    class Stage(Device):
        serial: str = ""
        option_choices = {"serial": "find_units"}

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
        "from laborchestra import Device\n"
        "class Stage(Device):\n"
        "    serial: str = ''\n"
        "    option_choices = {'serial': 'find_units'}\n"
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
        "from laborchestra import Device\n"
        "class Stage(Device):\n"
        "    serial: str = ''\n"
        "    option_choices = {'serial': 'find_units'}\n"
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
            assert call("list_python_choices", "devices/stage.py", None, None, None, "serial") == [{"value": "83812345", "label": "KDC101 · 83812345"}]
            with pytest.raises(Exception, match="no list of its own"):
                call("list_python_choices", "devices/stage.py", None, None, None, "nothing")
    finally:
        stop_server(process, log, workspace, url)
