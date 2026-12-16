"""The oscilloscope pipeline with the simulated acquisition: channel 0 has a tone at 100 kHz, channel 1 at 200 kHz, sample rate 2 MS/s."""

import json
import os
import signal
import time

import numpy as np
import pytest

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server, wait_for
from laborchestra import RemoteError

NO_DECIMATION = {"max_points": 100000}


@pytest.fixture(scope="module")
def osc_server(tmp_path_factory):
    build_server()
    workspace, data = tmp_path_factory.mktemp("workspace"), tmp_path_factory.mktemp("data")
    (workspace / "devices.json").write_text(json.dumps({"devices": {"osc": {"driver": "simulated_oscilloscope"}, "named": {"driver": "simulated_oscilloscope", "config": {"channel_names": {"channels": ["Probe A", "Probe B"], "generator.channels": ["Test tone"]}}}}}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url)
    try:
        yield url, data
    finally:
        print(stop_server(process, log, workspace, url))


@pytest.fixture()
def lab(osc_server):
    with laborchestra.connect(osc_server[0], PASSPHRASE) as lab:
        lab.osc.wait_ready(30)
        lab.osc.set_display_mode("fft")
        lab.osc.set_fft_length(8192)
        lab.osc.channels[2].set_active(False)
        yield lab


def frame_with(frames, condition, timeout=15):
    """The first frame (from now on) with channel 0 that satisfies the condition. (Right after a reset a frame has only the channels that
    already have a spectrum, as its `channels` say.)"""
    end = time.time() + timeout
    while time.time() < end:
        frame = frames.next(5)
        if frame.meta["channels"][0] == 0 and condition(frame):
            return frame
    raise AssertionError("no frame like that")


def spectra(frame):
    meta = frame.meta
    values = frame.array
    assert meta["dtype"] == "<f4" and values.shape == (len(meta["channels"]), meta["length"])
    return np.linspace(meta["x_min"], meta["x_max"], meta["length"]), values


def test_the_oscilloscope_fits_its_profiles(lab):
    """The server checks C# devices against the profiles they claim (the oscilloscope and its signal generator, mounted): no complaint."""
    assert lab.osc.schema["profiles"]
    assert not [e for e in lab.osc.get_logs() if "profile" in e["message"] and e["level"] == "ERROR"]


def test_the_spectrum_shows_the_tones_where_they_are(lab):
    schema = lab.osc.schema
    assert schema["class"] == "SimulatedOscilloscope" and schema["streams"] == ["display"]
    assert {"start", "stop", "set_range", "set_active", "set_coupling", "set_sample_rate", "set_fft_length",
            "set_fft_averaging_duration", "set_fft_window_function", "set_display_mode",
            "reset_fft_storage", "get_fft"} <= {a["name"] for a in schema["actions"]}
    wait_for(lambda: lab.osc.state["is_running"] and lab.osc.state["sample_rate"] == 2e6, 20, "running at 2 MS/s")

    with lab._stream("osc", "display", NO_DECIMATION) as frames:
        frame = frame_with(frames, lambda f: f.meta["mode"] == "fft" and f.meta["fft_length"] == 8192)
        time.sleep(1.0)  # the averaging settles
        frame = frame_with(frames, lambda f: True)
    meta = frame.meta
    assert meta["channels"] == [0, 1] and meta["length"] == 4097 and not meta["envelope"] and meta["sample_rate"] == 2e6
    assert (meta["x_min"], meta["x_max"]) == (0, 1e6) == tuple(meta["x_extent"]) and (meta["unit"], meta["x_unit"]) == ("dBV", "Hz")
    f, values = spectra(frame)
    for row, tone in zip(values, (100e3, 200e3)):
        assert abs(f[np.argmax(row)] - tone) <= 500  # a bin is 244 Hz
        assert row.max() - np.median(row) > 40  # dB above the noise


def test_zooming_and_decimation(lab):
    with lab._stream("osc", "display", {"x_min": 90e3, "x_max": 110e3, "max_points": 100000}) as frames:
        frame = frame_with(frames, lambda f: f.meta["x_max"] < 120e3)
        f, values = spectra(frame)
        assert frame.meta["x_extent"] == [0, 1e6]  # the whole axis, for zooming out
        assert abs(f[0] - 90e3) < 500 and abs(f[-1] - 110e3) < 500 and len(f) < 100  # only the part asked for
        assert abs(f[np.argmax(values[0])] - 100e3) <= 500

        frames.update({"max_points": 2000})  # the whole range, reduced to what a screen can show
        frame = frame_with(frames, lambda f: f.meta["envelope"])
    f, values = spectra(frame)
    assert len(f) < 2200 and len(f) % 2 == 0
    assert values[0].max() - np.median(values[0]) > 40  # the peak survives: it is the maximum of its bucket


def test_the_time_trace_has_the_amplitude_and_length_of_the_signal(lab):
    lab.osc.set_display_mode("time")
    with lab._stream("osc", "display", NO_DECIMATION) as frames:
        frame = frame_with(frames, lambda f: f.meta["mode"] == "time")
    _, values = spectra(frame)
    assert abs(frame.meta["x_max"] - 8191 / 2e6) < 1e-9 and (frame.meta["unit"], frame.meta["x_unit"]) == ("V", "s")  # the length of an FFT block
    assert 0.30 < values[0].max() < 0.34 and -0.34 < values[0].min() < -0.30  # 0 dBm into 50 ohm: 316 mV peak, whatever the range
    # the level meter's peak (mV, like the range) is the largest |sample| of the last 0.1 to 0.2 s: the amplitude
    assert 300 < frame.meta["peaks"][0] < 340
    lab.osc.set_display_mode("fft")


def test_the_level_meter_remembers_a_clipped_signal(lab):
    """The tone (316 mV peak) in a 200 mV range is clipped: the frames say since when, so the meter stays red a while; a new range forgets it."""
    with lab._stream("osc", "display", NO_DECIMATION) as frames:
        assert frame_with(frames, lambda f: True).meta["clipped_ago"][0] is None  # 316 mV in 1 V: not clipped
        try:
            lab.osc.channels[0].set_range(200)
            # (the peak covers the last 0.1 to 0.2 s: the frame after the old window has gone)
            frame = frame_with(frames, lambda f: f.meta["clipped_ago"][0] is not None and f.meta["peaks"][0] < 210)
            assert frame.meta["clipped_ago"][0] < 1 and abs(frame.meta["peaks"][0] - 200) < 10  # clipped at the range
            lab.osc.channels[0].set_active(False)
            lab.osc.channels[0].set_active(True)
            frame = frame_with(frames, lambda f: True)
            assert frame.meta["clipped_ago"][0] is None or frame.meta["clipped_ago"][0] < 0.5, "switched off and on: the old clip is forgotten"
            lab.osc.channels[0].set_range(1000)
            frame = frame_with(frames, lambda f: f.meta["peaks"][0] > 300)
            assert frame.meta["clipped_ago"][0] is None, "a new range starts without the clip of the old one"
        finally:
            lab.osc.channels[0].set_range(1000)
            lab.osc.channels[0].set_active(True)


def test_controls_change_the_pipeline_and_mistakes_are_explained(lab):
    lab.osc.set_fft_length(1024)
    with lab._stream("osc", "display", NO_DECIMATION) as frames:
        frame = frame_with(frames, lambda f: f.meta["fft_length"] == 1024)
        assert frame.meta["length"] == 513
        lab.osc.channels[2].set_active(True)
        assert frame_with(frames, lambda f: f.meta["channels"] == [0, 1, 2]).meta["channels"] == [0, 1, 2]
        lab.osc.channels[2].set_active(False)
    with pytest.raises(RemoteError, match="power of two") as e:
        lab.osc.set_fft_length(1000)
    assert e.value.type == "ValueError"
    with pytest.raises(RemoteError, match="Unknown window function 'nope'"):
        lab.osc.set_fft_window_function("nope")
    with pytest.raises(IndexError, match="no channel 9"):
        lab.osc.channels[9]
    with pytest.raises(RemoteError, match="Invalid coupling"):
        lab.osc.channels[0].set_coupling("XX")
    assert lab.osc.state["ranges"] == [50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000]  # a driver that names none: the default ones
    with pytest.raises(RemoteError, match=r"range 300 mV does not exist on this oscilloscope; use one of 50, 100"):
        lab.osc.channels[0].set_range(300)
    lab.osc.set_fft_window_function("hann")
    assert lab.osc.state["fft_window_function"] == "hann"
    lab.osc.set_fft_window_function("blackman")


def test_the_fft_agrees_with_a_plain_dft_and_get_fft_returns_the_spectrum(lab):
    assert lab.osc.state["fft_engine"] == ("managed" if os.environ.get("LABORCHESTRA_MANAGED_FFT") else "pffft")  # CI must build the native library
    assert lab.osc.fft_self_test() < 1e-3
    lab.osc.set_fft_length(8192)
    wait_for(lambda: lab.osc.channels[0].get_fft(90e3, 110e3)[0].size, 10, "a spectrum")
    time.sleep(0.8)
    f, dbv = lab.osc.channels[0].get_fft(90e3, 110e3)
    assert f.dtype == dbv.dtype == np.float32
    assert abs(f[int(np.argmax(dbv))] - 100e3) <= 500 and 80e3 < f[0] and f[-1] < 120e3
    # dBV rms, as an oscilloscope shows it: the generator's 0 dBm (316 mV peak, -13.0 dBV) whatever the FFT length; the tone is 0.4 of a bin off
    # its nearest bin at both lengths, which costs Blackman about 0.75 dB (the old scale moved by 12 dB from one length to the other)
    assert -14.2 < dbv.max() < -12.8, dbv.max()
    assert abs(lab.osc.state["fft_resolution_bandwidth"] - 1.7268 * 2e6 / 8192) < 1  # Blackman's noise bandwidth is 1.73 bins
    lab.osc.set_fft_length(2048)
    time.sleep(0.8)
    assert abs(lab.osc.channels[0].get_fft(90e3, 110e3)[1].max() - dbv.max()) < 0.3
    lab.osc.set_fft_length(8192)


def test_blocks_overlap_by_half(lab):
    # 2 MS/s in blocks of 8192: 244 spectra a second one after the other, twice as many overlapping by half (Welch: the window's edges count)
    lab.osc.set_fft_length(8192)
    on = sum(c["is_active"] for c in lab.osc.state["channels"])
    whole = on * lab.osc.state["sample_rate"] / 8192
    time.sleep(2.2)  # the rate is measured over a second: one wholly at this length
    assert 1.6 * whole < lab.osc.state["ffts_per_second"] < 2.4 * whole


def test_stopping_stops_the_frames_and_starting_resumes_them(lab):
    with lab._stream("osc", "display", NO_DECIMATION) as frames:
        frames.next(5)
        lab.osc.stop()
        assert lab.osc.state["is_running"] is False
        time.sleep(0.5)
        while True:
            try:
                frames.next(0.6)  # what was already on its way
            except TimeoutError:
                break
        lab.osc.start()
        assert lab.osc.state["is_running"] is True
        frames.next(10)  # frames again


def test_a_recording_has_the_channels_as_continuous_npy_files(osc_server, lab):
    name = f"osc {int(time.time() * 1000)}"
    start = time.time()
    with lab.recording(name):
        time.sleep(1.5)
        assert lab.osc.state["is_recording"] is True
    seconds = time.time() - start
    rec = laborchestra.load_recording(osc_server[1] / "recordings" / name)
    c1, c2 = rec.channel("osc", 0), rec.channel("osc", 1)  # inputs 1 and 2 of the front panel
    assert c1.dtype == np.float32 and len(c1) == len(c2)
    # about as many samples as the time at 2 MS/s; fewer on a loaded machine, where the simulator falls behind (it catches up later)
    assert 0.6 * 2e6 < len(c1) < (seconds + 0.2) * 2e6
    assert 0.30 < np.abs(c1[:100000]).max() < 0.34  # 316 mV peak

    # continuous: no gaps, so a clean spectral line (a gap would smear it)
    spectrum = np.abs(np.fft.rfft(np.asarray(c1[:1 << 18]) * np.hanning(1 << 18))) ** 2
    freq = np.fft.rfftfreq(1 << 18, 1 / 2e6)
    assert abs(freq[np.argmax(spectrum)] - 100e3) < 50
    assert 10 * np.log10(spectrum.max() / np.median(spectrum)) > 60
    f2 = np.fft.rfftfreq(1 << 18, 1 / 2e6)[np.argmax(np.abs(np.fft.rfft(np.asarray(c2[:1 << 18]) * np.hanning(1 << 18))))]
    assert abs(f2 - 200e3) < 50

    averaged, axis = np.load(rec.base / "osc_F0.npy"), np.load(rec.base / "osc_f.npy")
    assert len(averaged) == len(axis) == 4097 and abs(axis[np.argmax(averaged)] - 100e3) <= 500
    assert rec.header["final_state"]["osc"]["state"]["sample_rate"] == 2e6


def test_after_a_crash_the_npy_files_of_the_recording_are_repaired(tmp_path):
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    workspace.mkdir()
    (workspace / "devices.json").write_text(json.dumps({"devices": {"osc": {"driver": "simulated_oscilloscope"}}}))
    url = f"http://127.0.0.1:{free_port()}"
    first, log1 = launch(workspace, data, url)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            lab.osc.wait_ready(30)
            lab.start_recording("crash")
            time.sleep(1.5)
        first.kill()  # the writers never get to finish their files
        first.wait()
    finally:
        log1.close()
    raw = data / "recordings" / "crash" / "osc_C0.npy"
    assert np.load(raw).shape == (0,)  # the header still says: nothing

    second, log2 = launch(workspace, data, f"http://127.0.0.1:{free_port()}")
    try:
        repaired = np.load(raw)
        assert len(repaired) > 1_000_000 and repaired.dtype == np.float32
        assert laborchestra.load_recording(data / "recordings" / "crash").interrupted
    finally:
        second.terminate()
        second.wait(20)
        log2.close()


def test_a_picoscope_without_the_sdk_says_what_to_install(tmp_path_factory):
    """No hardware in CI: both drivers must load, and without the PicoSDK (or a unit) the device reports why instead of crashing."""
    build_server()
    workspace, data = tmp_path_factory.mktemp("workspace"), tmp_path_factory.mktemp("data")
    (workspace / "devices.json").write_text(json.dumps({"devices": {"any": {"driver": "picoscope"}}}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            drivers = {d["driver"] for d in lab.list_drivers()}
            assert "picoscope" in drivers and not {n for n in drivers if n.startswith("picoscope_") and n[10].isdigit()}  # one driver for every series
            for device in (lab.any,):
                wait_for(lambda: device.status == "error" and device.error, 30, "error of a missing unit")
            assert "PicoSDK" in lab.any.error or "No PicoScope" in lab.any.error
    finally:
        print(stop_server(process, log, workspace, url))


def test_the_oscilloscope_fits_its_profile_and_names_the_units_of_its_fields(lab):
    from laborchestra.profiles import FrequencyGenerator, Oscilloscope, check_schema

    schema = lab.osc.schema
    # an oscilloscope with a signal generator: two profiles, the second one with its state under "generator" (both have "channels")
    assert sorted(schema["profiles"], key=lambda p: p["name"]) == [{"name": "frequency_generator", "version": 1, "at": "generator"}, {"name": "oscilloscope", "version": 1}]
    assert schema["units"] == {"sample_rate": "Hz", "fft_averaging_duration": "ms", "fft_resolution_bandwidth": "Hz", "channels.*.range": "mV", "ranges.*": "mV",
                               "generator.channels.*.frequency": "Hz", "generator.channels.*.power": "dBm",
                               **{f"generator.channels.*.{k}": u for k, u in (("frequency_min", "Hz"), ("frequency_max", "Hz"), ("power_min", "dBm"), ("power_max", "dBm"))}}
    problems = check_schema(Oscilloscope, schema, lab.osc.state)
    assert not problems, "\n".join(problems)  # every action of the profile, with its parameters, and the typed state
    problems = check_schema(FrequencyGenerator.at("generator"), schema, lab.osc.state)
    assert not problems, "\n".join(problems)
    # the host names the channels, the driver does not: a default, or what the option channel_names says (a list, or a list per path)
    assert [c["name"] for c in lab.osc.state["channels"]] == ["channel_0", "channel_1", "channel_2", "channel_3"] and lab.osc.state["generator"]["channels"][0]["name"] == "generator_0"
    assert [c["label"] for c in lab.osc.state["channels"]] == ["Channel 0", "Channel 1", "Channel 2", "Channel 3"] and lab.osc.state["generator"]["channels"][0]["label"] == "Generator 0"
    lab.named.wait_ready(30)
    assert [c["label"] for c in lab.named.state["channels"]][:3] == ["Probe A", "Probe B", "Channel 2"] and lab.named.state["generator"]["channels"][0]["label"] == "Test tone"
    assert [c["name"] for c in lab.named.state["channels"]][:3] == ["probe_a", "probe_b", "channel_2"] and lab.named.state["generator"]["channels"][0]["name"] == "test_tone"
    assert "channel_names" in [o["name"] for o in lab.osc.schema["config"]]  # offered as an option, nothing declared in the driver
    broken = {**schema, "actions": [a for a in schema["actions"] if a["name"] != "set_active"]}
    assert check_schema(Oscilloscope, broken) == ["the action set_active is missing"]
    without = {**schema, "actions": [a for a in schema["actions"] if a["name"] not in ("set_coupling", "set_range")]}
    assert check_schema(Oscilloscope, without) == []  # a scope without input settings (a camera's measurement) may leave them out


def peak(lab, settle=1.0):
    with lab._stream("osc", "display", NO_DECIMATION) as frames:
        frame_with(frames, lambda f: f.meta["mode"] == "fft" and f.meta["fft_length"] == 8192)
        time.sleep(settle)
        f, values = spectra(frame_with(frames, lambda f: True))
    return f[np.argmax(values[0])], values[0].max() - np.median(values[0])


def test_the_signal_generator_is_a_frequency_generator_next_to_the_oscilloscope(lab):
    osc = lab.osc
    try:
        osc.generator_0.set_frequency(150e3)
        assert osc.state["generator"]["channels"][0]["frequency"] == 150e3  # the state shows the effect when the action returns
        def moved():
            position, height = peak(lab, 0.2)
            return abs(position - 150e3) <= 500 and height > 40

        wait_for(moved, 20, "the tone to be at 150 kHz")  # the averaging shows the old tone for a while
        osc.generator_0.set_on(False)
        assert osc.state["generator"]["channels"][0]["is_on"] is False
        wait_for(lambda: peak(lab, 0.2)[1] < 20, 20, "only noise to be left")  # the averaging forgets the tone within seconds
    finally:
        osc.generator_0.set_frequency(100e3)
        osc.generator_0.set_on(True)
    assert osc.generator[0].state["name"] == "generator_0" and len(osc.generator) == 1  # a part: its channels, by index
    osc.generator.set_frequency(120e3)  # its one channel: no need to say which
    assert osc.generator.state["channels"][0]["frequency"] == 120e3
    osc.generator.set_frequency(100e3)
    with pytest.raises(IndexError, match="no channel 3"):  # counted in the generator's channels
        osc.generator[3]
    with pytest.raises(RemoteError, match="channel_3 is a channel of osc's channels, which generator.set_frequency does not address"):
        osc.channels[3].call("generator.set_frequency", 1e3)
    with pytest.raises(RemoteError, match="must be positive"):
        osc.generator_0.set_frequency(0)


def test_the_picoscope_driver_offers_a_generator_that_is_empty_for_a_unit_without_one(lab):
    names = lambda d: sorted(p["name"] for p in d["profiles"])
    d = lab.describe_driver("picoscope")  # the series is found when a unit is opened: the generator is declared
    assert names(d) == ["frequency_generator", "oscilloscope"] and {"generator.set_frequency", "generator.set_power", "generator.set_on"} <= {a["name"] for a in d["actions"]}
    assert {"generator.channels.*.frequency": "Hz", "generator.channels.*.power": "dBm"}.items() <= d["units"].items()


def test_the_settings_survive_a_restart_but_no_output_is_switched_on_by_one(tmp_path):
    build_server()
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    workspace.mkdir()
    (workspace / "devices.json").write_text(json.dumps({"devices": {"osc": {"driver": "simulated_oscilloscope"}}}))
    url = f"http://127.0.0.1:{free_port()}"

    def server_run(work):
        process, log = launch(workspace, data, url)
        try:
            with laborchestra.connect(url, PASSPHRASE) as lab:
                lab.osc.wait_ready(30)
                return work(lab)
        finally:
            stop_server(process, log, workspace, url)

    def change(lab):
        osc = lab.osc
        osc.channels[1].set_range(200)
        osc.channels[1].set_coupling("DC")
        osc.channels[3].set_active(True)
        osc.channels[0].set_active(False)
        osc.set_fft_length(4096)
        osc.set_fft_window_function("hann")
        osc.set_fft_averaging_duration(500)
        osc.set_sample_rate(5e6)
        osc.set_display_mode("time")
        osc.set_record_data(False)
        osc.generator_0.set_frequency(250e3)
        osc.generator_0.set_power(-10)
        osc.generator_0.set_on(False)  # the simulation's default is on: a restart goes back to it, it does not remember this
        osc.stop()
        return dict(osc.state)

    kept = ["display_mode", "record_data", "sample_rate", "fft_length", "fft_window_function", "fft_averaging_duration"]
    before = server_run(change)
    file = data / "settings" / "osc.json"
    assert file.is_file()

    def check(lab):
        wait_for(lambda: lab.osc.state["is_running"], 20, "started by itself again (auto_start), whatever it did before")
        state = lab.osc.state
        assert {k: state[k] for k in kept} == {k: before[k] for k in kept}
        settings = lambda channels: [(c["is_active"], c["range"], c["coupling"]) for c in channels]
        assert settings(state["channels"]) == settings(before["channels"])
        assert state["sample_rate"] == 5e6, "and acquires with them"
        generator = state["generator"]["channels"][0]
        assert (generator["frequency"], generator["power"]) == (250e3, -10)
        assert generator["is_on"] is True, "on or off is not saved"

    server_run(check)

    # a value in the file that cannot be applied is said so, and keeps nothing else from being restored
    saved = json.loads(file.read_text())
    assert saved["format"] == 1 and saved["source"] == "driver:simulated_oscilloscope"  # the file says what it was saved for
    saved["values"]["channels"][1]["range"] = -5
    saved["values"]["fft_window_function"] = "no such window"
    file.write_text(json.dumps(saved))

    def check_partial(lab):
        state = lab.osc.state
        assert state["fft_length"] == 4096 and state["channels"][1]["coupling"] == "DC"
        assert state["channels"][1]["range"] == 1000 and state["fft_window_function"] == "blackman"
        wait_for(lambda: any("were not restored" in entry["message"] and "range (" in entry["message"] for entry in lab.get_logs("device:osc")), 10, "the warning")

    server_run(check_partial)


def test_the_acquisition_is_not_started_without_a_channel(lab):
    lab.osc.stop()
    channels = [i for i, c in enumerate(lab.osc.state["channels"]) if c["is_active"]]
    for i in channels:
        lab.osc.channels[i].set_active(False)
    try:
        with pytest.raises(Exception, match="No channel is switched on"):
            lab.osc.start()
        assert lab.osc.state["is_running"] is False
    finally:
        for i in channels:
            lab.osc.channels[i].set_active(True)
        lab.osc.start()


def test_the_picoscope_driver_takes_the_channels_from_the_model_and_streams(tmp_path_factory):
    """The real PicoScope driver code on a fake unit: a model with two channels has two (the option says four), one with eight has eight."""
    build_server()
    workspace, data = tmp_path_factory.mktemp("workspace"), tmp_path_factory.mktemp("data")
    devices = {"four": {"driver": "picoscope_test_unit"}, "two": {"driver": "picoscope_test_unit", "config": {"serial": "MODEL-3204A"}},
               "eight": {"driver": "picoscope_test_unit", "config": {"serial": "MODEL-6824E", "auto_start": False}}}
    (workspace / "devices.json").write_text(json.dumps({"devices": devices}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            for name, channels in (("four", 4), ("two", 2), ("eight", 8)):
                getattr(lab, name).wait_ready(30)
                assert len(getattr(lab, name).state["channels"]) == channels, name
            # the ranges are the unit's (the fake 3406B lists them), else the series' table
            assert lab.four.state["ranges"] == [20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000]
            assert lab.two.state["ranges"] == [10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000, 50000]
            with pytest.raises(Exception, match="range 10 mV does not exist"):
                lab.four.channels[0].set_range(10)
            assert [c["value"] for c in lab.list_choices("picoscope_test_unit", "serial")] == ["MODEL-3406B", "MODEL-3204A", "MODEL-6824E"]
            two = lab.two
            two.channels[0].set_active(True)
            two.channels[1].set_active(True)
            two.start()
            wait_for(lambda: two.state["is_running"] and two.state["ffts_per_second"] > 0, 30, "the fake unit streams")
            two.channels[1].set_active(False)  # a change while running restarts the stream with the channels as they are
            time.sleep(1)
            wait_for(lambda: two.state["is_running"] and two.state["ffts_per_second"] > 0, 30, "the stream goes on after a channel change")
            with pytest.raises(Exception):
                two.channels[2].set_active(True)  # this unit has no third channel
            assert two.state["generator"]["channels"] == []  # the fake unit has no signal generator: the profile fits, there is nothing to offer
            assert len(two.generator) == 0  # the part is there, with no channel
            with pytest.raises(IndexError, match="no channel 0"):
                two.generator[0]
    finally:
        print(stop_server(process, log, workspace, url))
