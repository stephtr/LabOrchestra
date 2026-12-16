---
description: "The shape of the state and the actions of each standard profile (pressure sensor, stage, generator, polarimeter, pump, oscilloscope)."
---
# Profiles

Rules for every profile: **Do not put `name` or `label` into your channel dicts**: the server adds the channel's `label` (from `channel_names` in `devices.json`, else "Channel <index>") and `name` (made from the label: `chamber`, else `channel_<index>`). A value with no valid reading is `None` and the channel's `status` says why (`"ok"` otherwise): never `0`. An action marked *(optional)* may be left out; one that is there must have these parameter names. A state that does not fit is logged as an error (`get_problems` shows it) and the device keeps running; extra fields and actions are fine. A stop pattern for stages: keep one `threading.Event` per channel (your own name, not `_stop`), move in small steps and check it between them, and raise `InterruptedError("move stopped")` in the interrupted `set_position`; set the channel's target to where it stopped.

A profile is the common shape of devices of one kind: the state fields, their units, and the actions. A driver says which profiles it follows (`profiles = [PressureSensor]`); the dashboard and scripts then know how to show and use it, whoever wrote the driver. Units are fixed per field: drivers convert to them. Channels are counted from 0. A device may follow several profiles (`profiles = [A, B]`) when their channels, if they have any, are the same channels: each channel fits both. A profile of other channels is a part of the device, under the part's name: an oscilloscope with a signal generator is an `Oscilloscope` with the part `generator`, a `FrequencyGenerator`, so the generator's state is `generator` in the device's state (`generator.channels`), its actions are `generator.set_frequency` and so on, and a script calls `lab.osc.generator.set_frequency(1e6)` (Python: `class Generator(Part)`, `generator = Generator()`; C#: a property of a `Part<TDevice, TState>` type).

```python
from laborchestra.profiles import PressureSensor
```

## PressureSensor

`pressure_sensor`, version 1. A vacuum gauge controller with one or more gauges.

**State**

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `channels` | list of `PressureChannel` | | one entry per channel |

Each entry of `channels` (`PressureChannel`):

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `name` | `str` |  | the channel in scripts (lab.<device>.chamber): made from the label by the host, never set by a driver |
| `label` | `str` |  | what the lab calls it ("Chamber"): the option channel_names, else "Channel <index>"; put there by the host |
| `pressure` | `float \| None` | mbar | None unless the status is ok, never 0 |
| `status` | `str` |  | "ok", "underrange", "overrange", "error", ... |

## Polarimeter

`polarimeter`, version 1. Polarization of a light beam: the ellipse (theta, eta), the degree of polarization and the power.

**State**

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `status` | `str` |  | "ok", or why the values are not valid (power too low, ...) |
| `theta` | `float \| None` | rad | azimuth of the ellipse |
| `eta` | `float \| None` | rad | ellipticity angle |
| `dop` | `float \| None` | 1 | degree of polarization, 0 to 1 |
| `power` | `float \| None` | W |  |
| `wavelength` | `float` | nm | what the polarimeter is calibrated for; set_wavelength |

**Actions**

- `set_wavelength(wavelength: float)` *(optional)*: The wavelength of the light in nanometres (the polarimeter's calibration depends on it).

## Positioner

`positioner`, version 1. Motorized stages, one channel each: rotation (degrees), linear (micrometers), or discrete positions such as a slider, an objective turret
or a filter wheel (the slot number, a whole number). The unit of a channel is in its
`unit` field and follows its type; the driver converts.

A stage that can be driven in more than one way says so per channel in `modes` and `mode`, and the unit follows the mode:
`closed_loop` (the stage's sensor: degrees or micrometers), `voltage` (the piezo's voltage: "V", or "percent" of the range where
the driver does not know the voltage), `step` (single steps, no sensor: "steps", counted from where the mode was set, so a position
in steps is relative to that). `set_position` and `move_by` work in every mode, in its unit.

**State**

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `channels` | list of `PositionerChannel` | | one entry per channel |

Each entry of `channels` (`PositionerChannel`):

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `name` | `str` |  | the channel in scripts (lab.<device>.qwp): made from the label by the host, never set by a driver |
| `label` | `str` |  | what the lab calls it ("QWP"): the option channel_names, else "Channel <index>"; put there by the host |
| `type` | `Literal['rotation', 'linear', 'discrete', 'unknown']` |  | discrete: fixed positions (slider, turret, filter wheel); unknown: a channel this driver cannot move |
| `unit` | `Literal['deg', 'um', 'slot', 'V', 'percent', 'steps', 'none']` |  | follows the type, and the mode of a stage that has modes |
| `target_position` | `float \| None` |  |  |
| `actual_position` | `float \| None` |  |  |
| `status` | `str` |  | "ok", or why the position is not known |
| `is_moving` | `NotRequired[bool]` |  | a stage that knows whether it is under way (the SmarAct does); the others leave it out |
| `mode` | `NotRequired[Literal['closed_loop', 'voltage', 'step']]` |  |  |
| `modes` | `NotRequired[list[Literal['closed_loop', 'voltage', 'step']]]` |  | what this channel can do (another channel of the same controller may differ) |
| `is_referenced` | `NotRequired[bool]` |  | a stage that has to find its reference mark before its positions mean anything (``home``) |
| `velocity` | `NotRequired[float]` |  | in the unit of the positions per second (steps per second in step mode) |

**Actions**

- `set_position(channel: int, position: float)`: Moves a channel to a position (in its unit) and returns when it is there.
- `move_by(channel: int, distance: float)` *(optional)*: Moves a channel by a distance from its target (negative: backwards) and returns when it is there; a stage that moves
only in steps (a Picomotor) has this and no absolute position of its own.
- `stop(channel: int | None = None)` *(optional)*: Stops a move in progress (one channel, or all); the interrupted move fails with InterruptedError.
- `set_mode(channel: int, mode: str)` *(optional)*: One of the channel's `modes`; the unit, target and velocity follow it.
- `home(channel: int)` *(optional)*: Moves to the stage's reference mark and returns when it is there (`is_referenced` is then true).
- `set_velocity(channel: int, velocity: float)` *(optional)*: In the unit of the positions per second (steps per second in step mode).
- `jog(channel: int, speed: float)` *(optional)*: Moves a channel continuously while a button is held: `speed` is -1 to 1, a fraction of its `velocity` (the sign is the
direction), 0 stops. Returns at once. The move lasts only 0.25 s after the call, so a caller that holds a button calls it again
every 0.1 s, and a caller that is gone (a closed page, a lost network) never leaves the stage running; the target is then where
the stage stopped. Drivers use `laborchestra.jog.Jogs`.

## FrequencyGenerator

`frequency_generator`, version 1. An RF signal generator with one or more outputs.

**State**

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `channels` | list of `FrequencyChannel` | | one entry per channel |

Each entry of `channels` (`FrequencyChannel`):

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `name` | `str` |  | the channel in scripts (lab.<device>.cavity_detuning): made from the label by the host, never set by a driver |
| `label` | `str` |  | what the lab calls it ("Cavity detuning"): the option channel_names, else "Channel <index>"; put there by the host |
| `frequency` | `float` | Hz |  |
| `power` | `float` | dBm |  |
| `is_on` | `bool` |  |  |
| `frequency_min` | `NotRequired[float]` | Hz |  |
| `frequency_max` | `NotRequired[float]` | Hz |  |
| `power_min` | `NotRequired[float]` | dBm |  |
| `power_max` | `NotRequired[float]` | dBm |  |

**Actions**

- `set_frequency(channel: int, frequency: float)`: Hz.
- `set_power(channel: int, power: float)`: dBm.
- `set_on(channel: int, is_on: bool)`: Switches the output on or off.

## FunctionGenerator

`function_generator`, version 1. A function generator (an "AWG" in many catalogues): standard waveforms with frequency, amplitude and offset on one or more outputs.
An RF source with a frequency and a power in dBm is a `FrequencyGenerator` instead. No restart switches an output on.

**State**

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `channels` | list of `FunctionChannel` | | one entry per channel |

Each entry of `channels` (`FunctionChannel`):

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `name` | `str` |  | the channel in scripts (lab.<device>.modulation): made from the label by the host, never set by a driver |
| `label` | `str` |  | what the lab calls it ("Modulation"): the option channel_names, else "Channel <index>"; put there by the host |
| `function` | `Literal['sine', 'square', 'ramp', 'pulse', 'noise', 'dc', 'arb']` |  | "arb": the waveform stored in the instrument |
| `frequency` | `float` | Hz |  |
| `amplitude` | `float` | Vpp | peak to peak, into the load the output is set for (``load``) |
| `offset` | `float` | V |  |
| `is_on` | `bool` |  |  |
| `functions` | `NotRequired[list[str]]` |  | the functions this output offers |
| `phase` | `NotRequired[float]` | deg |  |
| `duty_cycle` | `NotRequired[float]` | % | of a square or pulse |
| `load` | `NotRequired[float \| None]` | ohm | what the instrument assumes is connected (50); None: high impedance |
| `frequency_min` | `NotRequired[float]` | Hz |  |
| `frequency_max` | `NotRequired[float]` | Hz |  |
| `amplitude_min` | `NotRequired[float]` | Vpp |  |
| `amplitude_max` | `NotRequired[float]` | Vpp |  |

**Actions**

- `set_function(channel: int, function: str)`: sine, square, ramp, pulse, noise, dc or arb (one of the channel's `functions` where it has them).
- `set_frequency(channel: int, frequency: float)`: Hz.
- `set_amplitude(channel: int, amplitude: float)`: Volts peak to peak, into the load the output is set for.
- `set_offset(channel: int, offset: float)`: Volts.
- `set_on(channel: int, is_on: bool)`: Switches the output on or off.
- `set_phase(channel: int, phase: float)` *(optional)*: Degrees.
- `set_duty_cycle(channel: int, duty_cycle: float)` *(optional)*: Percent, of a square or pulse.
- `set_load(channel: int, load: float | None)` *(optional)*: The load the output is set for, in ohms (50); None: high impedance. The amplitude the instrument puts out follows it.

## PowerSupply

`power_supply`, version 1. A DC power supply with one or more outputs, each with a voltage and a current limit. No restart switches an output on.

**State**

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `channels` | list of `PowerSupplyChannel` | | one entry per channel |

Each entry of `channels` (`PowerSupplyChannel`):

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `name` | `str` |  | the channel in scripts (lab.<device>.heater): made from the label by the host, never set by a driver |
| `label` | `str` |  | what the lab calls it ("Heater"): the option channel_names, else "Channel <index>"; put there by the host |
| `target_voltage` | `float` | V | what the output regulates to while the current stays below the limit |
| `current_limit` | `float` | A | above it the output regulates the current instead |
| `actual_voltage` | `float` | V | measured at the output |
| `actual_current` | `float` | A |  |
| `is_on` | `bool` |  |  |
| `mode` | `NotRequired[Literal['constant_voltage', 'constant_current'] \| None]` |  | what it regulates now; None while the output is off |
| `voltage_max` | `NotRequired[float]` | V | the highest target_voltage it takes |
| `current_max` | `NotRequired[float]` | A |  |
| `over_voltage_limit` | `NotRequired[float \| None]` | V | the protection switches the output off above it; None: off |
| `is_tripped` | `NotRequired[bool]` |  | a protection switched the output off; clear_trip before it can go on again |

**Actions**

- `set_voltage(channel: int, voltage: float)`: The target voltage in volts.
- `set_current_limit(channel: int, current: float)`: The current limit in amperes.
- `set_on(channel: int, is_on: bool)`: Switches the output on or off.
- `set_over_voltage_limit(channel: int, voltage: float | None)` *(optional)*: The over-voltage protection in volts; None switches it off where the instrument allows that.
- `clear_trip(channel: int)` *(optional)*: Clears a protection that switched the output off (the output stays off).

## Laser

`laser`, version 1. A laser with one or more lines (a laser combiner has several, most lasers one). Power, emission on/off, and optional parts: `pulses`
for a pulsed laser (repetition rate, mode, divider, bursts) and `tuning` for a tunable one. A part is there completely or not at all;
each action is optional (a value the laser reports but cannot change has none). No restart switches emission on; an interlock that refuses is a `ValueError` for the caller.

**State**

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `channels` | list of `LaserChannel` | | one entry per channel |

Each entry of `channels` (`LaserChannel`):

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `name` | `str` |  | the channel in scripts (lab.<device>.pump): made from the label by the host, never set by a driver |
| `label` | `str` |  | what the lab calls it ("Pump"): the option channel_names, else "Channel <index>"; put there by the host |
| `is_on` | `bool` |  | emission |
| `target_power` | `float` |  | in power_unit |
| `power_unit` | `Literal['W', '%']` |  | W where the laser regulates its output power; % where it only knows a level (pump current, a filter's amplitude) |
| `status` | `str` |  | "ok", or why the laser does not emit as set (interlock open, warming up, fault ...) |
| `actual_power` | `NotRequired[float \| None]` | W | measured at the output |
| `power_min` | `NotRequired[float]` |  | in power_unit |
| `power_max` | `NotRequired[float]` |  |  |
| `wavelength` | `NotRequired[float]` | nm | of a laser whose wavelength is fixed (a tunable one has ``tuning``) |
| `actual_current` | `NotRequired[float \| None]` | A | diode or pump current |
| `temperature` | `NotRequired[float \| None]` | degC | of the diode or the head |
| `is_interlock_ok` | `NotRequired[bool]` |  | False: the interlock keeps the laser off |
| `is_shutter_open` | `NotRequired[bool]` |  |  |
| `pulses` | `NotRequired[LaserPulses]` |  | a pulsed laser |
| `tuning` | `NotRequired[LaserTuning]` |  | a tunable laser |

**Actions**

- `set_on(channel: int, is_on: bool)`: Switches emission on or off.
- `set_power(channel: int, power: float)`: The output power in the channel's `power_unit` (W or %).
- `set_shutter(channel: int, is_open: bool)` *(optional)*: Opens or closes the shutter.
- `set_pulse_mode(channel: int, mode: str)` *(optional)*: continuous, burst or external (one of the channel's `pulses.modes`).
- `set_divider(channel: int, divider: int)` *(optional)*: The pulse picker passes every n-th pulse.
- `set_burst_size(channel: int, size: int)` *(optional)*: The pulses that one fire_burst releases (1: a single pulse).
- `fire_burst(channel: int)` *(optional)*: Releases `pulses.burst.size` pulses (in burst mode).
- `set_wavelength(channel: int, wavelength: float)` *(optional)*: The wavelength in nanometres; returns once the laser is there (or reports why not).

## AnalogInput

`analog_input`, version 1. Voltage inputs (a DAQ device such as a LabJack): one reading per channel. On a device that also has outputs, both are parts
(`inputs = Inputs()` with `profiles = [AnalogInput]`, see `laborchestra.Part`).

**State**

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `channels` | list of `AnalogInputChannel` | | one entry per channel |

Each entry of `channels` (`AnalogInputChannel`):

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `name` | `str` |  | the channel in scripts (lab.<device>.photodiode): made from the label by the host, never set by a driver |
| `label` | `str` |  | what the lab calls it ("Photodiode"): the option channel_names, else "Channel <index>"; put there by the host |
| `voltage` | `float \| None` | V | None unless the status is ok |
| `status` | `str` |  | "ok", "overrange", or why there is no value |
| `range` | `NotRequired[float]` | V | ±; set_range |
| `ranges` | `NotRequired[list[float]]` |  | the ranges set_range takes |

**Actions**

- `set_range(channel: int, range: float)` *(optional)*: The input range in volts (±; one of the channel's `ranges`).

## AnalogOutput

`analog_output`, version 1. Voltage outputs (a DAQ device such as a LabJack). No restart changes an output: connecting only reads it, where the device can.

**State**

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `channels` | list of `AnalogOutputChannel` | | one entry per channel |

Each entry of `channels` (`AnalogOutputChannel`):

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `name` | `str` |  | the channel in scripts (lab.<device>.piezo): made from the label by the host, never set by a driver |
| `label` | `str` |  | what the lab calls it ("Piezo"): the option channel_names, else "Channel <index>"; put there by the host |
| `target_voltage` | `float` | V |  |
| `voltage_min` | `NotRequired[float]` | V |  |
| `voltage_max` | `NotRequired[float]` | V |  |

**Actions**

- `set_voltage(channel: int, voltage: float)`: Volts.

## Oscilloscope

`oscilloscope`, version 1. An oscilloscope that streams samples to a pipeline on the server (spectrum and trace as the `display` stream, raw channels into
recordings). Its drivers are written in C# (the data rate does not allow a process in between), so the profile is declared there with
`[Profile("oscilloscope", 1)]`; this class is the definition they are checked against.

**State**

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `is_running` | `bool` |  |  |
| `stop_reason` | `str \| None` |  | why the acquisition stopped by itself (its source stopped, too many samples missing); None while running or after a stop by hand |
| `is_recording` | `bool` |  |  |
| `record_data` | `bool` |  | whether a recording takes this device's raw data (false: it is only watched); set_record_data, not while a recording runs |
| `sample_rate` | `float` | Hz | per channel; what the hardware took (set_sample_rate asks); the spectrum goes up to half of it |
| `fft_length` | `int` |  |  |
| `fft_resolution_bandwidth` | `float` | Hz | of one bin of the spectrum (the window's noise bandwidth x sample_rate / fft_length) |
| `channels` | list of `OscilloscopeChannel` | | one entry per channel |
| `ranges` | `list[int]` |  | the ranges set_range takes, smallest first (they depend on the model); empty: the range cannot be chosen (the axes are the driver's), and widgets offer none; set_range is then refused |

Each entry of `channels` (`OscilloscopeChannel`):

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `name` | `str` |  | the channel in scripts (lab.<device>.photodiode): made from the label by the host, never set by a driver |
| `label` | `str` |  | what the lab calls it ("Photodiode"): the option channel_names, else "Channel <index>"; put there by the host |
| `is_active` | `bool` |  |  |
| `range` | `int` | mV | the input takes -range to +range (1000: +-1 V); in thousandths of `unit` for a channel that has one |
| `coupling` | `NotRequired[Literal['AC', 'DC']]` |  | left out: the channel has none (a value measured on a camera's frames), and widgets offer none; set_coupling is then refused |
| `unit` | `NotRequired[str]` |  | a channel whose values are not volts (a position in px measured on a camera's frames); left out: volts |
| `offset` | `NotRequired[float]` |  | the middle of the channel's axis in its unit (the range counts from it); left out: 0 |

**Actions**

- `start()`: Starts the acquisition.
- `stop()`: Stops it.
- `set_range(channel: int, range: int)` *(optional)*: The range of an input in millivolts (it takes -range to +range); one of `ranges`.
- `set_active(channel: int, is_active: bool)`: Switches an input on or off.
- `set_coupling(channel: int, coupling: str)` *(optional)*: AC or DC.
- `set_sample_rate(sample_rate: float)`: Samples per second and channel (the spectrum goes up to half of it); the hardware may take a rate close by, which the state shows.
- `set_fft_length(length: int)`: The number of samples per FFT (a power of two).
- `set_record_data(record: bool)` *(optional)*: Whether recordings take this device's raw data; refused while a recording runs.

**The `display` stream**

The spectrum or the time trace of the inputs that are on, thinned to what a screen shows, for every client in the range it asks for. A widget reads it with `useStream(device, 'display', parameters)` (`data` is a typed array of the frame's `dtype`); scripts take data from the device's actions instead. Parameters a client may give (all optional):

| Parameter | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `mode` | `str` |  | "fft" (the spectrum) or "time" (the time trace); default: the state's `display_mode` |
| `x_min` | `float` | Hz or s | the start of the part of the axis to send; default: the start of the axis |
| `x_max` | `float` | Hz or s | its end; default: the end of the axis |
| `max_points` | `int` |  | about how many points per input (default 2000); more are reduced to a (min, max) pair per bucket, so no peak is lost |

What every frame's `meta` says:

| Meta | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `dtype` | `str` |  | `"<f4"`: float32 |
| `shape` | `list[int]` |  | `[len(channels), length]`: a row per input |
| `mode` | `str` |  | "fft" or "time" |
| `channels` | `list[int]` |  | the inputs in the rows (those that are on and have data) |
| `length` | `int` |  | points per row |
| `x_min` | `float` | Hz or s | where the data begins: point i is at x_min + i (x_max - x_min) / (length - 1) |
| `x_max` | `float` | Hz or s | where it ends |
| `x_extent` | `list[float]` | Hz or s | the whole axis, [min, max] (a spectrum 0 to sample_rate / 2, a trace 0 to (fft_length - 1) / sample_rate): how far a zoom can go out |
| `x_unit` | `str` |  | "Hz" or "s" |
| `unit` | `str` |  | "dBV" (spectrum) or "V" (time trace). A spectrum is in dBV rms, as on an oscilloscope: a sine of 1 V rms reads 0 dBV (0 dBm into 50 ohm is -13 dBV) whatever fft_length, sample_rate and the window are; noise reads its power in `resolution_bandwidth`, so its level moves with them. `get_fft` returns the same |
| `envelope` | `bool` |  | the points are (min, max) pairs of buckets |
| `sample_rate` | `float` | Hz | per input |
| `fft_length` | `int` |  | samples per FFT |
| `resolution_bandwidth` | `float` | Hz | the equivalent noise bandwidth of one bin of the spectrum (window x sample_rate / fft_length) |
| `peaks` | `list[float]` | mV | per row, the largest \|sample\| of the last 0.1 to 0.2 s (as the input's `range`: the level meter) |
| `clipped_ago` | `list[float \| None]` | s | per row, since the signal last reached the range (None: not since the start or the last change of the range) |

## TurboPump

`turbo_pump`, version 1. Turbo molecular pumps, one channel each (a controller per pump or several in one box).

**State**

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `channels` | list of `TurboPumpChannel` | | one entry per channel |

Each entry of `channels` (`TurboPumpChannel`):

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `name` | `str` |  | the channel in scripts (lab.<device>.turbo_1): made from the label by the host, never set by a driver |
| `label` | `str` |  | what the lab calls it ("Turbo 1"): the option channel_names, else "Channel <index>"; put there by the host |
| `status` | `str` |  | "ok", or why the values are not valid (not connected, no answer, ...) |
| `is_running` | `bool \| None` |  | None unless the status is ok |
| `is_standby` | `bool \| None` |  | the reduced speed some controllers offer |
| `actual_speed` | `float \| None` | Hz |  |
| `target_speed` | `float \| None` | Hz |  |
| `current` | `float \| None` | A |  |
| `power` | `float \| None` | W |  |
| `voltage` | `float \| None` | V |  |
| `operating_hours` | `int \| None` | h |  |
| `error_code` | `str \| None` |  | the controller's own error, None when it reports none |

**Actions**

- `start(channel: int)`: Switches the pump on; the speed follows.
- `stop(channel: int)`: Switches the pump off; it runs down.
- `set_speed(channel: int, speed: float)`: The speed the pump runs at, in Hz.
- `set_standby(channel: int, is_standby: bool)` *(optional)*: Switches the reduced-speed mode on or off.

## Camera

`camera`, version 1. A monochrome camera (8 to 16 bits) that streams frames to a pipeline on the server: the `image` stream for displays, recordings of every
frame as `<device>.npy` of shape (frames, height, width) (with `<device>_t.npy`, seconds from the start of the recording, only when
the camera has a clock of its own: else frame n is at n / frame rate, `Recording.frame_times`), and a processing stage (average, differential, referenced). Drivers are written in C# (the data
rate does not allow a process in between), so the profile is declared there with `[Profile("camera", 1)]`; this class is the definition they
are checked against. Every setting of the camera beyond these is reachable generically with `list_features`, `get_feature` and
`set_feature` (named like GenICam's standard features, `ExposureTime`, `Gain`, ...).

**State**

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `is_running` | `bool` |  |  |
| `is_recording` | `bool` |  |  |
| `record_data` | `bool` |  | whether a recording takes this device's frames (false: it is only watched); set_record_data, not while a recording runs |
| `sensor_width` | `int` |  |  |
| `sensor_height` | `int` |  |  |
| `bit_depth` | `int` |  | the significant bits of a pixel value; frames are 16 bit containers |
| `roi` | `CameraRoi` |  |  |
| `roi_limits` | `CameraRoiLimits` |  |  |
| `exposure` | `float` | ms |  |
| `exposure_min` | `float` | ms |  |
| `exposure_max` | `float` | ms |  |
| `frame_rate` | `float` | Hz | measured; 0 while not acquiring |
| `frame_rate_target` | `float` | Hz | what set_frame_rate set; 0: free running (as fast as the exposure allows) |
| `can_set_frame_rate` | `bool` |  |  |
| `can_run_free` | `bool` |  | whether set_frame_rate(0) lets the camera run freely |
| `frames_acquired` | `int` |  |  |
| `frames_dropped` | `int` |  | lost because the buffer was full, or reported lost by the camera |
| `frames_lost_by_camera` | `int` |  | the part of frames_dropped the camera lost before the pipeline (its frame counter jumped) |
| `buffer_usage` | `float` | 1 | 0 to 1 |
| `buffer_peak` | `float` | 1 | the fullest the buffer was since the last update, 0 to 1: a burst between two updates shows here, 1 means frames were lost |
| `pipeline` | list of `CameraPipelineStage` | | the stages that take frames from the buffer with a queue of their own, and how they keep up |
| `recording_frames` | `int` |  |  |
| `recording_dropped` | `int` |  |  |
| `recording_rate` | `float` | MB/s |  |
| `recording_frame_rate` | `float` | Hz | the mean rate during the last recording, set when it ends (frame n is at n / this when the camera has no clock of its own) |
| `processing` | `CameraProcessing` |  |  |
| `has_reference` | `bool` |  |  |
| `views` | list of `CameraView` | | views that analyses of other devices offer on the frames (C# devices of the same server, CameraLink.Attach) |
| `overlays` | list of `CameraOverlay` | | overlays such analyses draw over the picture |

Each entry of `pipeline` (`CameraPipelineStage`):

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `name` | `str` |  | recording, processing |
| `usage` | `float` | 1 | the part of its queue that is filled now, 0 to 1 |
| `peak` | `float` | 1 | the fullest its queue was since the last update, 0 to 1: at 1 it skips frames |
| `limit` | `int` |  | the most frames of the buffer it may hold |
| `skipped` | `int` |  | frames it skipped because its queue was full |

Each entry of `views` (`CameraView`):

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `name` | `str` |  | what the image stream's `view` takes |
| `title` | `str` |  |  |
| `unit` | `str` |  | the unit of its values |
| `device` | `str` |  | the device whose analysis makes it |

Each entry of `overlays` (`CameraOverlay`):

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `name` | `str` |  | what the image stream's `overlays` takes |
| `title` | `str` |  |  |
| `device` | `str` |  |  |

**Actions**

- `start()`: Starts acquiring.
- `stop()`: Stops acquiring.
- `set_exposure(exposure: float)`: The exposure time in milliseconds (also while acquiring).
- `set_roi(x: int, y: int, width: int, height: int)`: The region of the sensor that is read out, in sensor pixels; the camera may round it to its steps (the state has what it made of it).
- `set_processing(mode: str, frames: int = 20, normalize_power: bool = False)`: What the processing stage makes of the frames: none, average, differential or referenced.
- `take_reference(frames: int = 100)`: Makes the reference image of the next frames (median per pixel, outliers left out).
- `clear_reference()`: Forgets the reference.
- `set_record_data(record: bool)` *(optional)*: Whether recordings take this device's frames; refused while a recording runs.
- `set_frame_rate(frame_rate: float)` *(optional)*: The frame rate in hertz, for cameras that can set it; 0: run freely, as fast as the exposure allows (if the state has `can_run_free`).
A camera that has it says what it is set to in `frame_rate_target` (0: free running); `frame_rate` is always the measured rate.

**The `image` stream**

The picture of the camera for a display: a region of the frame, binned to the size of the client's canvas and mapped to 8-bit grey by the levels it asks for (no compression), or the exact values of a small region. The raw frames, a processed view, the reference, or the view of an analysis another device attached to the camera (its picture in real values, mapped to grey the same way), with the shapes of the overlays asked for. A widget reads it with `useStream(device, 'image', parameters)` (`data` is a typed array of the frame's `dtype`); scripts take data from the device's actions instead. Parameters a client may give (all optional):

| Parameter | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `view` | `str` |  | "raw" (default), "average", "differential", "referenced" (the processing stage's result, while it is in that mode), "reference", or the `name` of an entry of the state's `views` |
| `region` | `CameraRoi` |  | `{x, y, width, height}` (the shape of the state's `roi`), in pixels of the frame (the readout region starts at 0, 0); default: all of it |
| `max_width` | `int` |  | the most pixels the client shows across (default 1280); the server bins to fit |
| `max_height` | `int` |  | and down (default 1024) |
| `levels` | `list[float]` |  | [low, high]: the values that become black and white (in the view's units); default: automatic, following the picture over about 0.5 s |
| `mark_saturated` | `bool` |  | raw view: saturated pixels (or bins with one) become 255, everything else at most 254 |
| `depth` | `int` |  | 8 (default) or 16: the exact values of the region (at most 1M pixels, cut at the bottom), not binned; an analysis's view gives them as 32-bit floats |
| `overlays` | `list[str]` |  | `name`s of entries of the state's `overlays` whose shapes go with every image (meta `overlays`) |

What every frame's `meta` says:

| Meta | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `dtype` | `str` |  | `"\|u1"` (8-bit grey), `"<u2"` (depth 16: the values) or `"<f4"` (depth 16 of an analysis's view) |
| `shape` | `list[int]` |  | `[height, width]` |
| `width` | `int` |  | of the image sent |
| `height` | `int` |  |  |
| `depth` | `int` |  | 8, 16, or 32 (the floats of an analysis's view) |
| `view` | `str` |  | as asked for (a processed view that is not running gives the raw view) |
| `region` | `CameraRoi` |  | `{x, y, width, height}`: the part of the frame shown, in pixels of the frame |
| `binning` | `int` |  | frame pixels per image pixel, in each direction |
| `sequence` | `int` |  | the newest camera frame in the image (frames count from 1 at the start of the acquisition; the reference: the newest frame that went into it) |
| `timestamp` | `float` | s | of that frame: the camera's clock when `camera_clock`, else the time it arrived since the acquisition started (the reference: when it was made) |
| `camera_clock` | `bool` |  | whether `timestamp` is the camera's own clock |
| `frame_rate` | `float` | Hz | measured, as the state's `frame_rate` |
| `frames` | `int` |  | processed views: the frames of the window |
| `low` | `float` |  | 8-bit images: the value shown black (in the view's units) |
| `high` | `float` |  | the value shown white |
| `min` | `float` |  | the smallest value of the region (in the view's units) |
| `max` | `float` |  | the largest |
| `mean` | `float` |  | the mean |
| `saturated` | `int` |  | pixels of the region at the top of the sensor's range (raw and reference views) |
| `bit_depth` | `int` |  | significant bits of a raw value |
| `sensor_width` | `int` |  | the size of the frames (the readout region) |
| `sensor_height` | `int` |  |  |
| `histogram` | `list[int]` |  | 256 bins of the region's values over a fixed range (from histogram_min to histogram_max) |
| `histogram_min` | `float` |  | in the view's units |
| `histogram_max` | `float` |  |  |
| `offset` | `float` |  | differential and referenced views: a stored value is offset + value x scale (a difference in raw steps, a contrast as a fraction) |
| `scale` | `float` |  |  |
| `title` | `str` |  | an analysis's view: its title |
| `unit` | `str` |  | an analysis's view: the unit of its values |
| `symmetric` | `bool` |  | an analysis's view: values around zero (automatic levels are symmetric) |
| `overlays` | `list[dict]` |  | the overlays asked for: `{name, sequence, shapes}`, sequence = the frame they belong to; a shape is `{kind, tone, ...}` in pixels of the frame: line `x1, y1, x2, y2`, ellipse `x, y, radius_x, radius_y`, rectangle `x, y, width, height`, crosshair `x, y, size`, text `x, y, text`; tone accent, good, warn or bad |

