"""devices.json is read strictly and never overwritten when it does not load; saved settings know what they were saved for."""

import json

import pytest

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server, wait_for


def test_a_broken_devices_json_starts_an_empty_server_is_never_overwritten_and_saved_settings_keep_to_their_source(tmp_path):
    build_server()
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    workspace.mkdir()
    broken = '{"version": 1, "devices": {"scope": {"driver": "simulated_oscilloscope", "confg": {}}}}'  # a typing mistake
    (workspace / "devices.json").write_text(broken)
    settings = data / "settings"
    settings.mkdir(parents=True)
    (settings / "scope.json").write_text('{"fft_length": 4096, "gone": NaN}')  # from before format 1, with a NaN as Python writes it
    (settings / "other.json").write_text(json.dumps({"format": 1, "source": "driver:demo_counter", "values": {"fft_length": 2048}}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            call = lambda method, *args: lab._run(lab._async._hub.invoke(method, *args))
            problems = call("get_info")["workspace_problems"]
            assert len(problems) == 1 and "confg" in problems[0]["message"] and "config" in problems[0]["message"], problems
            with pytest.raises(Exception, match="was not changed"):
                call("add_device", "counter", {"driver": "demo_counter"})
            assert (workspace / "devices.json").read_text() == broken
            fixed = {"version": 1, "devices": {"scope": {"driver": "simulated_oscilloscope"}, "other": {"driver": "simulated_oscilloscope"}}}
            (workspace / "devices.json").write_text(json.dumps(fixed))
            wait_for(lambda: not call("get_info")["workspace_problems"], 30, "the problem to end")
            lab.scope.wait_ready(60)
            lab.other.wait_ready(60)
            assert lab.scope.state["fft_length"] == 4096  # an old flat file is applied, its NaN read
            assert lab.other.state["fft_length"] == 8192  # values saved for another instrument are not
    finally:
        stop_server(process, log, workspace, url)
    assert any("were made for driver:demo_counter" in f.read_text() for f in (data / "logs").glob("*.jsonl"))
