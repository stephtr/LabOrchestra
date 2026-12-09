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


def test_a_text_option_called_port_is_a_serial_port_in_files_written_before_option_choices_existed():
    class Old(Device):  # a user's file from an earlier version: no option_choices, and it is never rewritten
        port: str = "COM3"
        serial_port = ""
        baud = 9600

    options = {o["name"]: o for o in config_options(Old, Device)}
    assert options["port"]["choices"] == "serial_ports"
    assert options["serial_port"]["choices"] == "serial_ports"
    assert "choices" not in options["baud"]


def test_a_number_called_port_is_a_network_port_and_a_device_can_say_that_a_text_port_is_none():
    class Network(Device):
        port: int = 5025

    class Odd(Device):
        port: str = "5025"
        option_choices = {"port": None}

    assert "choices" not in {o["name"]: o for o in config_options(Network, Device)}["port"]
    assert "choices" not in {o["name"]: o for o in config_options(Odd, Device)}["port"]
