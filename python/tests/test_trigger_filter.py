"""@procedure(on=..., when={...}): the server starts a triggered procedure only for the events it asked for (tags, name, procedure, preset)."""

import json

import pytest

import laborchestra
from laborchestra.errors import SchemaError
from laborchestra.procedures import procedure
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server, wait_for

PROCEDURES = '''from laborchestra import procedure


@procedure(on="recording.finished", when={"tags": {"measurement": "ground_state"}})
async def by_tag(lab, event: dict | None = None):
    return event["name"]


@procedure(on="recording.finished", when={"name": ["gs*", "ground*"]})
async def by_name(lab, event: dict | None = None):
    return event["name"]


@procedure(on="recording.finished", when={"procedure": "maker", "tags": {"expected_peak_hz": 42500}})
async def by_procedure(lab, event: dict | None = None):
    return event["name"]


@procedure()
async def maker(lab, peak_hz: float = 42500):
    async with lab.recording(f"made {peak_hz:g}", tags={"expected_peak_hz": peak_hz}):
        await lab.sleep(0.1)
'''


def test_a_triggered_procedure_starts_only_for_the_events_it_asked_for(tmp_path):
    build_server()
    workspace, data = tmp_path / "ws", tmp_path / "data"
    (workspace / "procedures").mkdir(parents=True)
    (workspace / "devices.json").write_text(json.dumps({"devices": {}}))
    (workspace / "procedures" / "filters.py").write_text(PROCEDURES)
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            listed = {p["name"]: p for p in lab.list_procedures()}
            assert listed["by_tag"]["when"] == {"tags": {"measurement": "ground_state"}}
            for name, tags in (("plain", {}), ("GS 42 kHz", {}), ("tagged", {"measurement": "ground_state"}), ("other", {"measurement": "background"})):
                lab.start_recording(name, tags)
                lab.stop_recording()
            run = lab.start_procedure("maker")
            done = lab.wait_for_run(run["id"], 120); assert done["status"] == "finished", done["error"]
            run = lab.start_procedure("maker", peak_hz=1000)
            done = lab.wait_for_run(run["id"], 120); assert done["status"] == "finished", done["error"]

            def results():
                runs = [r for r in lab.list_runs() if r["procedure"].startswith("by_")]
                return runs if len(runs) >= 3 and all(r["status"] == "finished" for r in runs) else None
            runs = wait_for(results, 120, "the triggered runs")
            started = sorted((r["procedure"], r["result"]) for r in runs)
            assert started == [("by_name", "GS 42 kHz"), ("by_procedure", "made 42500"), ("by_tag", "tagged")], started
    finally:
        stop_server(process, log, workspace, url)


@pytest.mark.parametrize("when, message", [
    ({"tags": {"measurement": "ground_state"}}, "needs on="),
    ({"colour": "red"}, "not one of"),
    ({"tags": "ground_state"}, "dict of tag names"),
    ({"name": 3}, "text or a list of texts"),
])
def test_mistakes_in_when_are_explained(when, message):
    on = () if message == "needs on=" else "recording.finished"
    with pytest.raises(SchemaError, match=message):
        @procedure(on=on, when=when)
        async def analysis(lab):
            pass
