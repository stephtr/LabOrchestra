"""The camera base and the simulated camera: frames, the image stream, the region, the exposure, the generic features."""

import json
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
               "fast": {"driver": "simulated_camera", "config": {"width": 512, "height": 512, "bit_depth": 14, "frame_rate": 600, "max_frame_rate": 5000, "buffer_frames": 60}}}
    (workspace / "devices.json").write_text(json.dumps({"devices": devices}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url)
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
    assert (state["sensor_width"], state["sensor_height"], state["bit_depth"]) == (320, 240, 12) and not state["running"]
    lab.cam.start()
    wait_for(lambda: lab.cam.state["frames_acquired"] > 100, 10, "frames arrive")
    wait_for(lambda: 100 < lab.cam.state["frame_rate"] < 300, 10, "the measured rate is about the set one")
    assert lab.cam.state["frames_dropped"] == 0 and lab.cam.state["running"]
    lab.cam.stop()
    assert not lab.cam.state["running"]


def test_the_image_stream_scales_to_eight_bits_and_marks_saturation(lab):
    lab.cam.set_exposure(40.0)  # four times the reference: the bright parts saturate
    lab.cam.start()
    with lab.stream("cam", "image", {"max_width": 320, "max_height": 240, "levels": [0, 4095]}) as frames:
        frame = next_frame(frames)
    meta = frame.meta
    assert (meta["width"], meta["height"]) == (320, 240) and len(frame.data) == 320 * 240
    assert meta["min"] <= meta["mean"] <= meta["max"] <= 4095 and meta["sequence"] > 0
    with lab.stream("cam", "image", {"max_width": 320, "max_height": 240, "levels": [0, 100], "mark_saturated": True}) as frames:
        frame = next_frame(frames)
    data = np.frombuffer(frame.data, dtype=np.uint8)
    assert data.max() == 255 and (data == 255).sum() == frame.meta["saturated"]
    assert (data[data != 255] <= 254).all()


def test_the_region_and_the_binning_and_the_exact_depth(lab):
    lab.cam.start()
    with lab.stream("cam", "image", {"region": [10, 20, 100, 50], "max_width": 50, "max_height": 25}) as frames:
        frame = next_frame(frames)
    assert (frame.meta["width"], frame.meta["height"]) == (50, 25) and frame.meta["binning"] == 2
    with lab.stream("cam", "image", {"region": [10, 20, 100, 50], "depth": 16}) as frames:
        frame = next_frame(frames)
    pixels = np.frombuffer(frame.data, dtype="<u2").reshape(50, 100)
    assert (frame.meta["width"], frame.meta["height"]) == (100, 50) and pixels.max() <= 4095 and frame.meta["depth"] == 16


def test_exposure_and_the_readout_region(lab):
    lab.cam.set_exposure(5.0)
    assert lab.cam.state["exposure"] == 5.0
    with pytest.raises(laborchestra.RemoteError):
        lab.cam.set_exposure(1e9)
    lab.cam.start()
    lab.cam.set_roi(10, 20, 100, 60)  # stops, applies and starts again by itself
    roi = lab.cam.state["roi"]
    assert (roi["x"], roi["y"], roi["width"], roi["height"]) == (10, 20, 100, 60) and lab.cam.state["running"]
    with lab.stream("cam", "image", {"max_width": 100, "max_height": 60}) as frames:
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


def test_a_recording_has_every_frame_with_its_time_and_sum(cam_server, lab):
    lab.cam.set_exposure(10.0)
    lab.cam.start()
    wait_for(lambda: lab.cam.state["running"], 5)
    lab.start_recording("frames")
    wait_for(lambda: lab.cam.state["recording_frames"] > 150, 10, "frames are written")
    with pytest.raises(laborchestra.RemoteError):
        lab.cam.set_roi(0, 0, 100, 100)  # the frames of a recording have one size
    lab.stop_recording()
    wait_for(lambda: not lab.cam.state["recording"], 5, "the recording ends")
    state = lab.cam.state
    assert state["recording_dropped"] == 0 and state["recording_frames"] > 150
    rec = laborchestra.load_recording(cam_server[1] / "recordings" / "frames")
    frames, times, sums = rec.frames("cam"), rec.frame_times("cam"), rec.frame_sums("cam")
    assert frames.dtype == np.uint16 and frames.shape == (len(times), 240, 320) and len(sums) == len(times) == state["recording_frames"]
    assert (np.diff(times) > 0).all() and times[0] >= 0 and times[-1] < 30
    assert 100 < len(times) / (times[-1] - times[0]) < 300  # about the set 200 frames a second
    assert (frames[:20].sum(axis=(1, 2), dtype=np.int64) == sums[:20]).all()
    assert frames.max() <= 4095 and frames.max() > 100


def test_a_fast_recording_keeps_count_of_what_it_could_not_write(cam_server):
    """About 300 MB/s of frames into a small buffer: whatever the disk does, every frame is either in the file or counted, and nothing stalls."""
    with laborchestra.connect(cam_server[0], PASSPHRASE) as lab:
        lab.fast.wait_ready(30)
        lab.fast.start()
        wait_for(lambda: lab.fast.state["frames_acquired"] > 50, 10)
        lab.start_recording("fast")
        before = lab.fast.state["frames_acquired"]
        time.sleep(2.0)
        lab.stop_recording()
        wait_for(lambda: not lab.fast.state["recording"], 10, "the recording ends")
        state = lab.fast.state
        acquired = state["frames_acquired"] - before
        lab.fast.stop()
    rec = laborchestra.load_recording(cam_server[1] / "recordings" / "fast")
    frames, times = rec.frames("fast"), rec.frame_times("fast")
    assert len(frames) == len(times) == state["recording_frames"] > 300
    assert state["recording_frames"] + state["recording_dropped"] >= acquired - 30  # the counters are read a little apart
    assert state["frames_dropped"] == 0 or state["buffer_usage"] <= 1
    assert (np.diff(times) > 0).all()
    assert frames.max() <= 16383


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
        frames, times, sums = rec.frames("cam"), rec.frame_times("cam"), rec.frame_sums("cam")
        assert len(frames) == len(times) == len(sums) >= 50 and frames.shape[1:] == (48, 64)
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
        with lab.stream(name, "image", {"view": mode, "depth": 16}) as frames:
            frame = next_frame(frames, lambda f: f.meta["view"] == mode)
        device.stop()
        lab.stop_recording()
        wait_for(lambda: not device.state["recording"], 10)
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
    with lab.stream("cam", "image", {"view": "reference", "depth": 16}) as frames:
        reference = np.frombuffer(next_frame(frames).data, dtype="<u2")
    assert 100 < reference.mean() < 4095
    lab.cam.set_processing("referenced", 5)
    with lab.stream("cam", "image", {"view": "referenced", "depth": 16}) as frames:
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


def test_the_camera_fits_its_profile(lab):
    assert any(p["name"] == "camera" for p in lab.cam.schema["profiles"])
    problems = [e for e in lab.cam.logs() if e["level"] == "ERROR"]
    assert not problems, problems
