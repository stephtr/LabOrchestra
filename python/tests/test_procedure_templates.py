"""'New procedure': a procedure file is made from a template; the parameter scan is filled in for one action of a running device."""

import json

import pytest

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server, wait_for
from laborchestra import RemoteError


@pytest.fixture()
def server(tmp_path):
    build_server()
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    workspace.mkdir()
    (workspace / "devices.json").write_text(json.dumps({"devices": {}}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            yield lab, workspace
    finally:
        stop_server(process, log, workspace, url)


def invoke(lab, method, *args):
    return lab._run(lab._async._hub.invoke(method, *args))


def procedures(lab) -> dict:
    return {p.get("name") or p.get("file"): p for p in lab.list_procedures()}


def test_every_template_makes_a_procedure_that_loads_and_the_scan_runs_and_puts_the_value_back(server):
    lab, workspace = server
    templates = {t["id"]: t for t in invoke(lab, "list_procedure_templates")}
    assert set(templates) == {"blank", "parameter_scan", "analysis"} and templates["parameter_scan"]["needs"] == "action"
    invoke(lab, "scaffold_device", "frequency_generator", "rf", "none", None)
    lab.rf.wait_ready(60)
    lab.rf.set_frequency(5e6)  # one channel: none to name

    for template, name in (("blank", "my_blank"), ("analysis", "summary")):
        made = invoke(lab, "scaffold_procedure", template, name, None, None)
        assert made["file"] == f"procedures/{name}.py"
    made = invoke(lab, "scaffold_procedure", "parameter_scan", "rf_scan", "rf", "set_frequency")
    text = (workspace / made["file"]).read_text()
    assert "{{" not in text and "}}" not in text
    assert 'before = lab.rf.channels[channel].state["frequency"]' in text  # where the value is kept, so that it is put back
    assert 'channel: str = "channel_0"' in text and "values: list[float]" in text and "in Hz" in text  # the other parameter, the type and the unit

    found = wait_for(lambda: (p := procedures(lab)) and {"my_blank", "summary", "rf_scan"} <= set(p) and p, 30, "the new procedures")
    assert not any(p.get("error") for p in found.values()), found
    assert found["summary"]["on"] == ["recording.finished"] and found["rf_scan"]["devices"] == ["rf"]
    assert [p["name"] for p in found["rf_scan"]["params"]] == ["values", "dwell_s", "record", "channel"]

    run = lab.start_procedure("rf_scan", values=[1e6, 2e6], dwell_s=0.2, record=True)
    done = lab.wait_for_run(run["id"], 300)
    assert done["status"] == "finished", done
    assert lab.rf.state["channels"][0]["frequency"] == 5e6  # back where it was
    # each recording of the scan started the analysis by itself
    analyses = wait_for(lambda: [r for r in lab.list_runs() if r.get("procedure") == "summary" and r["status"] in ("finished", "failed")] or None, 120, "the analysis runs")
    assert all(r["status"] == "finished" for r in analyses), analyses
    assert all((r.get("result") or {}).get("recording") for r in analyses)  # it opened the recording

    run = lab.start_procedure("my_blank", duration_s=0.1)
    assert lab.wait_for_run(run["id"], 300)["status"] == "finished"


def test_mistakes_are_explained_and_nothing_is_overwritten(server):
    lab, workspace = server
    invoke(lab, "scaffold_procedure", "blank", "once", None, None)
    with pytest.raises(RemoteError, match="exists already"):
        invoke(lab, "scaffold_procedure", "blank", "once", None, None)
    with pytest.raises(RemoteError, match="snake_case"):
        invoke(lab, "scaffold_procedure", "blank", "Bad Name", None, None)
    with pytest.raises(RemoteError, match="needs a device and the action"):
        invoke(lab, "scaffold_procedure", "parameter_scan", "scan", None, None)
    with pytest.raises(RemoteError, match="There is no device 'nothing'"):
        invoke(lab, "scaffold_procedure", "parameter_scan", "scan", "nothing", "set_x")
    invoke(lab, "scaffold_device", "blank", "thing", "none", None)
    lab.thing.wait_ready(60)
    with pytest.raises(RemoteError, match="has no action 'set_x'"):
        invoke(lab, "scaffold_procedure", "parameter_scan", "scan", "thing", "set_x")
    assert not (workspace / "procedures" / "scan.py").exists()
    # an action without a field of that name still gives a procedure that runs, with a note where to read the value
    made = invoke(lab, "scaffold_procedure", "parameter_scan", "scan", "thing", "set_value")
    assert "before = lab.thing.state[\"value\"]" in (workspace / made["file"]).read_text()
