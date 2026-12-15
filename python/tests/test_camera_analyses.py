"""Analyses of other devices on a camera's frames (CameraLink in the SDK): a view and an overlay offered by the camera, the stop that waits for
them, the check of the frame rate, a failing analysis, and one too slow for its camera."""

import json
import time

import numpy as np
import pytest

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server, wait_for


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    build_server()
    workspace, data = tmp_path_factory.mktemp("workspace"), tmp_path_factory.mktemp("data")
    small = {"width": 32, "height": 24, "frame_rate": 100}
    devices = {
        "vcam": {"driver": "simulated_camera", "config": {"width": 64, "height": 48, "frame_rate": 100, "seed": 11}},
        "diff": {"driver": "demo_difference_view", "config": {"camera": "vcam", "frames": 3}},
        "spot": {"driver": "demo_spot_marker", "config": {"camera": "vcam"}},
        "fcam": {"driver": "simulated_camera", "config": {**small, "rate_error": 0.03}},
        "rate": {"driver": "demo_difference_view", "config": {"camera": "fcam", "frames": 1}},
        "bcam": {"driver": "simulated_camera", "config": small},
        "broken": {"driver": "demo_difference_view", "config": {"camera": "bcam", "fail_after": 20}},
        "scam": {"driver": "simulated_camera", "config": {**small, "frame_rate": 400, "buffer_frames": 20}},
        "slow": {"driver": "demo_difference_view", "config": {"camera": "scam", "sleep_ms": 10, "start_camera": True}},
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


def next_frame(frames, test, tries=300):
    for _ in range(tries):
        frame = frames.next(5)
        if test(frame):
            return frame
    raise AssertionError("no matching frame")


def test_a_view_and_an_overlay_of_other_devices_are_offered_by_the_camera_and_exact(server, lab):
    for device in (lab.vcam, lab.diff, lab.spot):
        device.wait_ready(30)
    lab.start_recording("analyses")
    lab.vcam.start()
    try:
        wait_for(lambda: len(lab.vcam.state["views"]) == 1 and len(lab.vcam.state["overlays"]) == 1, 10, "the camera offers them")
        state = lab.vcam.state
        assert state["views"] == [{"name": "diff", "title": "Difference of 3 frames", "unit": "counts", "device": "diff"}]
        assert state["overlays"] == [{"name": "spot", "title": "Brightest pixel", "device": "spot"}]
        wait_for(lambda: {s["name"] for s in lab.vcam.state["pipeline"]} == {"recording", "diff", "spot"}, 5, "each has its queue, shown like the recording's")
        wait_for(lambda: lab.vcam.state["frames_acquired"] > 30, 10)
        with lab._stream("vcam", "image", {"view": "diff", "depth": 16, "overlays": ["spot"]}) as frames:
            exact = next_frame(frames, lambda f: f.meta["view"] == "diff")
            drawn = next_frame(frames, lambda f: f.meta.get("overlays"))
        with lab._stream("vcam", "image", {"view": "diff", "max_width": 64, "max_height": 48}) as frames:
            grey = next_frame(frames, lambda f: f.meta["view"] == "diff")
    finally:
        lab.vcam.stop()
        lab.stop_recording()
    wait_for(lambda: not lab.vcam.state["is_recording"], 10)
    recorded = laborchestra.load_recording(server[1] / "recordings" / "analyses").frames("vcam").astype(np.float64)

    meta = exact.meta
    assert (meta["dtype"], meta["shape"], meta["title"], meta["unit"], meta["symmetric"]) == ("<f4", [48, 64], "Difference of 3 frames", "counts", True)
    s = meta["sequence"]
    expected = (recorded[s - 3:s].sum(axis=0) - recorded[s - 6:s - 3].sum(axis=0)) / 3
    assert np.allclose(exact.array, expected, atol=1e-3)
    assert grey.meta["dtype"] == "|u1" and grey.meta["low"] == pytest.approx(-grey.meta["high"])  # a difference: symmetric levels

    (overlay,) = drawn.meta["overlays"]
    assert overlay["name"] == "spot"
    cross, text = overlay["shapes"]
    picture = recorded[overlay["sequence"] - 1]
    y, x = np.unravel_index(np.argmax(picture), picture.shape)
    assert (cross["kind"], cross["x"], cross["y"], cross["tone"]) == ("crosshair", x + 0.5, y + 0.5, "accent")
    assert text["kind"] == "text" and text["text"] == str(int(picture[y, x]))
    assert lab.diff.state["skipped"] == 0


def test_a_stop_returns_after_the_analyses_have_finished_the_frames(lab):
    lab.vcam.wait_ready(30)
    lab.diff.wait_ready(30)
    wait_for(lambda: not lab.vcam.state["is_running"] and lab.diff.state["completed"] == lab.diff.state["instances"], 10, "at rest")
    time.sleep(0.5)  # the device publishes its counters a few times a second
    before = dict(lab.diff.state)  # the state is kept up to date in place
    lab.vcam.start()
    wait_for(lambda: lab.diff.state["analysed"] > before["analysed"] + 20, 10, "frames analysed")
    lab.vcam.stop()
    wait_for(lambda: lab.diff.state["stops"] > before["stops"], 10, "the device saw the stop")
    state = lab.diff.state
    assert state["instances"] == before["instances"] + 1 and state["completed_at_stop"] == state["instances"]  # completed before the wait returned
    wait_for(lambda: lab.vcam.state["pipeline"] == [], 5, "the stages are gone")


def test_a_frame_rate_the_camera_does_not_keep_is_said_also_the_one_it_reports_running_freely(lab):
    lab.fcam.wait_ready(30)
    lab.rate.wait_ready(30)
    lab.fcam.start()
    try:
        wait_for(lambda: lab.rate.state["rate_problem"], 15, "the rate is checked")
        state = lab.rate.state
        assert state["format_rate"] == 100.0 and 102 < state["frame_rate"] < 104
        assert "as 100 Hz" in state["rate_problem"] and "the computer's clock" in state["rate_problem"]
        warnings = [e["message"] for e in lab.rate.get_logs(level="WARNING") if "as 100 Hz" in e["message"]]
        assert len(warnings) == 1  # once, not every second
        lab.fcam.set_frame_rate(0)  # free running: the format has the rate the camera says it reaches (1 / exposure), which it does not keep either
        reached = 1000 / lab.fcam.state["exposure"]
        wait_for(lambda: lab.rate.state["format_rate"] == reached, 10, "a new instance for the new format")
        wait_for(lambda: f"as {reached:g} Hz" in (lab.rate.state["rate_problem"] or ""), 15, "the reached rate is checked")
    finally:
        lab.fcam.stop()
        lab.fcam.set_frame_rate(100.0)


def test_a_failing_analysis_fails_its_device_and_not_the_camera(lab):
    lab.bcam.wait_ready(30)
    lab.bcam.start()
    try:
        wait_for(lambda: lab.broken.status == "error" and "told to fail after 20 frames" in (lab.broken.error or ""), 15, "the device fails")
        acquired = lab.bcam.state["frames_acquired"]
        time.sleep(0.5)
        assert lab.bcam.status == "ready" and lab.bcam.state["is_running"] and lab.bcam.state["frames_acquired"] > acquired
    finally:
        lab.bcam.stop()


def test_an_analysis_slower_than_its_camera_skips_frames_and_the_camera_loses_none(lab):
    lab.slow.wait_ready(30)
    wait_for(lambda: lab.slow.state["skipped"] > 50, 15, "frames are skipped")
    state = lab.scam.state
    (stage,) = state["pipeline"]
    assert stage["name"] == "slow" and stage["limit"] == 10 and stage["skipped"] > 0
    assert state["frames_dropped"] == 0
    lab.scam.stop()
