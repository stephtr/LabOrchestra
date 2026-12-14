"""Profiles: the common shape of devices of a kind, checked against what the drivers do."""

import importlib.util
import inspect
from typing import Annotated, Literal

import pytest

from helpers import DEVICES, ROOT
from laborchestra import Device, SchemaError, action
from laborchestra.profiles import (
    STANDARD, FrequencyGenerator, Polarimeter, Positioner, PressureSensor, Profile, Unit,
    check_actions, check_driver, check_state, describe, optional, units,
)
from laborchestra.worker import build_schema
from laborchestra._schema import action_methods


def drivers():
    """Every Device class in drivers/ and in the test devices that names profiles."""
    found = []
    for path in sorted((ROOT / "drivers").glob("*.py")) + sorted(DEVICES.glob("*.py")) + [ROOT / "templates" / "demo" / "devices" / "demo_pressure.py"]:
        spec = importlib.util.spec_from_file_location(f"driver_{path.stem}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        found += [(path.name, c) for _, c in inspect.getmembers(module, inspect.isclass) if issubclass(c, Device) and c is not Device and c.__module__ == module.__name__ and c.profiles]
    return found


def test_the_standard_profiles_export_json_derived_from_the_code():
    description = describe(PressureSensor)
    assert description["name"] == "pressure_sensor" and description["version"] == 1
    channel = description["state"]["channels"]["items"]["fields"]
    assert channel["pressure"] == {"type": "float", "nullable": True, "unit": "mbar", "required": True}  # None, never 0, when the status is not ok
    assert description["units"] == {"channels.*.pressure": "mbar"}
    positioner = describe(Positioner)
    assert [(a["name"], a["optional"]) for a in positioner["actions"]] == [
        ("home", True), ("jog", True), ("move_by", True), ("set_mode", True), ("set_position", False), ("set_velocity", True), ("stop", True)]  # sorted by name
    assert positioner["actions"][4]["params"] == [{"name": "channel", "type": "int", "required": True}, {"name": "position", "type": "float", "required": True}]
    assert describe(FrequencyGenerator)["units"] == {"channels.*.frequency": "Hz", "channels.*.power": "dBm", "channels.*.frequency_min": "Hz",
                                                     "channels.*.frequency_max": "Hz", "channels.*.power_min": "dBm", "channels.*.power_max": "dBm"}
    assert units(Polarimeter) == {"theta": "rad", "eta": "rad", "dop": "1", "power": "W", "wavelength": "nm"}
    assert {p.name for p in STANDARD} == {"pressure_sensor", "polarimeter", "positioner", "frequency_generator", "function_generator", "power_supply", "laser", "analog_input", "analog_output", "oscilloscope", "turbo_pump", "camera"}


def test_state_is_checked_against_a_profile_and_the_problems_are_named():
    good = {"channels": [{"name": "A", "label": "A", "pressure": 1e-3, "status": "ok"}, {"name": "B", "label": "B", "pressure": None, "status": "error"}], "extra": 1}  # None for an invalid reading; more fields are fine
    assert check_state(PressureSensor, good) == []
    bad = {"channels": [{"name": "a", "label": "A", "pressure": "high"}, {"name": "b", "label": "B", "status": 3, "pressure": 0.0}]}
    assert check_state(PressureSensor, bad) == ["channels[0].status is missing", "channels[0].pressure must be float, got str", "channels[1].status must be str, got int"]
    assert check_state(PressureSensor, {}) == ["channels is missing"]
    unit_wrong = {"channels": [{"name": "X", "label": "X", "type": "linear", "unit": "deg", "target_position": 1.0, "actual_position": None, "status": "ok"}]}
    assert "its unit must be one of" in check_state(Positioner, unit_wrong)[0]  # a rule that a type cannot say
    assert check_state(Positioner, {"channels": [{**unit_wrong["channels"][0], "unit": "um"}]}) == []


def test_a_driver_that_does_not_fit_its_profile_is_refused_with_what_is_wrong():
    class NoAction(Device):
        profiles = [FrequencyGenerator]

        @action
        def set_frequency(self, channel: int, frequency: float): ...

    class WrongNames(Device):
        profiles = [FrequencyGenerator]

        @action
        def set_frequency(self, chan: int, frequency: float): ...

        @action
        def set_power(self, channel: int, power: float, extra: float): ...

        @action
        def set_on(self, channel: int, is_on: bool): ...

    assert check_actions(FrequencyGenerator, NoAction) == ["the action set_power is missing", "the action set_on is missing"]
    problems = check_driver(FrequencyGenerator, WrongNames)
    assert problems == ["set_frequency: parameter 1 must be called 'channel'", "set_power: the extra parameter 'extra' needs a default"]
    with pytest.raises(SchemaError, match="says it is a frequency_generator .* the action set_power is missing"):
        build_schema("gen", NoAction, action_methods(NoAction))


def test_a_driver_may_add_actions_and_leave_out_a_capability():
    class Mine(Device):
        profiles = [Positioner]
        units = {"channels.*.temperature": "K"}

        @action
        def set_position(self, channel: int, position: float, wait: bool = True): ...

        @action
        def calibrate(self): ...

    assert check_driver(Positioner, Mine) == []  # no stop: it is optional; an extra parameter with a default is fine
    schema = build_schema("stage", Mine, action_methods(Mine))
    assert schema["profiles"] == [{"name": "positioner", "version": 1}] and schema["units"] == {"channels.*.temperature": "K"}

    class BadStop(Device):
        profiles = [Positioner]

        @action
        def set_position(self, channel: int, position: float): ...

        @action
        def stop(self, which: int | None = None): ...

    assert check_driver(Positioner, BadStop) == ["stop: parameter 1 must be called 'channel'"]  # a capability that is there must fit


def test_optional_state_fields_are_a_capability_that_may_be_left_out_but_must_fit_when_there():
    from laborchestra.profiles import Camera, Oscilloscope

    base = {"channels": [{"name": "Channel 0", "label": "Channel 0", "is_active": True, "range": 1000, "coupling": "AC"}], "is_running": False, "is_recording": False, "sample_rate": 1e6, "fft_length": 8192}
    assert check_state(Oscilloscope, base) == []  # record_data is a capability
    assert check_state(Oscilloscope, {**base, "record_data": True}) == []
    assert check_state(Oscilloscope, {**base, "record_data": "yes"}) == ["record_data must be bool, got str"]
    assert check_state(Oscilloscope, {k: v for k, v in base.items() if k != "sample_rate"}) == ["sample_rate is missing"]  # a required one is not
    assert describe(Camera)["state"]["can_run_free"]["optional"] is True and "optional" not in describe(Camera)["state"]["is_running"]
    # a stage that knows whether it is under way says so per channel; the others leave it out
    stage = {"channels": [{"name": "A", "label": "A", "type": "linear", "unit": "um", "target_position": 1.0, "actual_position": 1.0, "status": "ok"}]}
    assert check_state(Positioner, stage) == []
    stage["channels"][0]["is_moving"] = 1
    assert check_state(Positioner, stage) == ["channels[0].is_moving must be bool, got int"]
    # fixed positions (a slider, a turret): the unit is a slot, a whole number
    turret = {"channels": [{"name": "Objectives", "label": "Objectives", "type": "discrete", "unit": "slot", "target_position": 2.0, "actual_position": 2, "status": "ok"}]}
    assert check_state(Positioner, turret) == []
    turret["channels"][0]["target_position"] = 2.5
    assert check_state(Positioner, turret) == ["channels[0].target_position is a slot, so a whole number, not 2.5"]
    # a stage with modes: the unit follows the mode
    stage["channels"][0].update(is_moving=False, mode="voltage", modes=["closed_loop", "voltage"], unit="V")
    assert check_state(Positioner, stage) == []
    stage["channels"][0]["unit"] = "um"
    assert check_state(Positioner, stage) == ["channels[0] is in voltage mode, so its unit must be one of ['V', 'percent'], not um"]
    stage["channels"][0].update(mode="step", unit="steps")
    assert check_state(Positioner, stage) == ["channels[0] is in step mode, which is not one of its modes ['closed_loop', 'voltage']"]
    with pytest.raises(SchemaError, match="no such state field"):
        class Bad(Profile):
            name = "bad"
            optional_fields = ("nothing",)
            value: int


def test_new_profiles_are_plain_classes_with_checked_names():
    class Thermometer(Profile):
        """Temperature."""

        name = "thermometer"
        version = 1
        temperature: Annotated[float | None, Unit("K")]
        mode: Literal["fast", "slow"]

        @optional
        def set_mode(self, mode: str): ...

    assert describe(Thermometer)["state"]["mode"] == {"type": "enum", "values": ["fast", "slow"]}
    assert check_state(Thermometer, {"temperature": 4.2, "mode": "medium"}) == ["mode is 'medium', expected one of ['fast', 'slow']"]
    with pytest.raises(SchemaError, match="snake_case"):
        class Bad(Profile):
            name = "Bad Name"
    with pytest.raises(SchemaError, match="snake_case"):
        class AlsoBad(Profile):
            name = "also_bad"
            camelCase: int


@pytest.mark.parametrize("filename, driver", drivers(), ids=lambda v: v if isinstance(v, str) else v.__name__)
def test_every_driver_that_names_a_profile_fits_it(filename, driver):
    for profile in driver.profiles:
        assert check_driver(profile, driver) == [], f"{filename}: {driver.__name__} does not fit {profile.name}"
    build_schema("x", driver, action_methods(driver))  # also what the worker does at start
    assert len(drivers()) >= 6  # Elliptec, Smaract, Pfeiffer, polarimeter, SMA100B, the demo gauge and the physics test device


def test_a_profile_can_be_mounted_under_a_key_so_that_two_profiles_with_the_same_field_names_fit_one_device():
    generator = FrequencyGenerator.at("generator")
    assert generator.name == "frequency_generator" and generator.mount == "generator" and FrequencyGenerator.mount is None
    assert units(generator) == {"generator.channels.*.frequency": "Hz", "generator.channels.*.power": "dBm", **{f"generator.channels.*.{k}": u for k, u in (("frequency_min", "Hz"), ("frequency_max", "Hz"), ("power_min", "dBm"), ("power_max", "dBm"))}}
    assert describe(generator)["at"] == "generator" and "at" not in describe(FrequencyGenerator)
    assert {a["name"] for a in describe(generator)["actions"]} == {"set_frequency", "set_power", "set_on"}  # the actions are inherited
    good = {"generator": {"channels": [{"name": "RF", "label": "RF", "frequency": 1e5, "power": 0.0, "is_on": True}]}, "channels": [{"is_active": True}]}
    assert check_state(generator, good) == []
    assert check_state(generator, {"channels": []}) == ["generator is missing"]
    bad = {"generator": {"channels": [{"name": "RF", "label": "RF", "frequency": "fast", "power": 0.0, "is_on": True}]}}
    assert check_state(generator, bad) == ["generator.channels[0].frequency must be float, got str"]
    with pytest.raises(SchemaError):
        FrequencyGenerator.at("Not Snake")


def test_a_state_that_does_not_fit_the_profile_is_logged_as_an_error_once(caplog):
    """An error, not a warning: get_problems of MCP lists errors, so an AI that wrote the driver sees what is wrong."""
    import logging
    from types import SimpleNamespace

    from laborchestra.profiles import PressureSensor
    from laborchestra.worker import Worker

    from laborchestra import Device

    class Gauge(Device):
        profiles = [PressureSensor]

    fake = SimpleNamespace(device=Gauge(), _profile_problems=set())
    bad = {"channels": [{"pressure": 1e-7}]}
    with caplog.at_level(logging.WARNING, logger="laborchestra.worker"):
        Worker._check_profiles(fake, bad)
        Worker._check_profiles(fake, bad)  # the same problem is not reported again
    records = [r for r in caplog.records if "does not fit the profile" in r.getMessage()]
    assert records and all(r.levelno == logging.ERROR for r in records)
    assert len({r.getMessage() for r in records}) == len(records)
    with caplog.at_level(logging.INFO, logger="laborchestra.worker"):
        Worker._check_profiles(fake, {"channels": [{"pressure": 1e-7, "status": "ok", "name": "x", "label": "x"}]})  # fixed: the errors above end
    assert any(r.getMessage() == "The state fits the profile again" for r in caplog.records)


def test_an_optional_part_of_a_laser_is_complete_or_absent():
    from laborchestra.profiles import Laser

    line = {"name": "pump", "label": "pump", "is_on": False, "target_power": 0.5, "power_unit": "W", "status": "ok"}
    assert check_state(Laser, {"channels": [line]}) == []  # a CW laser: no pulses, no tuning
    pulsed = {**line, "pulses": {"repetition_rate": 1e5, "mode": "burst", "modes": ["continuous", "burst"], "burst": {"size": 1}}}
    assert check_state(Laser, {"channels": [pulsed]}) == []  # a burst of one is a single pulse
    broken = {**line, "pulses": {"repetition_rate": 1e5}}
    assert check_state(Laser, {"channels": [broken]}) == ["channels[0].pulses.mode is missing", "channels[0].pulses.modes is missing"]
