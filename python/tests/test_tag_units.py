"""A tag typed as a number with a unit ("833 kHz") is stored as the number and its unit (tag_units), for recordings, snapshots and the
suggestions; other text stays text."""

import json

import pytest
import yaml

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server


def invoke(lab, method, *args):
    return lab._run(lab._async._hub.invoke(method, *args))


TYPED = {"expected_peak": "833 kHz", "pressure": "-3.5e-7 mbar", "fill": "20%", "label": "3 cats ate", "batch": "2024-data", "plain": 5}


def test_a_number_with_a_unit_is_split(tmp_path):
    build_server()
    workspace, data = tmp_path / "ws", tmp_path / "data"
    workspace.mkdir()
    (workspace / "devices.json").write_text(json.dumps({"devices": {}}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            folder = invoke(lab, "get_recording_directory")["folder"]
            status = lab.start_recording("tagged", TYPED)
            assert status["tags"]["expected_peak"] == 833 and status["tag_units"]["expected_peak"] == "kHz"
            lab.stop_recording()
            rec = laborchestra.load_recording(f"{folder}/tagged")
            assert rec.tags == {"expected_peak": 833, "pressure": -3.5e-7, "fill": 20, "label": "3 cats ate", "batch": "2024-data", "plain": 5}
            assert rec.tag_units == {"expected_peak": "kHz", "pressure": "mbar", "fill": "%"}
            assert rec.tag("expected_peak", "Hz") == 833000 and rec.tag("expected_peak", "kHz") == 833 and rec.tag("expected_peak") == 833
            assert rec.tag("pressure", "bar") == -3.5e-10
            for key, unit in (("label", "Hz"), ("plain", "Hz"), ("pressure", "Hz")):
                with pytest.raises(ValueError):
                    rec.tag(key, unit)

            lab.take_snapshot("snap", {"expected_peak": "1.5 MHz"})
            header = yaml.safe_load(open(f"{folder}/snap.yaml", encoding="utf-8"))
            assert header["tags"] == {"expected_peak": 1.5} and header["tag_units"] == {"expected_peak": "MHz"}

            suggestions = {s["key"]: s for s in invoke(lab, "get_tag_suggestions")}
            assert suggestions["expected_peak"]["numeric"] and suggestions["expected_peak"]["unit"] == "MHz"  # the last one typed
            assert suggestions["label"]["unit"] is None and suggestions["label"]["values"] == ["3 cats ate"]
    finally:
        stop_server(process, log, workspace, url)
