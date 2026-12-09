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
