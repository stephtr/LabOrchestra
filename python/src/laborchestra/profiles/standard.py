"""The profiles that ship with LabOrchestra. Version 1 of each: additions are allowed within a version, changes need version 2."""

from typing import Annotated, Literal, NotRequired, TypedDict

from ._machinery import Profile, Stream, Unit, optional


# What the C# base classes put into their streams (OscilloscopeBase.RenderDisplay, CameraBase/ImageRenderer): change both together.
DISPLAY_STREAM = Stream(
    "The spectrum or the time trace of the inputs that are on, thinned to what a screen shows, for every client in the range it asks for.",
    parameters=[
        ("mode", "str", "", '"fft" (the spectrum) or "time" (the time trace); default: the state\'s `display_mode`'),
        ("x_min", "float", "Hz or s", "the start of the part of the axis to send; default: the start of the axis"),
        ("x_max", "float", "Hz or s", "its end; default: the end of the axis"),
        ("max_points", "int", "", "about how many points per input (default 2000); more are reduced to a (min, max) pair per bucket, so no peak is lost"),
    ],
    meta=[
        ("dtype", "str", "", '`"<f4"`: float32'),
        ("shape", "list[int]", "", "`[len(channels), length]`: a row per input"),
        ("mode", "str", "", '"fft" or "time"'),
        ("channels", "list[int]", "", "the inputs in the rows (those that are on and have data)"),
        ("length", "int", "", "points per row"),
        ("x_min", "float", "Hz or s", "where the data begins: point i is at x_min + i (x_max - x_min) / (length - 1)"),
        ("x_max", "float", "Hz or s", "where it ends"),
        ("x_extent", "list[float]", "Hz or s", "the whole axis, [min, max] (a spectrum 0 to sample_rate / 2, a trace 0 to (fft_length - 1) / sample_rate): how far a zoom can go out"),
        ("x_unit", "str", "", '"Hz" or "s"'),
        ("unit", "str", "", '"dBV" (spectrum) or "V" (time trace). A spectrum is in dBV rms, as on an oscilloscope: a sine of 1 V rms reads 0 dBV (0 dBm into 50 ohm '
         "is -13 dBV) whatever fft_length, sample_rate and the window are; noise reads its power in `resolution_bandwidth`, so its level moves with them. "
         "`get_fft` returns the same"),
        ("envelope", "bool", "", "the points are (min, max) pairs of buckets"),
        ("sample_rate", "float", "Hz", "per input"),
        ("fft_length", "int", "", "samples per FFT"),
        ("resolution_bandwidth", "float", "Hz", "the equivalent noise bandwidth of one bin of the spectrum (window x sample_rate / fft_length)"),
        ("peaks", "list[float]", "mV", "per row, the largest |sample| of the last 0.1 to 0.2 s (as the input's `range`: the level meter)"),
        ("clipped_ago", "list[float | None]", "s", "per row, since the signal last reached the range (None: not since the start or the last change of the range)"),
    ],
)

IMAGE_STREAM = Stream(
    "The picture of the camera for a display: a region of the frame, binned to the size of the client's canvas and mapped to 8-bit grey by the levels it "
    "asks for (no compression), or the exact values of a small region. The raw frames, a processed view, the reference, or the view of an analysis "
    "another device attached to the camera (its picture in real values, mapped to grey the same way), with the shapes of the overlays asked for.",
    parameters=[
        ("view", "str", "", '"raw" (default), "average", "differential", "referenced" (the processing stage\'s result, while it is in that mode), "reference", or the `name` of an entry of the state\'s `views`'),
        ("region", "CameraRoi", "", "`{x, y, width, height}` (the shape of the state\'s `roi`), in pixels of the frame (the readout region starts at 0, 0); default: all of it"),
        ("max_width", "int", "", "the most pixels the client shows across (default 1280); the server bins to fit"),
        ("max_height", "int", "", "and down (default 1024)"),
        ("levels", "list[float]", "", "[low, high]: the values that become black and white (in the view\'s units); default: automatic, following the picture over about 0.5 s"),
        ("mark_saturated", "bool", "", "raw view: saturated pixels (or bins with one) become 255, everything else at most 254"),
        ("depth", "int", "", "8 (default) or 16: the exact values of the region (at most 1M pixels, cut at the bottom), not binned; an analysis\'s view gives them as 32-bit floats"),
        ("overlays", "list[str]", "", "`name`s of entries of the state\'s `overlays` whose shapes go with every image (meta `overlays`)"),
    ],
    meta=[
        ("dtype", "str", "", '`"|u1"` (8-bit grey), `"<u2"` (depth 16: the values) or `"<f4"` (depth 16 of an analysis\'s view)'),
        ("shape", "list[int]", "", "`[height, width]`"),
        ("width", "int", "", "of the image sent"),
        ("height", "int", "", ""),
        ("depth", "int", "", "8, 16, or 32 (the floats of an analysis\'s view)"),
        ("view", "str", "", "as asked for (a processed view that is not running gives the raw view)"),
        ("region", "CameraRoi", "", "`{x, y, width, height}`: the part of the frame shown, in pixels of the frame"),
        ("binning", "int", "", "frame pixels per image pixel, in each direction"),
        ("sequence", "int", "", "the newest camera frame in the image (frames count from 1 at the start of the acquisition; the reference: the newest frame that went into it)"),
        ("timestamp", "float", "s", "of that frame: the camera\'s clock when `camera_clock`, else the time it arrived since the acquisition started (the reference: when it was made)"),
        ("camera_clock", "bool", "", "whether `timestamp` is the camera\'s own clock"),
        ("frame_rate", "float", "Hz", "measured, as the state\'s `frame_rate`"),
        ("frames", "int", "", "processed views: the frames of the window"),
        ("low", "float", "", "8-bit images: the value shown black (in the view\'s units)"),
        ("high", "float", "", "the value shown white"),
        ("min", "float", "", "the smallest value of the region (in the view\'s units)"),
        ("max", "float", "", "the largest"),
        ("mean", "float", "", "the mean"),
        ("saturated", "int", "", "pixels of the region at the top of the sensor\'s range (raw and reference views)"),
        ("bit_depth", "int", "", "significant bits of a raw value"),
        ("sensor_width", "int", "", "the size of the frames (the readout region)"),
        ("sensor_height", "int", "", ""),
        ("histogram", "list[int]", "", "256 bins of the region\'s values over a fixed range (from histogram_min to histogram_max)"),
        ("histogram_min", "float", "", "in the view\'s units"),
        ("histogram_max", "float", "", ""),
        ("offset", "float", "", "differential and referenced views: a stored value is offset + value x scale (a difference in raw steps, a contrast as a fraction)"),
        ("scale", "float", "", ""),
        ("title", "str", "", "an analysis\'s view: its title"),
        ("unit", "str", "", "an analysis\'s view: the unit of its values"),
        ("symmetric", "bool", "", "an analysis\'s view: values around zero (automatic levels are symmetric)"),
        ("overlays", "list[dict]", "", "the overlays asked for: `{name, sequence, shapes}`, sequence = the frame they belong to; a shape is `{kind, tone, ...}` in pixels "
         "of the frame: line `x1, y1, x2, y2`, ellipse `x, y, radius_x, radius_y`, rectangle `x, y, width, height`, crosshair `x, y, size`, text `x, y, text`; "
         "tone accent, good, warn or bad"),
    ],
)


class PressureChannel(TypedDict):
    name: str  # the channel in scripts (lab.<device>.chamber): made from the label by the host, never set by a driver
    label: str  # what the lab calls it ("Chamber"): the option channel_names, else "Channel <index>"; put there by the host
    pressure: Annotated[float | None, Unit("mbar")]  # None unless the status is ok, never 0
    status: str  # "ok", "underrange", "overrange", "error", ...


class PressureSensor(Profile):
    """A vacuum gauge controller with one or more gauges."""

    name = "pressure_sensor"
    version = 1
    channels: list[PressureChannel]


class Polarimeter(Profile):
    """Polarization of a light beam: the ellipse (theta, eta), the degree of polarization and the power."""

    name = "polarimeter"
    version = 1
    optional_fields = ("wavelength",)
    status: str  # "ok", or why the values are not valid (power too low, ...)
    theta: Annotated[float | None, Unit("rad")]  # azimuth of the ellipse
    eta: Annotated[float | None, Unit("rad")]  # ellipticity angle
    dop: Annotated[float | None, Unit("1")]  # degree of polarization, 0 to 1
    power: Annotated[float | None, Unit("W")]
    wavelength: Annotated[float, Unit("nm")]  # what the polarimeter is calibrated for; set_wavelength

    @optional
    def set_wavelength(self, wavelength: float):
        """The wavelength of the light in nanometres (the polarimeter's calibration depends on it)."""


PositionerMode = Literal["closed_loop", "voltage", "step"]


class PositionerChannel(TypedDict):
    name: str  # the channel in scripts (lab.<device>.qwp): made from the label by the host, never set by a driver
    label: str  # what the lab calls it ("QWP"): the option channel_names, else "Channel <index>"; put there by the host
    type: Literal["rotation", "linear", "discrete", "unknown"]  # discrete: fixed positions (slider, turret, filter wheel); unknown: a channel this driver cannot move
    unit: Literal["deg", "um", "slot", "V", "percent", "steps", "none"]  # follows the type, and the mode of a stage that has modes
    target_position: float | None
    actual_position: float | None
    status: str  # "ok", or why the position is not known
    is_moving: NotRequired[bool]  # a stage that knows whether it is under way (the SmarAct does); the others leave it out
    # a stage that can be driven in more than one way (the SmarAct: closed loop with its sensor, the piezo voltage, single steps);
    # one without modes leaves both out and moves to positions in the unit of its type
    mode: NotRequired[PositionerMode]
    modes: NotRequired[list[PositionerMode]]  # what this channel can do (another channel of the same controller may differ)
    is_referenced: NotRequired[bool]  # a stage that has to find its reference mark before its positions mean anything (``home``)
    velocity: NotRequired[float]  # in the unit of the positions per second (steps per second in step mode)


class Positioner(Profile):
    """Motorized stages, one channel each: rotation (degrees), linear (micrometers), or discrete positions such as a slider, an objective turret
    or a filter wheel (the slot number, a whole number). The unit of a channel is in its
    ``unit`` field and follows its type; the driver converts.

    A stage that can be driven in more than one way says so per channel in ``modes`` and ``mode``, and the unit follows the mode:
    ``closed_loop`` (the stage's sensor: degrees or micrometers), ``voltage`` (the piezo's voltage: "V", or "percent" of the range where
    the driver does not know the voltage), ``step`` (single steps, no sensor: "steps", counted from where the mode was set, so a position
    in steps is relative to that). ``set_position`` and ``move_by`` work in every mode, in its unit."""

    name = "positioner"
    version = 1
    channels: list[PositionerChannel]

    @classmethod
    def validate(cls, state: dict) -> list[str]:
        allowed = {"rotation": {"deg", "V", "percent", "steps"}, "linear": {"um", "V", "percent", "steps"}, "discrete": {"slot"}, "unknown": {"none"}}
        by_mode = {"closed_loop": {"deg", "um"}, "voltage": {"V", "percent"}, "step": {"steps"}}
        problems = []
        for i, c in enumerate(state["channels"]):
            if c["unit"] not in allowed[c["type"]]:
                problems.append(f"channels[{i}] is a {c['type']}, so its unit must be one of {sorted(allowed[c['type']])}, not {c['unit']}")
            mode = c.get("mode")
            if mode is not None and c["unit"] not in by_mode[mode] and c["type"] != "unknown":
                problems.append(f"channels[{i}] is in {mode} mode, so its unit must be one of {sorted(by_mode[mode])}, not {c['unit']}")
            if c["type"] == "discrete":
                problems += [f"channels[{i}].{k} is a slot, so a whole number, not {c[k]}" for k in ("target_position", "actual_position")
                             if isinstance(c.get(k), float) and not c[k].is_integer()]
            if mode is not None and "modes" in c and mode not in c["modes"]:
                problems.append(f"channels[{i}] is in {mode} mode, which is not one of its modes {c['modes']}")
        return problems

    def set_position(self, channel: int, position: float):
        """Moves a channel to a position (in its unit) and returns when it is there."""

    @optional
    def move_by(self, channel: int, distance: float):
        """Moves a channel by a distance from its target (negative: backwards) and returns when it is there; a stage that moves
        only in steps (a Picomotor) has this and no absolute position of its own."""

    @optional
    def stop(self, channel: int | None = None):
        """Stops a move in progress (one channel, or all); the interrupted move fails with InterruptedError."""

    @optional
    def set_mode(self, channel: int, mode: str):
        """One of the channel's ``modes``; the unit, target and velocity follow it."""

    @optional
    def home(self, channel: int):
        """Moves to the stage's reference mark and returns when it is there (``is_referenced`` is then true)."""

    @optional
    def set_velocity(self, channel: int, velocity: float):
        """In the unit of the positions per second (steps per second in step mode)."""

    @optional
    def jog(self, channel: int, speed: float):
        """Moves a channel continuously while a button is held: ``speed`` is -1 to 1, a fraction of its ``velocity`` (the sign is the
        direction), 0 stops. Returns at once. The move lasts only 0.25 s after the call, so a caller that holds a button calls it again
        every 0.1 s, and a caller that is gone (a closed page, a lost network) never leaves the stage running; the target is then where
        the stage stopped. Drivers use ``laborchestra.jog.Jogs``."""


class FrequencyChannel(TypedDict):
    name: str  # the channel in scripts (lab.<device>.cavity_detuning): made from the label by the host, never set by a driver
    label: str  # what the lab calls it ("Cavity detuning"): the option channel_names, else "Channel <index>"; put there by the host
    frequency: Annotated[float, Unit("Hz")]
    power: Annotated[float, Unit("dBm")]
    is_on: bool
    # what the output can do, where the driver knows it (a widget refuses a value outside before it is sent; the driver still checks)
    frequency_min: NotRequired[Annotated[float, Unit("Hz")]]
    frequency_max: NotRequired[Annotated[float, Unit("Hz")]]
    power_min: NotRequired[Annotated[float, Unit("dBm")]]
    power_max: NotRequired[Annotated[float, Unit("dBm")]]


class FrequencyGenerator(Profile):
    """An RF signal generator with one or more outputs."""

    name = "frequency_generator"
    version = 1
    channels: list[FrequencyChannel]

    def set_frequency(self, channel: int, frequency: float):
        """Hz."""

    def set_power(self, channel: int, power: float):
        """dBm."""

    def set_on(self, channel: int, is_on: bool):
        """Switches the output on or off."""


class FunctionChannel(TypedDict):
    name: str  # the channel in scripts (lab.<device>.modulation): made from the label by the host, never set by a driver
    label: str  # what the lab calls it ("Modulation"): the option channel_names, else "Channel <index>"; put there by the host
    function: Literal["sine", "square", "ramp", "pulse", "noise", "dc", "arb"]  # "arb": the waveform stored in the instrument
    frequency: Annotated[float, Unit("Hz")]
    amplitude: Annotated[float, Unit("Vpp")]  # peak to peak, into the load the output is set for (``load``)
    offset: Annotated[float, Unit("V")]
    is_on: bool
    # optional: what the instrument has, and what the output can do where the driver knows it
    functions: NotRequired[list[str]]  # the functions this output offers
    phase: NotRequired[Annotated[float, Unit("deg")]]
    duty_cycle: NotRequired[Annotated[float, Unit("%")]]  # of a square or pulse
    load: NotRequired[Annotated[float | None, Unit("ohm")]]  # what the instrument assumes is connected (50); None: high impedance
    frequency_min: NotRequired[Annotated[float, Unit("Hz")]]
    frequency_max: NotRequired[Annotated[float, Unit("Hz")]]
    amplitude_min: NotRequired[Annotated[float, Unit("Vpp")]]
    amplitude_max: NotRequired[Annotated[float, Unit("Vpp")]]


class FunctionGenerator(Profile):
    """A function generator (an "AWG" in many catalogues): standard waveforms with frequency, amplitude and offset on one or more outputs.
    An RF source with a frequency and a power in dBm is a ``FrequencyGenerator`` instead. No restart switches an output on."""

    name = "function_generator"
    version = 1
    channels: list[FunctionChannel]

    def set_function(self, channel: int, function: str):
        """sine, square, ramp, pulse, noise, dc or arb (one of the channel's ``functions`` where it has them)."""

    def set_frequency(self, channel: int, frequency: float):
        """Hz."""

    def set_amplitude(self, channel: int, amplitude: float):
        """Volts peak to peak, into the load the output is set for."""

    def set_offset(self, channel: int, offset: float):
        """Volts."""

    def set_on(self, channel: int, is_on: bool):
        """Switches the output on or off."""

    @optional
    def set_phase(self, channel: int, phase: float):
        """Degrees."""

    @optional
    def set_duty_cycle(self, channel: int, duty_cycle: float):
        """Percent, of a square or pulse."""

    @optional
    def set_load(self, channel: int, load: float | None):
        """The load the output is set for, in ohms (50); None: high impedance. The amplitude the instrument puts out follows it."""


class PowerSupplyChannel(TypedDict):
    name: str  # the channel in scripts (lab.<device>.heater): made from the label by the host, never set by a driver
    label: str  # what the lab calls it ("Heater"): the option channel_names, else "Channel <index>"; put there by the host
    target_voltage: Annotated[float, Unit("V")]  # what the output regulates to while the current stays below the limit
    current_limit: Annotated[float, Unit("A")]  # above it the output regulates the current instead
    actual_voltage: Annotated[float, Unit("V")]  # measured at the output
    actual_current: Annotated[float, Unit("A")]
    is_on: bool
    # optional, where the instrument has it
    mode: NotRequired[Literal["constant_voltage", "constant_current"] | None]  # what it regulates now; None while the output is off
    voltage_max: NotRequired[Annotated[float, Unit("V")]]  # the highest target_voltage it takes
    current_max: NotRequired[Annotated[float, Unit("A")]]
    over_voltage_limit: NotRequired[Annotated[float | None, Unit("V")]]  # the protection switches the output off above it; None: off
    is_tripped: NotRequired[bool]  # a protection switched the output off; clear_trip before it can go on again


class PowerSupply(Profile):
    """A DC power supply with one or more outputs, each with a voltage and a current limit. No restart switches an output on."""

    name = "power_supply"
    version = 1
    channels: list[PowerSupplyChannel]

    def set_voltage(self, channel: int, voltage: float):
        """The target voltage in volts."""

    def set_current_limit(self, channel: int, current: float):
        """The current limit in amperes."""

    def set_on(self, channel: int, is_on: bool):
        """Switches the output on or off."""

    @optional
    def set_over_voltage_limit(self, channel: int, voltage: float | None):
        """The over-voltage protection in volts; None switches it off where the instrument allows that."""

    @optional
    def clear_trip(self, channel: int):
        """Clears a protection that switched the output off (the output stays off)."""


class TurboPumpChannel(TypedDict):
    name: str  # the channel in scripts (lab.<device>.turbo_1): made from the label by the host, never set by a driver
    label: str  # what the lab calls it ("Turbo 1"): the option channel_names, else "Channel <index>"; put there by the host
    status: str  # "ok", or why the values are not valid (not connected, no answer, ...)
    is_running: bool | None  # None unless the status is ok
    is_standby: bool | None  # the reduced speed some controllers offer
    actual_speed: Annotated[float | None, Unit("Hz")]
    target_speed: Annotated[float | None, Unit("Hz")]
    current: Annotated[float | None, Unit("A")]
    power: Annotated[float | None, Unit("W")]
    voltage: Annotated[float | None, Unit("V")]
    operating_hours: Annotated[int | None, Unit("h")]
    error_code: str | None  # the controller's own error, None when it reports none


class TurboPump(Profile):
    """Turbo molecular pumps, one channel each (a controller per pump or several in one box)."""

    name = "turbo_pump"
    version = 1
    channels: list[TurboPumpChannel]

    def start(self, channel: int):
        """Switches the pump on; the speed follows."""

    def stop(self, channel: int):
        """Switches the pump off; it runs down."""

    def set_speed(self, channel: int, speed: float):
        """The speed the pump runs at, in Hz."""

    @optional
    def set_standby(self, channel: int, is_standby: bool):
        """Switches the reduced-speed mode on or off."""


class OscilloscopeChannel(TypedDict):
    name: str  # the channel in scripts (lab.<device>.photodiode): made from the label by the host, never set by a driver
    label: str  # what the lab calls it ("Photodiode"): the option channel_names, else "Channel <index>"; put there by the host
    is_active: bool
    range: Annotated[int, Unit("mV")]  # the input takes -range to +range (1000: +-1 V); in thousandths of `unit` for a channel that has one
    coupling: NotRequired[Literal["AC", "DC"]]  # left out: the channel has none (a value measured on a camera's frames), and widgets offer none; set_coupling is then refused
    unit: NotRequired[str]  # a channel whose values are not volts (a position in px measured on a camera's frames); left out: volts
    offset: NotRequired[float]  # the middle of the channel's axis in its unit (the range counts from it); left out: 0


class Oscilloscope(Profile):
    """An oscilloscope that streams samples to a pipeline on the server (spectrum and trace as the ``display`` stream, raw channels into
    recordings). Its drivers are written in C# (the data rate does not allow a process in between), so the profile is declared there with
    ``[Profile("oscilloscope", 1)]``; this class is the definition they are checked against."""

    name = "oscilloscope"
    version = 1
    optional_fields = ("record_data", "ranges", "fft_resolution_bandwidth", "stop_reason")
    is_running: bool
    stop_reason: str | None  # why the acquisition stopped by itself (its source stopped, too many samples missing); None while running or after a stop by hand
    is_recording: bool
    record_data: bool  # whether a recording takes this device's raw data (false: it is only watched); set_record_data, not while a recording runs
    sample_rate: Annotated[float, Unit("Hz")]  # per channel; what the hardware took (set_sample_rate asks); the spectrum goes up to half of it
    fft_length: int
    fft_resolution_bandwidth: Annotated[float, Unit("Hz")]  # of one bin of the spectrum (the window's noise bandwidth x sample_rate / fft_length)
    channels: list[OscilloscopeChannel]
    ranges: list[Annotated[int, Unit("mV")]]  # the ranges set_range takes, smallest first (they depend on the model); empty: the range cannot be chosen (the axes are the driver's), and widgets offer none; set_range is then refused
    streams = {"display": DISPLAY_STREAM}

    def start(self):
        """Starts the acquisition."""

    def stop(self):
        """Stops it."""

    @optional
    def set_range(self, channel: int, range: int):
        """The range of an input in millivolts (it takes -range to +range); one of ``ranges``."""

    def set_active(self, channel: int, is_active: bool):
        """Switches an input on or off."""

    @optional
    def set_coupling(self, channel: int, coupling: str):
        """AC or DC."""

    def set_sample_rate(self, sample_rate: float):
        """Samples per second and channel (the spectrum goes up to half of it); the hardware may take a rate close by, which the state shows."""

    def set_fft_length(self, length: int):
        """The number of samples per FFT (a power of two)."""

    @optional
    def set_record_data(self, record: bool):
        """Whether recordings take this device's raw data; refused while a recording runs."""


class CameraRoi(TypedDict):
    x: int  # sensor pixels
    y: int
    width: int
    height: int


class CameraProcessing(TypedDict):
    mode: Literal["none", "average", "differential", "referenced"]
    frames: int  # the average, or each of the two groups of the differential
    normalize_power: bool
    skipped: Annotated[float, Unit("1")]  # the share of the frames the stage could not take because it was busy, 0 to 1


class CameraPipelineStage(TypedDict):
    name: str  # recording, processing
    usage: Annotated[float, Unit("1")]  # the part of its queue that is filled now, 0 to 1
    peak: Annotated[float, Unit("1")]  # the fullest its queue was since the last update, 0 to 1: at 1 it skips frames
    limit: int  # the most frames of the buffer it may hold
    skipped: int  # frames it skipped because its queue was full


class CameraView(TypedDict):
    name: str  # what the image stream's `view` takes
    title: str
    unit: str  # the unit of its values
    device: str  # the device whose analysis makes it


class CameraOverlay(TypedDict):
    name: str  # what the image stream's `overlays` takes
    title: str
    device: str


class CameraRoiLimits(TypedDict):
    x_step: int  # the steps in which the region is set (it snaps to them, outward), and its smallest size
    y_step: int
    width_step: int
    height_step: int
    min_width: int
    min_height: int


class Camera(Profile):
    """A monochrome camera (8 to 16 bits) that streams frames to a pipeline on the server: the ``image`` stream for displays, recordings of every
    frame as ``<device>.npy`` of shape (frames, height, width) (with ``<device>_t.npy``, seconds from the start of the recording, only when
    the camera has a clock of its own: else frame n is at n / frame rate, ``Recording.frame_times``), and a processing stage (average, differential, referenced). Drivers are written in C# (the data
    rate does not allow a process in between), so the profile is declared there with ``[Profile("camera", 1)]``; this class is the definition they
    are checked against. Every setting of the camera beyond these is reachable generically with ``list_features``, ``get_feature`` and
    ``set_feature`` (named like GenICam's standard features, ``ExposureTime``, ``Gain``, ...)."""

    name = "camera"
    version = 1
    optional_fields = ("record_data", "roi_limits", "frame_rate_target", "can_set_frame_rate", "can_run_free", "recording_frame_rate", "buffer_peak", "pipeline",
                       "frames_lost_by_camera", "views", "overlays")
    is_running: bool
    is_recording: bool
    record_data: bool  # whether a recording takes this device's frames (false: it is only watched); set_record_data, not while a recording runs
    sensor_width: int
    sensor_height: int
    bit_depth: int  # the significant bits of a pixel value; frames are 16 bit containers
    roi: CameraRoi
    roi_limits: CameraRoiLimits
    exposure: Annotated[float, Unit("ms")]
    exposure_min: Annotated[float, Unit("ms")]
    exposure_max: Annotated[float, Unit("ms")]
    frame_rate: Annotated[float, Unit("Hz")]  # measured; 0 while not acquiring
    frame_rate_target: Annotated[float, Unit("Hz")]  # what set_frame_rate set; 0: free running (as fast as the exposure allows)
    can_set_frame_rate: bool
    can_run_free: bool  # whether set_frame_rate(0) lets the camera run freely
    frames_acquired: int
    frames_dropped: int  # lost because the buffer was full, or reported lost by the camera
    frames_lost_by_camera: int  # the part of frames_dropped the camera lost before the pipeline (its frame counter jumped)
    buffer_usage: Annotated[float, Unit("1")]  # 0 to 1
    buffer_peak: Annotated[float, Unit("1")]  # the fullest the buffer was since the last update, 0 to 1: a burst between two updates shows here, 1 means frames were lost
    pipeline: list[CameraPipelineStage]  # the stages that take frames from the buffer with a queue of their own, and how they keep up
    recording_frames: int
    recording_dropped: int
    recording_rate: Annotated[float, Unit("MB/s")]
    recording_frame_rate: Annotated[float, Unit("Hz")]  # the mean rate during the last recording, set when it ends (frame n is at n / this when the camera has no clock of its own)
    processing: CameraProcessing
    has_reference: bool
    views: list[CameraView]  # views that analyses of other devices offer on the frames (C# devices of the same server, CameraLink.Attach)
    overlays: list[CameraOverlay]  # overlays such analyses draw over the picture
    streams = {"image": IMAGE_STREAM}

    def start(self):
        """Starts acquiring."""

    def stop(self):
        """Stops acquiring."""

    def set_exposure(self, exposure: float):
        """The exposure time in milliseconds (also while acquiring)."""

    def set_roi(self, x: int, y: int, width: int, height: int):
        """The region of the sensor that is read out, in sensor pixels; the camera may round it to its steps (the state has what it made of it)."""

    def set_processing(self, mode: str, frames: int = 20, normalize_power: bool = False):
        """What the processing stage makes of the frames: none, average, differential or referenced."""

    def take_reference(self, frames: int = 100):
        """Makes the reference image of the next frames (median per pixel, outliers left out)."""

    def clear_reference(self):
        """Forgets the reference."""

    @optional
    def set_record_data(self, record: bool):
        """Whether recordings take this device's frames; refused while a recording runs."""

    @optional
    def set_frame_rate(self, frame_rate: float):
        """The frame rate in hertz, for cameras that can set it; 0: run freely, as fast as the exposure allows (if the state has ``can_run_free``).
        A camera that has it says what it is set to in ``frame_rate_target`` (0: free running); ``frame_rate`` is always the measured rate."""


class LaserBurst(TypedDict):
    size: int  # the pulses that one fire_burst releases; 1: a single pulse
    size_max: NotRequired[int]  # the most set_burst_size takes; 1 for a laser that only fires single pulses


class LaserPulses(TypedDict):
    repetition_rate: Annotated[float | None, Unit("Hz")]  # pulses per second leaving the laser (after the divider); None where unknown
    mode: Literal["continuous", "burst", "external"]  # continuous: free running; burst: only on fire_burst; external: on a trigger input
    modes: list[str]  # the modes this laser has
    divider: NotRequired[int]  # the pulse picker passes every n-th pulse (1: all)
    pulse_energy: NotRequired[Annotated[float | None, Unit("J")]]  # measured or computed by the laser
    burst: NotRequired[LaserBurst]  # a laser that can release a counted number of pulses on command


class LaserTuning(TypedDict):
    target_wavelength: Annotated[float, Unit("nm")]
    actual_wavelength: Annotated[float | None, Unit("nm")]  # what the laser measures; None while it does not know (moving, no wavemeter)
    wavelength_min: Annotated[float, Unit("nm")]
    wavelength_max: Annotated[float, Unit("nm")]


class LaserChannel(TypedDict):
    name: str  # the channel in scripts (lab.<device>.pump): made from the label by the host, never set by a driver
    label: str  # what the lab calls it ("Pump"): the option channel_names, else "Channel <index>"; put there by the host
    is_on: bool  # emission
    target_power: float  # in power_unit
    power_unit: Literal["W", "%"]  # W where the laser regulates its output power; % where it only knows a level (pump current, a filter's amplitude)
    status: str  # "ok", or why the laser does not emit as set (interlock open, warming up, fault ...)
    # optional, where the laser has it
    actual_power: NotRequired[Annotated[float | None, Unit("W")]]  # measured at the output
    power_min: NotRequired[float]  # in power_unit
    power_max: NotRequired[float]
    wavelength: NotRequired[Annotated[float, Unit("nm")]]  # of a laser whose wavelength is fixed (a tunable one has ``tuning``)
    actual_current: NotRequired[Annotated[float | None, Unit("A")]]  # diode or pump current
    temperature: NotRequired[Annotated[float | None, Unit("degC")]]  # of the diode or the head
    is_interlock_ok: NotRequired[bool]  # False: the interlock keeps the laser off
    is_shutter_open: NotRequired[bool]
    # optional parts: a laser has all of a part (its required fields) or none of it
    pulses: NotRequired[LaserPulses]  # a pulsed laser
    tuning: NotRequired[LaserTuning]  # a tunable laser


class Laser(Profile):
    """A laser with one or more lines (a laser combiner has several, most lasers one). Power, emission on/off, and optional parts: ``pulses``
    for a pulsed laser (repetition rate, mode, divider, bursts) and ``tuning`` for a tunable one. A part is there completely or not at all;
    each action is optional (a value the laser reports but cannot change has none). No restart switches emission on; an interlock that refuses is a ``ValueError`` for the caller."""

    name = "laser"
    version = 1
    channels: list[LaserChannel]

    def set_on(self, channel: int, is_on: bool):
        """Switches emission on or off."""

    def set_power(self, channel: int, power: float):
        """The output power in the channel's ``power_unit`` (W or %)."""

    @optional
    def set_shutter(self, channel: int, is_open: bool):
        """Opens or closes the shutter."""

    @optional
    def set_pulse_mode(self, channel: int, mode: str):
        """continuous, burst or external (one of the channel's ``pulses.modes``)."""

    @optional
    def set_divider(self, channel: int, divider: int):
        """The pulse picker passes every n-th pulse."""

    @optional
    def set_burst_size(self, channel: int, size: int):
        """The pulses that one fire_burst releases (1: a single pulse)."""

    @optional
    def fire_burst(self, channel: int):
        """Releases ``pulses.burst.size`` pulses (in burst mode)."""

    @optional
    def set_wavelength(self, channel: int, wavelength: float):
        """The wavelength in nanometres; returns once the laser is there (or reports why not)."""


class AnalogInputChannel(TypedDict):
    name: str  # the channel in scripts (lab.<device>.photodiode): made from the label by the host, never set by a driver
    label: str  # what the lab calls it ("Photodiode"): the option channel_names, else "Channel <index>"; put there by the host
    voltage: Annotated[float | None, Unit("V")]  # None unless the status is ok
    status: str  # "ok", "overrange", or why there is no value
    range: NotRequired[Annotated[float, Unit("V")]]  # ±; set_range
    ranges: NotRequired[list[Annotated[float, Unit("V")]]]  # the ranges set_range takes


class AnalogInput(Profile):
    """Voltage inputs (a DAQ device such as a LabJack): one reading per channel. On a device that also has outputs, both are parts
    (``inputs = Inputs()`` with ``profiles = [AnalogInput]``, see :class:`laborchestra.Part`)."""

    name = "analog_input"
    version = 1
    channels: list[AnalogInputChannel]

    @optional
    def set_range(self, channel: int, range: float):
        """The input range in volts (±; one of the channel's ``ranges``)."""


class AnalogOutputChannel(TypedDict):
    name: str  # the channel in scripts (lab.<device>.piezo): made from the label by the host, never set by a driver
    label: str  # what the lab calls it ("Piezo"): the option channel_names, else "Channel <index>"; put there by the host
    target_voltage: Annotated[float, Unit("V")]
    voltage_min: NotRequired[Annotated[float, Unit("V")]]
    voltage_max: NotRequired[Annotated[float, Unit("V")]]


class AnalogOutput(Profile):
    """Voltage outputs (a DAQ device such as a LabJack). No restart changes an output: connecting only reads it, where the device can."""

    name = "analog_output"
    version = 1
    channels: list[AnalogOutputChannel]

    def set_voltage(self, channel: int, voltage: float):
        """Volts."""
