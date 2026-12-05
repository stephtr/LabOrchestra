"""The Python drivers that ship with LabOrchestra are offered by "Add device" and copied into the workspace when chosen."""

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server


def test_shipped_python_drivers_are_listed_and_copied_once(tmp_path):
    build_server()
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    workspace.mkdir()
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            call = lambda method, *args: lab._run(lab._async._hub.invoke(method, *args))
            names = {d["name"]: d["doc"] for d in call("list_shipped_drivers")}
            assert {"elliptec", "scpi_frequency_generator"} <= set(names)
            assert names["elliptec"] and "Elliptec" in names["elliptec"]
            assert call("install_shipped_driver", "elliptec") == "devices/elliptec.py"
            mine = workspace / "devices" / "elliptec.py"
            assert mine.exists()
            mine.write_text(mine.read_text() + "\n# the lab's change\n")
            assert call("install_shipped_driver", "elliptec") == "devices/elliptec.py"  # never overwritten
            assert "the lab's change" in mine.read_text()
            try:
                call("install_shipped_driver", "../evil")
                raise AssertionError("a name outside the list must be refused")
            except Exception as e:
                assert "no shipped driver" in str(e)
            assert any(f["file"] == "devices/elliptec.py" for f in call("list_device_files"))
    finally:
        stop_server(process, log, workspace, url)
