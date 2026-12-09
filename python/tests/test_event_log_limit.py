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
