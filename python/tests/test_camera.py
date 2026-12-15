"""The camera base and the simulated camera: frames, the image stream, the region, the exposure, the generic features."""

import json
import os
import time

import numpy as np
import pytest

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server, wait_for


@pytest.fixture(scope="module")
def cam_server(tmp_path_factory):
    build_server()
    workspace, data = tmp_path_factory.mktemp("workspace"), tmp_path_factory.mktemp("data")
    devices = {"cam": {"driver": "simulated_camera", "config": {"width": 320, "height": 240, "bit_depth": 12, "frame_rate": 200, "seed": 7}},
               "proc_avg": {"driver": "simulated_camera", "config": {"width": 64, "height": 48, "frame_rate": 100, "seed": 3}},
               "proc_diff": {"driver": "simulated_camera", "config": {"width": 64, "height": 48, "frame_rate": 100, "seed": 4}},
               "proc_norm": {"driver": "simulated_camera", "config": {"width": 64, "height": 48, "frame_rate": 100, "seed": 5}},
               "huge": {"driver": "simulated_camera", "config": {"width": 4096, "height": 4096, "buffer_frames": 4}},
               "fast": {"driver": "simulated_camera", "config": {"width": 512, "height": 512, "bit_depth": 14, "frame_rate": 600, "max_frame_rate": 5000, "buffer_frames": 60}},
               "lossy": {"driver": "simulated_camera", "config": {"width": 64, "height": 48, "frame_rate": 200, "lose_every": 10}}}
    (workspace / "devices.json").write_text(json.dumps({"devices": devices}))
    # where vendors register their producers: one folder with a .cti file in it (not a real producer: only the list is tested with it)
    producers = tmp_path_factory.mktemp("producers")
    (producers / "vendor_gige.cti").write_bytes(b"not a library")
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url, env={"GENICAM_GENTL64_PATH": str(producers), "GENICAM_GENTL32_PATH": str(producers)})
    try:
        yield url, data
    finally:
        print(stop_server(process, log, workspace, url))


@pytest.fixture()
def lab(cam_server):
    with laborchestra.connect(cam_server[0], PASSPHRASE) as lab:
        lab.cam.wait_ready(30)
        yield lab
        try:
            lab.cam.stop()
        except Exception:
            pass


def next_frame(frames, test=lambda f: True, tries=200):
    for _ in range(tries):
        frame = frames.next(5)
        if test(frame):
            return frame
    raise AssertionError("no matching frame")


def test_the_camera_runs_and_counts_its_frames(lab):
    state = lab.cam.state
    assert (state["sensor_width"], state["sensor_height"], state["bit_depth"]) == (320, 240, 12) and not state["is_running"]
    lab.cam.start()
    wait_for(lambda: lab.cam.state["frames_acquired"] > 100, 10, "frames arrive")
    wait_for(lambda: 100 < lab.cam.state["frame_rate"] < 300, 10, "the measured rate is about the set one")
    assert lab.cam.state["frames_dropped"] == 0 and lab.cam.state["is_running"]
    lab.cam.stop()
    assert not lab.cam.state["is_running"]


def test_the_image_stream_scales_to_eight_bits_and_marks_saturation(lab):
    lab.cam.set_exposure(40.0)  # four times the reference: the bright parts saturate
    lab.cam.start()
    with lab._stream("cam", "image", {"max_width": 320, "max_height": 240, "levels": [0, 4095]}) as frames:
        frame = next_frame(frames)
    meta = frame.meta
    assert (meta["width"], meta["height"]) == (320, 240) and len(frame.data) == 320 * 240
    assert meta["min"] <= meta["mean"] <= meta["max"] <= 4095 and meta["sequence"] > 0
    assert (meta["dtype"], meta["shape"]) == ("|u1", [240, 320]) and frame.array.shape == (240, 320)
    assert meta["frame_rate"] >= 0 and meta["camera_clock"] is False and meta["timestamp"] > 0 and "running" not in meta
    with lab._stream("cam", "image", {"max_width": 320, "max_height": 240, "levels": [0, 100], "mark_saturated": True}) as frames:
        frame = next_frame(frames)
    data = np.frombuffer(frame.data, dtype=np.uint8)
    assert data.max() == 255 and (data == 255).sum() == frame.meta["saturated"]
    assert (data[data != 255] <= 254).all()
    # shown smaller than the image (binned): a bin that holds a saturated pixel stays marked, though the mean of the bin is not saturated
    with lab._stream("cam", "image", {"max_width": 80, "max_height": 60, "levels": [0, 4095], "mark_saturated": True}) as frames:
        frame = next_frame(frames)
    data = np.frombuffer(frame.data, dtype=np.uint8)
    assert frame.meta["binning"] == 4 and frame.meta["saturated"] > 0
    assert 0 < (data == 255).sum() <= frame.meta["saturated"]


def test_the_region_and_the_binning_and_the_exact_depth(lab):
    lab.cam.start()
    region = {"x": 10, "y": 20, "width": 100, "height": 50}  # the shape of the state's roi
    with lab._stream("cam", "image", {"region": region, "max_width": 50, "max_height": 25}) as frames:
        frame = next_frame(frames)
    assert (frame.meta["width"], frame.meta["height"]) == (50, 25) and frame.meta["binning"] == 2 and frame.meta["region"] == region
    with lab._stream("cam", "image", {"region": region, "depth": 16}) as frames:
        frame = next_frame(frames)
    pixels = frame.array  # uint16 of shape (height, width), from the meta
    assert pixels.dtype == np.uint16 and pixels.shape == (50, 100) and pixels.max() <= 4095 and frame.meta["depth"] == 16


def test_exposure_and_the_readout_region(lab):
    lab.cam.set_exposure(5.0)
    assert lab.cam.state["exposure"] == 5.0
    with pytest.raises(laborchestra.RemoteError):
        lab.cam.set_exposure(1e9)
    lab.cam.start()
    lab.cam.set_roi(10, 20, 100, 60)  # stops, applies and starts again by itself
    roi = lab.cam.state["roi"]
    assert (roi["x"], roi["y"], roi["width"], roi["height"]) == (10, 20, 100, 60) and lab.cam.state["is_running"]
    with lab._stream("cam", "image", {"max_width": 100, "max_height": 60}) as frames:
        frame = next_frame(frames, lambda f: f.meta["width"] == 100)
    assert frame.meta["height"] == 60
    lab.cam.set_roi(0, 0, 320, 240)


def test_the_generic_features(lab):
    names = {f["name"]: f for f in lab.cam.list_features()}
    assert {"ExposureTime", "Gain", "Width", "Height"} <= set(names)
    assert names["ExposureTime"]["type"] == "float" and names["Gain"]["access"] == "rw"
    lab.cam.set_feature("Gain", 2.0)
    assert lab.cam.get_feature("Gain")["value"] == 2.0
    with pytest.raises(laborchestra.RemoteError):
        lab.cam.get_feature("NoSuchThing")


def test_a_recording_has_every_frame_and_their_times_follow_from_the_frame_rate(cam_server, lab):
    lab.cam.set_exposure(4.0)
    lab.cam.start()
    wait_for(lambda: lab.cam.state["is_running"], 5)
    lab.start_recording("frames")
    wait_for(lambda: lab.cam.state["recording_frames"] > 150, 10, "frames are written")
    with pytest.raises(laborchestra.RemoteError):
        lab.cam.set_roi(0, 0, 100, 100)  # the frames of a recording have one size
    lab.stop_recording()
    wait_for(lambda: not lab.cam.state["is_recording"], 5, "the recording ends")
    state = lab.cam.state
    assert state["recording_dropped"] == 0 and state["recording_frames"] > 150
    assert 120 < state["recording_frame_rate"] < 250  # measured: about the set 200 frames a second (fewer on a busy machine)
    folder = cam_server[1] / "recordings" / "frames"
    assert sorted(p.name for p in folder.iterdir() if p.name.startswith("cam")) == ["cam.npy"]  # no times (no clock of its own), no sums
    rec = laborchestra.load_recording(folder)
    frames, times = rec.frames("cam"), rec.frame_times("cam")
    assert frames.dtype == np.uint16 and frames.shape == (len(times), 240, 320) and len(times) == state["recording_frames"]
    assert rec.frame_rate("cam") == 200 and np.allclose(times, np.arange(len(times)) / 200)  # like the samples of an oscilloscope
    assert frames.max() <= 4095 and frames.max() > 100


def test_a_camera_with_a_clock_of_its_own_records_the_times_and_a_free_running_one_its_mean_rate(tmp_path):
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    workspace.mkdir()
    devices = {"clocked": {"driver": "simulated_camera", "config": {"width": 64, "height": 48, "frame_rate": 100, "camera_clock": True}},
               "free": {"driver": "simulated_camera", "config": {"width": 64, "height": 48, "frame_rate": 0}}}
    (workspace / "devices.json").write_text(json.dumps({"devices": devices}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            lab.clocked.wait_ready(30)
            lab.free.wait_ready(30)
            lab.free.set_exposure(5.0)  # free running: one frame per exposure, about 200 a second
            lab.clocked.start()
            lab.free.start()
            wait_for(lambda: lab.clocked.state["is_running"] and lab.free.state["is_running"], 5)
            time.sleep(0.3)
            lab.start_recording("clocks")
            wait_for(lambda: lab.clocked.state["recording_frames"] > 100 and lab.free.state["recording_frames"] > 100, 10)
            lab.stop_recording()
            wait_for(lambda: not lab.clocked.state["is_recording"] and not lab.free.state["is_recording"], 5)
            free_rate = lab.free.state["recording_frame_rate"]
    finally:
        stop_server(process, log, workspace, url)
    rec = laborchestra.load_recording(data / "recordings" / "clocks")
    assert (rec.base / "clocked_t.npy").exists() and not (rec.base / "free_t.npy").exists()
    times = rec.frame_times("clocked")
    assert len(times) == len(rec.frames("clocked")) and times[0] >= -0.02  # the frame taken before the start, plus timer jitter (Windows)
    assert np.allclose(np.diff(times), 0.01, atol=1e-6)  # the camera's clock: exactly on schedule, no jitter of the arrival
    assert 100 < free_rate < 260 and rec.frame_rate("free") == free_rate  # about 200 (fewer on a busy machine)
    assert np.allclose(rec.frame_times("free"), np.arange(len(rec.frames("free"))) / free_rate)


def test_a_fast_recording_keeps_count_of_what_it_could_not_write(cam_server):
    """About 300 MB/s of frames into a small buffer: whatever the disk does, every frame is either in the file or counted, and nothing stalls."""
    with laborchestra.connect(cam_server[0], PASSPHRASE) as lab:
        lab.fast.wait_ready(30)
        lab.fast.start()
        wait_for(lambda: lab.fast.state["frames_acquired"] > 50, 10)
        lab.start_recording("fast")
        # the state has the count of four times a second: a count taken after the one that was there when the recording ran, so every frame after it is owed to the file
        wait_for(lambda: lab.fast.state["is_recording"], 10, "the recording runs")
        stale = lab.fast.state["frames_acquired"]
        before = wait_for(lambda: (count := lab.fast.state["frames_acquired"]) > stale and count, 10, "a count taken during the recording")
        time.sleep(2.0)
        acquired = lab.fast.state["frames_acquired"] - before  # up to a count before the stop (frames that arrive later are not owed to the file)
        lab.stop_recording()
        wait_for(lambda: not lab.fast.state["is_recording"], 10, "the recording ends")
        state = lab.fast.state
        lab.fast.stop()
    rec = laborchestra.load_recording(cam_server[1] / "recordings" / "fast")
    frames, times = rec.frames("fast"), rec.frame_times("fast")
    assert len(frames) == len(times) == state["recording_frames"] > 300
    assert state["recording_frames"] + state["recording_dropped"] >= acquired - 2  # a frame may be counted while the recording starts
    assert state["frames_dropped"] == 0 or state["buffer_usage"] <= 1
    assert (np.diff(times) > 0).all()
    assert frames.max() <= 16383


def test_lost_frames_leave_a_gap_in_the_numbers_and_are_reported_and_the_stages_show_how_they_keep_up(cam_server):
    """A camera that loses every tenth frame: no frame carries such a number (consumers see the gap), the loss is counted and logged once with its cause,
    and a recording is a stage of the pipeline with its share of the buffer."""
    with laborchestra.connect(cam_server[0], PASSPHRASE) as lab:
        lab.lossy.wait_ready(30)
        lab.lossy.start()
        try:
            with lab._stream("lossy", "image", {"max_width": 64, "max_height": 48}) as frames:
                sequences = {frames.next(5).meta["sequence"] for _ in range(40)}
            assert len(sequences) > 10 and all(s % 10 for s in sequences)
            wait_for(lambda: lab.lossy.state["frames_dropped"] >= 10, 10, "the losses are counted")
            state = lab.lossy.state
            assert abs(state["frames_dropped"] * 9 - state["frames_acquired"]) < 30 and 0 <= state["buffer_peak"] <= 1 and state["pipeline"] == []
            assert state["frames_lost_by_camera"] == state["frames_dropped"]  # none found the buffer full
            warnings = [e["message"] for e in lab.lossy.get_logs(level="WARNING") if "frames lost" in e["message"]]
            assert len(warnings) == 1 and "camera reports" in warnings[0]  # once, not for every frame
            lab.start_recording("lossy")
            wait_for(lambda: lab.lossy.state["pipeline"], 10, "the recording is a stage")
            stage = lab.lossy.state["pipeline"][0]
            assert stage["name"] == "recording" and stage["limit"] == 192 and stage["skipped"] == 0 and 0 <= stage["usage"] <= stage["peak"] + 0.01 <= 1.01
            lab.stop_recording()
            wait_for(lambda: lab.lossy.state["pipeline"] == [], 10, "the recording's stage is gone")
        finally:
            lab.lossy.stop()


def test_after_a_crash_the_frame_files_are_repaired(tmp_path):
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    workspace.mkdir()
    (workspace / "devices.json").write_text(json.dumps({"devices": {"cam": {"driver": "simulated_camera", "config": {"width": 64, "height": 48, "frame_rate": 200}}}}))
    url = f"http://127.0.0.1:{free_port()}"
    first, log1 = launch(workspace, data, url)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            lab.cam.wait_ready(30)
            lab.cam.start()
            lab.start_recording("crash")
            wait_for(lambda: lab.cam.state["recording_frames"] > 100, 10)
        first.kill()
        first.wait()
    finally:
        log1.close()
    assert np.load(data / "recordings" / "crash" / "cam.npy").shape == (0, 48, 64)  # the header still says: nothing
    second, log2 = launch(workspace, data, f"http://127.0.0.1:{free_port()}")
    try:
        rec = laborchestra.load_recording(data / "recordings" / "crash")
        assert rec.interrupted
        frames, times = rec.frames("cam"), rec.frame_times("cam")  # 200 a second, set: no end needed for the times
        assert len(frames) == len(times) >= 50 and frames.shape[1:] == (48, 64) and times[1] == 1 / 200
    finally:
        second.terminate()
        second.wait(20)
        log2.close()


def window_result(name, mode, n, normalize, cam_server):
    """Runs a camera from its first frame with a recording and the processing stage, and returns the stage's image, the frame it
    ends with and every frame that was recorded."""
    with laborchestra.connect(cam_server[0], PASSPHRASE) as lab:
        device = getattr(lab, name)
        device.wait_ready(30)
        lab.start_recording(name)
        device.set_processing(mode, n, normalize)
        device.start()
        wait_for(lambda: device.state["frames_acquired"] > 4 * n + 10, 20)
        time.sleep(0.3)
        with lab._stream(name, "image", {"view": mode, "depth": 16}) as frames:
            frame = next_frame(frames, lambda f: f.meta["view"] == mode)
        device.stop()
        lab.stop_recording()
        wait_for(lambda: not device.state["is_recording"], 10)
        state = device.state
    rec = laborchestra.load_recording(cam_server[1] / "recordings" / name)
    return frame, state, rec.frames(name).astype(np.int64)


def normalised(frames, factor_from_first=True):
    sums = frames.sum(axis=(1, 2))
    factors = ((sums[0] << 14) + sums // 2) // sums
    return np.minimum(65535, (frames * factors[:, None, None] + 8192) >> 14)


def test_the_average_is_exactly_the_mean_of_the_newest_frames(cam_server):
    n = 5
    frame, state, frames = window_result("proc_avg", "average", n, False, cam_server)
    assert state["processing"]["skipped"] == 0 and state["frames_dropped"] == 0
    s = frame.meta["sequence"]
    expected = (frames[s - n:s].sum(axis=0) + n // 2) // n
    got = np.frombuffer(frame.data, dtype="<u2").reshape(48, 64)
    assert (got == expected).all()


@pytest.mark.parametrize("name, normalize", [("proc_diff", False), ("proc_norm", True)])
def test_the_differential_image_is_exact(cam_server, name, normalize):
    n = 4
    frame, state, frames = window_result(name, "differential", n, normalize, cam_server)
    assert state["processing"]["skipped"] == 0 and state["frames_dropped"] == 0
    s = frame.meta["sequence"]
    used = normalised(frames) if normalize else frames
    acc = used[s - n:s].sum(axis=0) - used[s - 2 * n:s - n].sum(axis=0)
    expected = np.clip(32768 + np.floor_divide(acc * 16 + n // 2, n), 0, 65535)
    got = np.frombuffer(frame.data, dtype="<u2").reshape(48, 64)
    assert (got == expected).all()
    assert frame.meta["offset"] == 32768 and frame.meta["scale"] == 16


def test_a_reference_and_the_contrast_against_it(lab):
    lab.cam.set_exposure(10.0)
    lab.cam.start()
    with pytest.raises(laborchestra.RemoteError):
        lab.cam.set_processing("referenced", 5)  # no reference yet
    lab.cam.take_reference(20)
    assert lab.cam.state["has_reference"]
    with lab._stream("cam", "image", {"view": "reference", "depth": 16}) as frames:
        reference = np.frombuffer(next_frame(frames).data, dtype="<u2")
    assert 100 < reference.mean() < 4095
    # a page that looks at the reference and back at the live picture: the reference is numbered like its frames (a number a browser reads back
    # exactly), and the flow control starts again with new parameters, so the picture goes on (it used to stop after a window of frames)
    with lab._stream("cam", "image", {"max_width": 64, "max_height": 48}, window=2) as frames:
        before = next_frame(frames).meta["sequence"]
        frames.update({"view": "reference", "max_width": 64, "max_height": 48})
        shown = next_frame(frames, lambda f: f.meta["view"] == "reference")
        assert shown.meta["sequence"] < 2**53 and "timestamp" in shown.meta and "frame_rate" in shown.meta
        frames.update({"max_width": 64, "max_height": 48})
        live = [next_frame(frames, lambda f: f.meta["view"] == "raw") for _ in range(10)]
    assert live[-1].meta["sequence"] > live[0].meta["sequence"] > before
    lab.cam.set_processing("referenced", 5)
    with lab._stream("cam", "image", {"view": "referenced", "depth": 16}) as frames:
        contrast = np.frombuffer(next_frame(frames, lambda f: f.meta["view"] == "referenced").data, dtype="<u2").astype(float)
    assert abs(np.median(contrast) - 32768) < 400  # the scene hardly changes: the contrast is about zero (16384 steps are 1.0)
    lab.cam.clear_reference()
    assert not lab.cam.state["has_reference"] and lab.cam.state["processing"]["mode"] == "differential"
    with pytest.raises(laborchestra.RemoteError):
        lab.cam.set_processing("differential", 100000)  # more than 32768 frames


def test_a_window_that_does_not_fit_is_refused_with_the_numbers(cam_server):
    with laborchestra.connect(cam_server[0], PASSPHRASE) as lab:
        lab.huge.wait_ready(30)
        with pytest.raises(laborchestra.RemoteError, match=r"32768 frames of 4096 x 4096 pixels needs [\d]+ MB; at most [\d]+ MB"):
            lab.huge.set_processing("average", 32768)  # about a terabyte
        assert lab.huge.state["processing"]["mode"] == "none"


def test_a_frame_too_large_for_one_call_is_refused_and_a_part_is_not(cam_server):
    # a message carries at most 16 MiB: the whole 32 MB frame is refused with the numbers instead of ending the connection
    with laborchestra.connect(cam_server[0], PASSPHRASE) as lab:
        lab.huge.wait_ready(30)
        lab.huge.start()
        try:
            wait_for(lambda: lab.huge.state["frames_acquired"] > 0, 20, "a frame")
            with pytest.raises(laborchestra.RemoteError, match="4096 x 4096 pixels are 33.6 MB.*ask for a part"):
                lab.huge.get_image()
            assert lab.huge.get_image(0, 0, 4096, 1024).shape == (1024, 4096)
        finally:
            lab.huge.stop()


def test_the_camera_fits_its_profile(lab):
    assert any(p["name"] == "camera" for p in lab.cam.schema["profiles"])
    problems = [e for e in lab.cam.get_logs() if e["level"] == "ERROR"]
    assert not problems, problems


@pytest.fixture(scope="module")
def gen_server(tmp_path_factory):
    build_server()
    workspace, data = tmp_path_factory.mktemp("workspace"), tmp_path_factory.mktemp("data")
    devices = {
        "gen": {"driver": "genicam_test_unit", "config": {"width": 320, "height": 240, "frame_rate": 100}},
        "gen_flir": {"driver": "genicam_test_unit", "config": {"width": 32, "height": 16, "frame_rate": 100, "flir_names": True}},
        "gen_lossy": {"driver": "genicam_test_unit", "config": {"width": 32, "height": 16, "frame_rate": 200, "lose_every": 7}},
        "gen_skipping": {"driver": "genicam_test_unit", "config": {"width": 32, "height": 16, "frame_rate": 200, "skip_every": 9}},
        "gen_half": {"driver": "genicam_test_unit", "config": {"width": 32, "height": 16, "frame_rate": 200, "skip_every": 2}},
        "gen_jitter": {"driver": "genicam_test_unit", "config": {"width": 32, "height": 16, "frame_rate": 200, "jitter_every": 5}},
        "nocti": {"driver": "genicam_camera", "config": {"producer": str(workspace / "missing.cti")}},
    }
    (workspace / "devices.json").write_text(json.dumps({"devices": devices}))
    # where vendors register their producers: one folder with a .cti file in it (not a real producer: only the list is tested with it)
    producers = tmp_path_factory.mktemp("producers")
    (producers / "vendor_gige.cti").write_bytes(b"not a library")
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url, env={"GENICAM_GENTL64_PATH": str(producers), "GENICAM_GENTL32_PATH": str(producers)})
    try:
        yield url
    finally:
        print(stop_server(process, log, workspace, url))


@pytest.fixture()
def gen(gen_server):
    with laborchestra.connect(gen_server, PASSPHRASE) as lab:
        lab.gen.wait_ready(30)
        yield lab
        try:
            lab.gen.stop()
        except Exception:
            pass


def test_a_camera_with_a_genicam_description_is_read_through_its_features(gen):
    state = gen.gen.state
    assert (state["sensor_width"], state["sensor_height"], state["bit_depth"]) == (320, 240, 12)  # the camera's own format is kept: one the driver reads
    assert state["exposure"] == 10.0 and (state["exposure_min"], state["exposure_max"]) == (0.01, 1000.0)
    features = {f["name"]: f for f in gen.gen.list_features()}
    assert {"DeviceModelName", "Width", "Height", "OffsetX", "PixelFormat", "ExposureTime", "Gain", "AcquisitionStart", "PayloadSize"} <= set(features)
    assert features["DeviceModelName"]["value"] == "Fake GenICam 320x240" and features["DeviceModelName"]["access"] == "r"
    assert features["PixelFormat"]["type"] == "enum" and features["PixelFormat"]["choices"] == ["Mono8", "Mono12", "Mono16"]
    assert features["PixelFormat"]["value"] == "Mono12"
    assert features["ExposureTime"]["unit"] == "us" and features["ExposureTime"]["value"] == 10000.0
    assert features["Width"]["increment"] == 12 and features["Width"]["min"] == 20 and features["Width"]["max"] == 320 and features["Width"]["category"] == "ImageFormatControl"
    assert features["AcquisitionStart"]["type"] == "command" and features["PayloadSize"]["value"] == 320 * 240 * 2


def test_features_are_checked_and_set_through_the_description(gen):
    gen.gen.set_feature("Tint", 3.0)  # its limit is a formula with a variable that is not declared (as in a Baumer description): no limit, not a refusal
    assert gen.gen.get_feature("Tint")["value"] == 3.0
    gen.gen.set_feature("Hue", 3.0)  # its limit uses a named sub-expression (<Expression Name="DOUBLE">): 2 * 1000 + 1
    with pytest.raises(laborchestra.RemoteError, match="between 0 and 2001"):
        gen.gen.set_feature("Hue", 2002.0)
    gen.gen.set_feature("Gain", 6.0)
    assert gen.gen.get_feature("Gain")["value"] == 6.0
    with pytest.raises(laborchestra.RemoteError, match="between"):
        gen.gen.set_feature("Gain", 99.0)
    with pytest.raises(laborchestra.RemoteError, match="20 plus a multiple of 12"):
        gen.gen.set_feature("Width", 101)
    with pytest.raises(laborchestra.RemoteError, match="one of"):
        gen.gen.set_feature("PixelFormat", "Mono13")
    gen.gen.set_feature("PixelFormat", "Mono16")  # the state follows a feature that changes the camera's settings
    assert gen.gen.state["bit_depth"] == 16
    gen.gen.set_feature("AcquisitionFrameRate", 50.0)
    assert gen.gen.state["frame_rate_target"] == 50.0
    gen.gen.set_feature("AcquisitionFrameRateEnable", False)
    assert gen.gen.state["frame_rate_target"] == 0
    gen.gen.set_frame_rate(100.0)
    gen.gen.set_feature("PixelFormat", "Mono12")
    assert gen.gen.state["bit_depth"] == 12
    with pytest.raises(laborchestra.RemoteError, match="cannot be changed"):
        gen.gen.set_feature("WidthMax", 10)
    gen.gen.set_exposure(5.0)  # milliseconds for LabOrchestra, microseconds for the camera: a converter node in between
    assert gen.gen.state["exposure"] == 5.0 and gen.gen.get_feature("ExposureTime")["value"] == 5000.0


def test_the_genicam_camera_streams_frames_and_takes_a_region(gen):
    gen.gen.start()
    wait_for(lambda: gen.gen.state["frames_acquired"] > 30, 10, "frames arrive")
    with pytest.raises(laborchestra.RemoteError, match="cannot be changed"):
        gen.gen.set_feature("Width", 100)  # the parameters are locked while it acquires
    pixels = gen.gen.get_image(0, 0, 64, 4)  # the newest frame's raw values, a part of it: a numpy array
    assert pixels.shape == (4, 64) and pixels.dtype == np.uint16 and pixels.flags.writeable
    with pytest.raises(laborchestra.RemoteError, match="does not fit"):
        gen.gen.get_image(0, 0, 100000, 4)
    step = (pixels[0, 1:].astype(int) - pixels[0, :-1]) % 4096
    assert (step == 8).all() and pixels.max() < 4096  # the test pattern: 8 per pixel along a row, 12 bits
    # the unit's steps are uneven: widths 20 + 12 k, horizontal offsets in 4s, heights 16 + 2 k; the region is snapped outward, so it holds the one asked for
    assert gen.gen.state["roi_limits"] == {"x_step": 4, "y_step": 2, "width_step": 12, "height_step": 2, "min_width": 20, "min_height": 16}
    gen.gen.set_roi(10, 20, 100, 60)
    roi = gen.gen.state["roi"]
    assert (roi["x"], roi["y"], roi["width"], roi["height"]) == (8, 20, 104, 60) and gen.gen.get_feature("Width")["value"] == 104
    wait_for(lambda: gen.gen.state["is_running"] and gen.gen.state["frames_acquired"] > 5, 10)
    with gen._stream("gen", "image", {"max_width": 104, "max_height": 60}) as frames:
        frame = next_frame(frames, lambda f: f.meta["width"] == 104)
    assert frame.meta["height"] == 60
    gen.gen.set_roi(310, 0, 50, 50)  # at the edge and narrower than the smallest width: the smallest width, moved back onto the sensor
    roi = gen.gen.state["roi"]
    assert (roi["x"], roi["y"], roi["width"], roi["height"]) == (300, 0, 20, 50)


def test_frames_a_genicam_camera_lost_on_the_way_are_counted_from_its_frame_numbers_and_timed_by_its_clock(gen_server):
    """The camera skips every seventh frame number (as when a GigE frame's packets go missing): the driver counts the gaps and the pipeline's numbers keep them.
    Its time stamps (ticks of 8 ns, no nanoseconds) time the frames: exactly one period per frame number, lost ones included, with no jitter of the arrival."""
    with laborchestra.connect(gen_server, PASSPHRASE) as lab:
        lab.gen_lossy.wait_ready(30)
        lab.gen_lossy.start()
        try:
            with lab._stream("gen_lossy", "image", {"max_width": 32, "max_height": 16}) as frames:
                metas = {m["sequence"]: m for m in (frames.next(5).meta for _ in range(40))}
            sequences = sorted(metas)
            assert len(sequences) > 10 and all(s % 7 for s in sequences)
            assert all(m["camera_clock"] for m in metas.values())
            first = metas[sequences[0]]
            assert all(abs((metas[s]["timestamp"] - first["timestamp"]) * 200 - (s - first["sequence"])) < 1e-6 for s in sequences)
            assert any("camera's clock" in e["message"] for e in lab.gen_lossy.get_logs(level="INFO"))
            wait_for(lambda: lab.gen_lossy.state["frames_dropped"] >= 5, 10, "the gaps are counted")
            state = lab.gen_lossy.state
            assert abs(state["frames_dropped"] * 6 - state["frames_acquired"]) < 20 and state["frames_lost_by_camera"] == state["frames_dropped"]
            warnings = [e["message"] for e in lab.gen_lossy.get_logs(level="WARNING")]
            assert any("camera reports" in m for m in warnings) and not any("clock shows" in m for m in warnings)  # the numbers' gaps are not counted twice
        finally:
            lab.gen_lossy.stop()


def test_frames_a_camera_skipped_before_numbering_them_are_found_in_its_clock(gen_server):
    """Every ninth frame is skipped before the camera numbers it (a full transmit buffer, or a producer that numbers what it delivers): the frame numbers
    run on without a gap, the camera's clock shows one period missing. They are counted as lost by the camera, and the numbers of the pipeline keep the gap."""
    with laborchestra.connect(gen_server, PASSPHRASE) as lab:
        lab.gen_skipping.wait_ready(30)
        lab.gen_skipping.start()
        try:
            wait_for(lambda: lab.gen_skipping.state["frames_lost_by_camera"] >= 10, 10, "the gaps in the clock are counted")
            state = lab.gen_skipping.state
            assert abs(state["frames_lost_by_camera"] * 8 - state["frames_acquired"]) < 24  # one in nine, apart from the first 8 intervals that teach the period
            with lab._stream("gen_skipping", "image", {"max_width": 32, "max_height": 16}) as frames:
                metas = [frames.next(5).meta for _ in range(30)]
            first = metas[0]
            assert all(abs((m["timestamp"] - first["timestamp"]) * 200 - (m["sequence"] - first["sequence"])) < 1e-6 for m in metas)
            assert any("clock shows frames missing" in e["message"] for e in lab.gen_skipping.get_logs(level="WARNING"))
        finally:
            lab.gen_skipping.stop()


def test_a_producer_that_does_not_exist_is_an_error_that_says_what_to_set(gen_server):
    with laborchestra.connect(gen_server, PASSPHRASE) as lab:
        wait_for(lambda: lab.nocti.status == "error" and "does not exist" in lab.nocti.error, 20, "the missing producer is reported")
        assert "set `producer` to the .cti file" in lab.nocti.error


def test_the_producers_are_offered_from_their_registered_folders_and_the_cameras_of_the_chosen_one(gen_server):
    with laborchestra.connect(gen_server, PASSPHRASE) as lab:
        producers = lab.list_choices("genicam_camera", "producer")
        assert [os.path.basename(c["value"]) for c in producers] == ["vendor_gige.cti"] and "vendor_gige" in producers[0]["label"]
        # the cameras depend on the producer: the dialog sends it along, and looks again when it changes
        device = next(o for o in lab.describe_driver("genicam_camera")["config"] if o["name"] == "device")
        assert device["choices"] and device["choices_depend_on"] == ["producer"]
        with pytest.raises(laborchestra.RemoteError, match="Choose the producer first"):
            lab.list_choices("genicam_camera", "device", {})
        with pytest.raises(laborchestra.RemoteError, match="does not exist"):
            lab.list_choices("genicam_camera", "device", {"producer": "/nowhere/x.cti"})
        with pytest.raises(laborchestra.RemoteError, match="could not be loaded"):
            lab.list_choices("genicam_camera", "device", {"producer": producers[0]["value"]})  # a file that is not a producer: said, not a crash


def test_a_fixed_frame_rate_and_free_running_are_two_settings_and_the_measured_rate_is_a_third(lab):
    state = lab.cam.state
    assert state["can_run_free"] and state["frame_rate_target"] == 200.0
    lab.cam.set_exposure(20.0)
    lab.cam.start()
    try:
        lab.cam.set_frame_rate(0)  # free: one frame per exposure, 50 Hz at 20 ms
        assert lab.cam.state["frame_rate_target"] == 0
        assert lab.cam.get_feature("AcquisitionFrameRateEnable")["value"] is False
        wait_for(lambda: 40 < lab.cam.state["frame_rate"] < 60, 10, "free running at about 1 / exposure")
        lab.cam.set_feature("AcquisitionFrameRateEnable", True)  # back to a fixed rate through the feature: the rate it ran at
        assert 40 < lab.cam.state["frame_rate_target"] < 60
        lab.cam.set_frame_rate(25.0)
        assert lab.cam.state["frame_rate_target"] == 25.0
        wait_for(lambda: 20 < lab.cam.state["frame_rate"] < 30, 10, "the fixed rate")
        with pytest.raises(laborchestra.RemoteError, match="positive"):
            lab.cam.set_frame_rate(-1)
    finally:
        lab.cam.stop()
        lab.cam.set_frame_rate(200.0)
        lab.cam.set_exposure(10.0)


def test_a_genicam_camera_runs_freely_with_acquisition_frame_rate_enable_off(gen):
    """Also under FLIR's name of the switch, AcquisitionFrameRateEnabled."""
    for camera, switch in ((gen.gen, "AcquisitionFrameRateEnable"), (gen.gen_flir, "AcquisitionFrameRateEnabled")):
        camera.wait_ready(30)
        assert camera.state["can_run_free"] and camera.state["frame_rate_target"] == 100.0
        camera.set_frame_rate(0)
        assert camera.state["frame_rate_target"] == 0 and camera.get_feature(switch)["value"] is False
        camera.set_frame_rate(40.0)
        assert camera.state["frame_rate_target"] == 40.0 and camera.get_feature(switch)["value"] is True
        camera.set_frame_rate(100.0)


def test_a_camera_that_delivers_fewer_frames_than_set_loses_them_and_jitter_of_its_clock_is_no_loss(gen_server):
    """Against the rate set, not the intervals alone: a camera that delivers every other frame (as when its link carries half) loses half of them, which the
    intervals by themselves (always two periods) would never show; time stamps 0.35 periods early and late in turn are no loss (two intervals of 1.7 and
    0.65 periods), since each frame is judged by the slot it falls in."""
    with laborchestra.connect(gen_server, PASSPHRASE) as lab:
        for camera in (lab.gen_half, lab.gen_jitter):
            camera.wait_ready(30)
            camera.start()
        try:
            wait_for(lambda: lab.gen_half.state["frames_acquired"] > 200 and lab.gen_jitter.state["frames_acquired"] > 400, 10, "frames arrive")
            half, jitter = lab.gen_half.state, lab.gen_jitter.state
            assert abs(half["frames_lost_by_camera"] - half["frames_acquired"]) < 30  # one lost for every one delivered, apart from the first 8 intervals
            assert any("against the rate set, 200 Hz" in e["message"] for e in lab.gen_half.get_logs(level="WARNING"))
            assert jitter["frames_lost_by_camera"] == 0 and jitter["frames_dropped"] == 0
        finally:
            lab.gen_half.stop()
            lab.gen_jitter.stop()
