"""The particle tracker: an oscilloscope of values measured on a camera's frames (CameraScopeBase in the SDK). Starting it starts the camera, a gap
in the camera's frames is a NaN in its recording, too many lost frames stop it, and its sample rate is the camera's frame rate (also the rate a
free-running camera says it reaches)."""

import json
import time

import numpy as np
import pytest

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server, wait_for

# one bright spot that goes round (simulated camera, 12 bit): the background is at most 40 % of the range, the spot adds about a quarter
TRACK = {"threshold": 1750, "min_area": 5, "max_area": 2000}


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    build_server()
    workspace, data = tmp_path_factory.mktemp("workspace"), tmp_path_factory.mktemp("data")
    camera = {"width": 128, "height": 96, "bit_depth": 12, "frame_rate": 200, "spots": 1, "seed": 3}
    devices = {
        "pcam": {"driver": "simulated_camera", "config": {**camera, "lose_every": 250}},  # 0.4 %: gaps, not a stop
        "tracker": {"driver": "particle_tracker", "config": {"camera": "pcam", **TRACK}},
        "lcam": {"driver": "simulated_camera", "config": {**camera, "lose_every": 20}},  # 5 %
        "lossy": {"driver": "particle_tracker", "config": {"camera": "lcam", **TRACK}},
        # a threshold under the brightest fringes of the background (the simulated one reaches 40 % of the range, 1638 here): the blobs of the fringes are
        # larger than the particle's, which is the brightest thing on the frame
        "fcam": {"driver": "simulated_camera", "config": camera},
        "ftrack": {"driver": "particle_tracker", "config": {"camera": "fcam", **{**TRACK, "threshold": 1500}}},
        "gcam": {"driver": "genicam_test_unit", "config": {"width": 32, "height": 16, "frame_rate": 100}},
        "gtrack": {"driver": "particle_tracker", "config": {"camera": "gcam", **TRACK}},
    }
    (workspace / "devices.json").write_text(json.dumps({"devices": devices}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url)
    try:
        yield url, data
    finally:
        print(stop_server(process, log, workspace, url))


@pytest.fixture()
def lab(server):
    with laborchestra.connect(server[0], PASSPHRASE) as lab:
        yield lab


def warnings(device):
    return [e["message"] for e in device.get_logs(level="WARNING")]


def test_the_tracker_starts_its_camera_measures_every_frame_and_stops_with_it(server, lab):
    lab.pcam.wait_ready(30)
    lab.tracker.wait_ready(30)
    state = lab.tracker.state
    assert [(c["name"], c["unit"]) for c in state["channels"]] == [("x", "px"), ("y", "px"), ("max", "counts"), ("sum", "counts"), ("found", "1")]
    assert lab.tracker.schema["widget"] == "oscilloscope"  # from its base class, so the dashboard offers the scope widget
    assert not state["is_running"] and not lab.pcam.state["is_running"]
    # measured values are not an input: no coupling, no range to choose (an empty `ranges`), so widgets offer no settings; the actions refuse
    assert state["ranges"] == [] and all("coupling" not in c for c in state["channels"])
    with pytest.raises(NotImplementedError, match="range"):
        lab.tracker.channels[0].set_range(500)
    with pytest.raises(NotImplementedError, match="coupling"):
        lab.tracker.channels[0].set_coupling("AC")
    lab.tracker.start()  # starts the camera too
    try:
        assert lab.tracker.state["is_running"] and lab.tracker.state["sample_rate"] == 200.0
        wait_for(lambda: lab.pcam.state["is_running"], 2, "the camera runs")  # another device's state comes a moment later
        x = lab.tracker.state["channels"][0]
        assert (x["offset"], x["range"]) == (64.0, 64_000)  # the middle of the region, and half of its width (64 px; no list of ranges to round up to)
        wait_for(lambda: lab.pcam.state["overlays"] == [{"name": "tracker", "title": "Particle", "device": "tracker"}], 5, "it marks the particle")
        with lab._stream("pcam", "image", {"overlays": ["tracker"], "max_width": 128, "max_height": 96}) as frames:
            for _ in range(100):
                frame = frames.next(5)
                if frame.meta.get("overlays") and frame.meta["overlays"][0]["shapes"]:
                    break
            kinds = [s["kind"] for s in frame.meta["overlays"][0]["shapes"]]
            assert kinds == ["ellipse", "crosshair"]
        with lab.recording("tracked"):
            wait_for(lambda: lab.tracker.state["frames_missed"] >= 3, 10, "the camera loses a frame now and then")
    finally:
        lab.pcam.stop()  # the camera stopping stops the tracker
    wait_for(lambda: not lab.tracker.state["is_running"], 5, "the tracker stops with its camera")
    assert any("The camera pcam stopped" in m for m in warnings(lab.tracker))

    rec = laborchestra.load_recording(server[1] / "recordings" / "tracked")
    x, y, found = rec.channel("tracker", "x"), rec.channel("tracker", "y"), rec.channel("tracker", "found")
    assert len(x) > 300 and len(x) == len(found)
    gaps = np.isnan(found)  # a frame that never reached it: every channel NaN, so that the samples after it stay at their times
    assert gaps.sum() >= 2
    assert np.array_equal(np.isnan(x), found != 1)  # without the particle (found 0) its position is NaN too
    assert (found == 1).mean() > 0.5  # near the corners the vignetted spot may fall below the threshold
    assert 0 <= np.nanmin(x) and np.nanmax(x) < 128 and 0 <= np.nanmin(y) and np.nanmax(y) < 96
    assert np.nanmax(x) - np.nanmin(x) > 10  # the spot goes round, a little per frame
    steps = np.abs(np.diff(x))
    assert np.nanmax(steps) < 2


def test_the_particle_is_the_brightest_spot_not_the_largest_one(server, lab):
    lab.fcam.wait_ready(30)
    lab.ftrack.wait_ready(30)
    lab.ftrack.start()
    try:
        with lab.recording("fringes"):
            wait_for(lambda: lab.ftrack.state["is_running"], 5, "it runs")
            time.sleep(2.5)
    finally:
        lab.fcam.stop()
    rec = laborchestra.load_recording(server[1] / "recordings" / "fringes")
    x, found = rec.channel("ftrack", "x"), rec.channel("ftrack", "found")
    assert len(x) > 200 and (found == 1).mean() > 0.5
    assert np.nanmax(x) - np.nanmin(x) > 10  # it follows the spot that goes round; a fringe would hold it near the middle of the picture
    steps = np.abs(np.diff(x))  # where the particle runs into a fringe above the threshold their spots join and the centre moves by a few pixels, now and then
    assert (steps > 2).sum() <= 3 and np.nanmax(steps) < 8


def test_a_camera_that_loses_too_many_frames_stops_the_tracker(lab):
    lab.lcam.wait_ready(30)
    lab.lossy.wait_ready(30)
    lab.lossy.start()
    try:
        wait_for(lambda: not lab.lossy.state["is_running"], 10, "it stops by itself")
        assert any("lost" in m and "max_lost" in m for m in warnings(lab.lossy))
        assert "lost" in lab.lossy.state["stop_reason"]  # what the widget shows, until the next start
        assert lab.lossy.status == "ready"  # a stop, not an error
        assert lab.lcam.state["is_running"]  # the camera goes on
    finally:
        lab.lcam.stop()


def test_the_sample_rate_is_the_camera_s_also_the_rate_it_reaches_running_freely(lab):
    lab.pcam.wait_ready(30)
    lab.pcam.set_exposure(10.0)
    lab.pcam.set_frame_rate(0)  # free: one frame per exposure, and the simulated camera says so
    try:
        lab.tracker.start()
        assert lab.tracker.state["sample_rate"] == 100.0
        lab.pcam.set_exposure(4.0)  # another rate without a new run of the camera: the sample rate follows
        wait_for(lambda: lab.tracker.state["sample_rate"] == 250.0, 5, "the new rate")
        assert lab.tracker.state["is_running"]
        with lab.recording("free"):
            lab.pcam.set_exposure(5.0)  # a recording has one sample rate: the tracker stops instead
            wait_for(lambda: not lab.tracker.state["is_running"], 5, "it stops")
            assert any("during a recording" in m for m in warnings(lab.tracker))
            assert "during a recording" in lab.tracker.state["stop_reason"]
        lab.tracker.stop()  # by hand: the reason is gone
        assert lab.tracker.state["stop_reason"] is None
    finally:
        lab.tracker.stop()
        lab.pcam.stop()
        lab.pcam.set_frame_rate(200.0)
        lab.pcam.set_exposure(10.0)

    # a camera that runs freely and does not say its rate: no time base, refused at the start
    lab.gcam.wait_ready(30)
    lab.gtrack.wait_ready(30)
    lab.gcam.set_frame_rate(0)
    try:
        with pytest.raises(laborchestra.RemoteError, match="runs freely and does not say"):
            lab.gtrack.start()
        assert lab.gtrack.status == "ready"
    finally:
        lab.gcam.stop()
        lab.gcam.set_frame_rate(100.0)


def test_a_threshold_set_while_running_survives_a_restart_but_one_changed_in_the_options_wins(lab):
    lab.gtrack.wait_ready(30)
    lab.gtrack.set_threshold(900.0)
    lab.restart_device("gtrack")
    lab.gtrack.wait_ready(30)
    assert lab.gtrack.state["threshold"] == 900.0  # the options are those it was set under
    # changed in the options since (the device dialog): LoadSettings runs after the options are applied and used to put back the old value
    lab.update_device("gtrack", config={"camera": "gcam", **TRACK, "threshold": 400})
    wait_for(lambda: lab.gtrack.status == "ready" and lab.gtrack.state["threshold"] == 400.0, 30, "the option's threshold")


def test_the_spectrum_of_a_camera_scope_is_renewed_many_times_a_second(lab):
    # 256 samples take 1.3 s at 200 frames a second: whole blocks gave one spectrum per 1.3 s, overlapping ones give 20 a second
    lab.pcam.wait_ready(30)
    lab.tracker.wait_ready(30)
    lab.tracker.set_fft_length(256)
    lab.tracker.start()
    try:
        wait_for(lambda: lab.tracker.x.get_fft(0, 0)[1].max() > -200, 10, "a first spectrum")
        spectra = []
        for _ in range(5):
            spectra.append(lab.tracker.x.get_fft(0, 0)[1].tobytes())
            time.sleep(0.1)
        assert len(set(spectra)) >= 3
    finally:
        lab.tracker.stop()
        lab.pcam.stop()
        lab.tracker.set_fft_length(2048)
