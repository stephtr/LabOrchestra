"""The event log has a size limit (`event_log_max_mb`): when the data is over it, the oldest rows go, from the table with more rows."""

import json
import sqlite3
import time

from helpers import build_server, free_port, launch, stop_server, wait_for

SCHEMA = """
CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, time REAL NOT NULL, device TEXT NOT NULL, kind TEXT NOT NULL, by TEXT NOT NULL, data TEXT NOT NULL);
CREATE INDEX events_time ON events (time);
CREATE INDEX events_device ON events (device, time);
CREATE TABLE history (time REAL NOT NULL, device TEXT NOT NULL, path TEXT NOT NULL, value REAL NOT NULL);
CREATE INDEX history_series ON history (device, path, time);
CREATE TABLE notes (id TEXT PRIMARY KEY, time REAL NOT NULL, author TEXT NOT NULL, text TEXT NOT NULL, refs TEXT NOT NULL);
"""


def used_bytes(path) -> int:
    db = sqlite3.connect(path)
    try:
        page_count, free, size = (db.execute(f"PRAGMA {p}").fetchone()[0] for p in ("page_count", "freelist_count", "page_size"))
        return (page_count - free) * size
    finally:
        db.close()


def test_the_oldest_rows_are_deleted_when_the_data_is_over_the_limit_and_the_newest_stay(tmp_path):
    build_server()
    workspace, data = tmp_path / "ws", tmp_path / "data"
    workspace.mkdir()
    data.mkdir()
    (workspace / "devices.json").write_text(json.dumps({"version": 1, "devices": {}}))
    path = data / "events.db"
    now = time.time()
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    rows = 150_000  # about 20 MB with its index
    db.executemany("INSERT INTO history (time, device, path, value) VALUES (?, 'flood', ?, 1.5)", ((now - (rows - i) * 0.01, f"sensors.0.history.{i % 700}") for i in range(rows)))
    db.execute("INSERT INTO events (time, device, kind, by, data) VALUES (?, 'pressure', 'action', 'x', '{}')", (now - 5,))
    db.commit()
    db.close()
    limit_mb = 5
    assert used_bytes(path) > 3 * limit_mb * 1_000_000
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url, env={"LABORCHESTRA_EVENT_LOG_MAX_MB": str(limit_mb)})
    try:
        wait_for(lambda: used_bytes(path) <= limit_mb * 1_000_000, 60, "data under the limit")
        wait_for(lambda: "over its limit" in "".join(f.read_text() for f in (data / "logs").glob("*.jsonl")), 20, "the warning")
    finally:
        output = stop_server(process, log, workspace, url)
    db = sqlite3.connect(path)
    left, newest = db.execute("SELECT count(*), max(time) FROM history").fetchone()
    assert 0 < left < rows // 2 and newest > now - 0.1  # the newest rows stay, the oldest went
    assert db.execute("SELECT count(*) FROM events").fetchone()[0] == 1  # the table with fewer rows is not touched
    db.close()
    logs = "".join(f.read_text() for f in (data / "logs").glob("*.jsonl"))
    assert "event_log_max_mb" in logs and "over its limit" in logs, output


def test_the_limit_is_shown_with_the_sizes_changed_from_the_hub_saved_and_fixed_when_given_at_the_start(tmp_path):
    import pytest

    import laborchestra
    from helpers import PASSPHRASE
    from laborchestra import RemoteError

    build_server()
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "devices.json").write_text(json.dumps({"version": 1, "devices": {}}))
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"version": 1, "history_interval_s": 5}))

    def invoke(lab, method, *args):
        return lab._run(lab._async._hub.invoke(method, *args))

    def started(env):
        url = f"http://127.0.0.1:{free_port()}"
        process, log = launch(workspace, tmp_path / "data", url, env=env)
        return url, process, log

    url, process, log = started({"LABORCHESTRA_CONFIG_FILE": str(config)})
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            info = invoke(lab, "get_event_log_settings")
            assert info["max_mb"] == 1024 and info["default_mb"] == 1024 and info["fixed"] is None  # 1 GB unless set
            assert info["used_bytes"] > 0 and info["file_bytes"] >= info["used_bytes"] and info["logs_bytes"] > 0 and info["logs_files"] >= 1
            assert invoke(lab, "set_event_log_limit", 300)["max_mb"] == 300
            assert invoke(lab, "set_event_log_limit", 0)["max_mb"] == 0  # no limit
            for bad in (-1, 50):
                with pytest.raises(RemoteError, match="at least"):
                    invoke(lab, "set_event_log_limit", bad)
            invoke(lab, "set_event_log_limit", 250.5)
            assert info["history_days"] == 30 and info["history_days_fixed"] is None and info["events_days"] == 90 and info["logs_days"] == 30
            assert invoke(lab, "set_history_days", 7)["history_days"] == 7
            for bad in (0, 0.5, 5000):
                with pytest.raises(RemoteError, match="from 1 to 3650"):
                    invoke(lab, "set_history_days", bad)
    finally:
        stop_server(process, log, workspace, url)
    saved = json.loads(config.read_text())
    assert saved["event_log_max_mb"] == 250.5 and saved["history_days"] == 7  # numbers, not text
    assert saved["history_interval_s"] == 5  # the other settings stay
    url, process, log = started({"LABORCHESTRA_CONFIG_FILE": str(config)})
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            assert invoke(lab, "get_event_log_settings")["max_mb"] == 250.5 and invoke(lab, "get_event_log_settings")["history_days"] == 7  # kept over a restart
    finally:
        stop_server(process, log, workspace, url)
    url, process, log = started({"LABORCHESTRA_EVENT_LOG_MAX_MB": "400", "LABORCHESTRA_HISTORY_DAYS": "14"})
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            info = invoke(lab, "get_event_log_settings")
            assert info["max_mb"] == 400 and "event_log_max_mb" in info["fixed"]
            with pytest.raises(RemoteError, match="cannot be changed here"):
                invoke(lab, "set_event_log_limit", 500)
            assert info["history_days"] == 14 and "history_days" in info["history_days_fixed"]
            with pytest.raises(RemoteError, match="cannot be changed here"):
                invoke(lab, "set_history_days", 20)
    finally:
        stop_server(process, log, workspace, url)
