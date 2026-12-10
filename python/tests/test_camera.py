"""The camera base and the simulated camera: frames, the image stream, the region, the exposure, the generic features."""

import json

import numpy as np
import pytest

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server, wait_for


@pytest.fixture(scope="module")
def cam_server(tmp_path_factory):
    build_server()
    workspace, data = tmp_path_factory.mktemp("workspace"), tmp_path_factory.mktemp("data")
    devices = {"cam": {"driver": "simulated_camera", "config": {"width": 320, "height": 240, "bit_depth": 12, "frame_rate": 200, "seed": 7}}}
    (workspace / "devices.json").write_text(json.dumps({"devices": devices}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url)
    try:
        yield url
    finally:
        print(stop_server(process, log, workspace, url))


@pytest.fixture()
def lab(cam_server):
    with laborchestra.connect(cam_server, PASSPHRASE) as lab:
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
