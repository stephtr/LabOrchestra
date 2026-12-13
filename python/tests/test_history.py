"""The persistent memory of the server: events, history of numeric fields, notes, ids."""

import json
import shutil
import subprocess
import time

import pytest

import laborchestra
from helpers import DEVICES, PASSPHRASE, build_server, free_port, launch, wait_for


def stop(server, log):
    server.terminate()
    try:
        server.wait(15)
    except subprocess.TimeoutExpired:
        server.kill()
    log.close()


def test_events_history_and_notes_are_kept_and_survive_a_restart(tmp_path):
    build_server()
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    (workspace / "devices").mkdir(parents=True)
    shutil.copy(DEVICES / "counter.py", workspace / "devices" / "counter.py")
    (workspace / "devices.json").write_text(json.dumps({"devices": {"counter": {"file": "devices/counter.py"}}}))
    env = {"LABORCHESTRA_HISTORY_INTERVAL_S": "0.3"}
    server, log = launch(workspace, data, f"http://127.0.0.1:{free_port()}", env=env)
    url = f"http://127.0.0.1:{server.args[-1].rsplit(':', 1)[1]}"
    started = time.time()
    try:
        with laborchestra.connect(url, PASSPHRASE, name="notebook") as lab:
            lab.counter.wait_ready(30)
            base = lab.counter.state["count"]
            time.sleep(0.4)  # the registration sampled the value just now; wait out the interval
            for _ in range(4):
                lab.counter.increment()
                time.sleep(0.4)  # longer than the sampling interval: every value is kept

            events = lab.get_events("counter", "action", since=started)
            assert [(e["by"], e["data"]["action"]) for e in events] == [("notebook", "increment")] * 4
            assert all(a["time"] <= b["time"] for a, b in zip(events, events[1:])) and events[0]["id"] < events[-1]["id"]
            statuses = [e["data"]["status"] for e in lab.get_events("counter", "status", since=started - 60)]
            assert "ready" in statuses

            history = lab.get_history("counter.count", since=started)
            assert [v for _, v in history][-4:] == [base + i for i in range(1, 5)]
            assert all(started - 1 < t < time.time() + 1 for t, _ in history)
            assert len(lab.get_history("counter.count", since=started, max_points=2)) == 2  # longer series are averaged down
            assert len(lab.get_history("counter.count", since=started)) == len(history)  # no max_points: every stored value
            assert len(lab.get_history("counter.count", since=started, max_points=50_000)) == len(history)  # a large number is not cut at 20,000 any more
            doubled = lab.get_history(lambda s: s.counter.count * 2, since=started)  # a function of the fields: evaluated at each stored change
            assert doubled == [[t, 2 * v] for t, v in history]
            with pytest.raises(KeyError, match="no"):
                lab.get_history("counter.no.such.field")  # a typo says what there is

            first = lab.add_note("Tweezer realigned after the pump was serviced", ["counter"])
            lab.add_note("Unrelated", ["elsewhere"])
            assert len(first) == 32 and first != lab.add_note("same text", None)  # unique ids
            mine = lab.get_notes("counter")
            assert [(n["text"], n["refs"], n["author"]) for n in mine] == [("Tweezer realigned after the pump was serviced", ["counter"], "notebook")]
            with pytest.raises(laborchestra.RemoteError, match="needs text"):
                lab.add_note("  ")
    finally:
        stop(server, log)

    second, log2 = launch(workspace, data, f"http://127.0.0.1:{free_port()}", env=env)  # the same data folder
    try:
        url = f"http://127.0.0.1:{second.args[-1].rsplit(':', 1)[1]}"
        with laborchestra.connect(url, PASSPHRASE) as lab:
            assert len(lab.get_events("counter", "action", since=started)) == 4
            assert lab.get_notes("counter")[0]["text"].startswith("Tweezer")
            assert len(lab.get_history("counter.count", since=started)) >= 4
    finally:
        stop(second, log2)


def test_recordings_have_a_unique_id(tmp_path):
    build_server()
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    workspace.mkdir()
    (workspace / "devices.json").write_text(json.dumps({"devices": {}}))
    server, log = launch(workspace, data, f"http://127.0.0.1:{free_port()}")
    try:
        url = f"http://127.0.0.1:{server.args[-1].rsplit(':', 1)[1]}"
        with laborchestra.connect(url, PASSPHRASE) as lab:
            ids = []
            for name in ("one", "two"):
                with lab.recording(name):
                    pass
                ids.append(laborchestra.load_recording(data / "recordings" / name).header["id"])
            assert len(set(ids)) == 2 and all(len(i) == 32 for i in ids)
    finally:
        stop(server, log)


def test_more_than_a_million_values_without_max_points_is_an_error_that_names_the_way_out(tmp_path):
    import sqlite3

    from helpers import stop_server
    from laborchestra import RemoteError
    from test_event_log_limit import SCHEMA

    build_server()
    workspace, data = tmp_path / "ws", tmp_path / "data"
    workspace.mkdir()
    data.mkdir()
    (workspace / "devices.json").write_text(json.dumps({"version": 1, "devices": {}}))
    now = time.time()
    db = sqlite3.connect(data / "events.db")
    db.executescript(SCHEMA)
    db.executemany("INSERT INTO history (time, device, path, value) VALUES (?, 'big', 'x', 1.0)", ((now - 2_000_000 + i * 2, ) for i in range(1_000_001)))
    db.executemany("INSERT INTO history (time, device, path, value) VALUES (?, 'ok', 'x', 1.0)", ((now - 100 + i, ) for i in range(50)))
    db.commit()
    db.close()
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url, env={"LABORCHESTRA_EVENT_LOG_MAX_MB": "0"})  # no size limit: the test data must stay
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            with pytest.raises(RemoteError, match="more than 1,000,000 points.*max_points"):
                lab.get_history("big.x")
            assert len(lab.get_history("big.x", max_points=100)) == 100  # asked for: averaged, not refused
            assert len(lab.get_history("big.x", since=now - 100)) == 51  # a shorter range is fine
            assert len(lab.get_history("ok.x")) == 50
    finally:
        stop_server(process, log, workspace, url)
