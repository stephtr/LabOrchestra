"""Files whose names start with a dot are not part of a workspace: macOS writes `._name` next to every file it copies to a foreign disk or packs into a zip (its
extended attributes), so a plugin or a procedure copied from a Mac comes with one that is not a library or a Python file."""

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server

APPLE_DOUBLE = b"\x00\x05\x16\x07\x00\x02\x00\x00Mac OS X        " + bytes(64)


def test_dot_files_are_not_taken_for_plugins_views_procedures_or_widgets(tmp_path):
    build_server()
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    for folder, name in [("plugins", "._Camera.dll"), ("views", "._main.json"), ("procedures", "._scan.py"), ("widgets", "._gauge.tsx"), ("widgets", ".DS_Store")]:
        (workspace / folder).mkdir(parents=True, exist_ok=True)
        (workspace / folder / name).write_bytes(APPLE_DOUBLE)
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            call = lambda method, *args: lab._run(lab._async._hub.invoke(method, *args))
            plugins = call("list_plugins")
            assert not any("._" in str(p) for p in plugins["plugins"]), plugins  # no "not a readable library"
            assert "._" not in str(plugins)
            assert call("list_views") == {}
            assert not any("._" in str(p) for p in lab.list_procedures())
            assert call("list_widgets")["widgets"] == []
    finally:
        print(stop_server(process, log, workspace, url))
