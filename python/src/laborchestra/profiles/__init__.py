"""Profiles: the common shape of devices of a kind. See ``laborchestra.profiles.standard`` for the ones that ship."""

from ._machinery import Profile, Stream, Unit, check_actions, check_driver, check_schema, check_state, check_value, describe, device_profiles, optional, state_fields, units
from .standard import AnalogInput, AnalogOutput, Camera, FrequencyGenerator, FunctionGenerator, Oscilloscope, Polarimeter, Positioner, PowerSupply, PressureSensor, TurboPump, Laser

STANDARD = [PressureSensor, Polarimeter, Positioner, FrequencyGenerator, FunctionGenerator, PowerSupply, Laser, AnalogInput, AnalogOutput, Oscilloscope, TurboPump, Camera]

__all__ = [
    "Profile", "Stream", "Unit", "optional", "describe", "units", "state_fields", "check_state", "check_actions", "check_driver", "check_schema", "check_value", "device_profiles",
    "PressureSensor", "Polarimeter", "Positioner", "FrequencyGenerator", "FunctionGenerator", "PowerSupply", "Oscilloscope", "TurboPump", "Camera", "Laser", "AnalogInput", "AnalogOutput", "STANDARD",
]
