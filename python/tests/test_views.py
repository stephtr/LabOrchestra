"""Views of the dashboard: one file per view in the workspace, stored by the server, shared by all clients."""

import json

import pytest

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server, wait_for
from laborchestra import RemoteError


def test_views_are_stored_in_files_shared_and_hot_reloaded(tmp_path):
    build_server()
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    (workspace / "views").mkdir(parents=True)
    (workspace / "devices.json").write_text(json.dumps({"devices": {}}))
    (workspace / "views" / "old_one.json").write_text(json.dumps({"version": 1, "title": "Old", "root": None, "strip": []}))
    (workspace / "views" / "from_the_future.json").write_text(json.dumps({"version": 99}))  # refused, left alone
    (workspace / "views" / "Not Snake.json").write_text("{}")
    (workspace / "views" / "hand_made.json").write_text('{"version": 2, // a note\n "title": "Mine"}')  # not plain JSON: reported, never saved over
    url = f"http://127.0.0.1:{free_port()}"
    server, log = launch(workspace, data, url)
    try:
        with laborchestra.connect(url, PASSPHRASE, name="ui") as lab:
            def invoke(method, *args):
                return lab._run(lab._async._hub.invoke(method, *args))

            views = invoke("list_views")
            assert sorted(views) == ["Not Snake", "from_the_future", "hand_made", "old_one"]
            broken = {id: json.loads(text)["broken"] for id, text in views.items() if id != "old_one"}  # shown as "<id>.json is not valid"
            assert "comment (line 1)" in broken["hand_made"] and "description" in broken["hand_made"] and "version 99" in broken["from_the_future"]
            for id in ["hand_made", "from_the_future"]:
                with pytest.raises(RemoteError, match="not saved over"):
                    invoke("save_view", id, json.dumps({"version": 2, "title": "New", "root": None}))
            assert "// a note" in (workspace / "views" / "hand_made.json").read_text()

            invoke("save_view", "second", json.dumps({"version": 1, "title": "Second", "root": None, "strip": []}))
            stored = json.loads((workspace / "views" / "second.json").read_text())
            assert stored["title"] == "Second"
            assert sorted(invoke("list_views")) == ["Not Snake", "from_the_future", "hand_made", "old_one", "second"]

            for bad_id, text, message in [("Bad Id", "{}", "snake_case"), ("fine", json.dumps({"version": 99}), "version 99"), ("fine", "[1]", "JSON object")]:
                with pytest.raises(RemoteError, match=message):
                    invoke("save_view", bad_id, text)
            assert not (workspace / "views" / "fine.json").exists()

            # an edit in an editor (or a git pull) reaches the clients
            (workspace / "views" / "second.json").write_text(json.dumps({"version": 1, "title": "Edited by hand", "root": None, "strip": []}))
            wait_for(lambda: json.loads(invoke("list_views")["second"])["title"] == "Edited by hand", 10, "the edited view")

            invoke("delete_view", "second")
            assert not (workspace / "views" / "second.json").exists()
            # a file that cannot be read is listed to clients, so it can be deleted too (and its name is free again)
            invoke("delete_view", "from_the_future")
            assert not (workspace / "views" / "from_the_future.json").exists() and "from_the_future" not in invoke("list_views")
            with pytest.raises(RemoteError, match="no view"):
                invoke("delete_view", "second")
    finally:
        text = stop_server(server, log, workspace, url)
    assert "from_the_future.json was not loaded" in text and "format version 99" in text


def test_the_sizes_a_user_drags_are_kept_outside_the_workspace(tmp_path):
    """The splitting ratios change with every drag: they are not in the view file (nothing to commit) but in the data folder, and come back with the view."""
    build_server()
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    (workspace / "views").mkdir(parents=True)
    (workspace / "devices.json").write_text(json.dumps({"devices": {}}))
    # a file from before: its sizes are the starting point
    old = {"version": 2, "title": "Old", "root": {"id": "s0", "kind": "split", "dir": "row", "sizes": [30, 70], "children": [
        {"id": "m0", "kind": "main", "widget": {"id": "w0", "type": "oscilloscope"}}, {"id": "a0", "kind": "area", "widgets": []}]}}
    (workspace / "views" / "old_one.json").write_text(json.dumps(old))
    url = f"http://127.0.0.1:{free_port()}"
    server, log = launch(workspace, data, url)
    try:
        with laborchestra.connect(url, PASSPHRASE, name="ui") as lab:
            def invoke(method, *args):
                return lab._run(lab._async._hub.invoke(method, *args))

            assert json.loads(invoke("list_views")["old_one"])["root"]["sizes"] == [30, 70]
            moved = json.loads(json.dumps(old))
            moved["root"]["sizes"] = [41.5, 58.5]
            moved["root"]["children"][1]["fixed"] = True
            invoke("save_view", "old_one", json.dumps(moved))
            in_file = json.loads((workspace / "views" / "old_one.json").read_text())
            assert "sizes" not in in_file["root"] and "fixed" not in in_file["root"]["children"][1]  # nothing to commit
            assert json.loads((data / "view-sizes" / "old_one.json").read_text()) == {"s0": {"sizes": [41.5, 58.5]}, "a0": {"fixed": True}}
            seen = json.loads(invoke("list_views")["old_one"])  # clients see one view
            assert seen["root"]["sizes"] == [41.5, 58.5] and seen["root"]["children"][1]["fixed"] is True
            # a new structure leaves nothing behind for nodes that are gone
            invoke("save_view", "old_one", json.dumps({**old, "root": {"id": "m0", "kind": "main", "widget": {"id": "w0", "type": "oscilloscope"}}}))
            assert not (data / "view-sizes" / "old_one.json").exists()
            invoke("save_view", "old_one", json.dumps(moved))
            invoke("delete_view", "old_one")
            assert not (data / "view-sizes" / "old_one.json").exists()
    finally:
        stop_server(server, log, workspace, url)
