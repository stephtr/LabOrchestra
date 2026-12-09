"""The Python drivers that ship with LabOrchestra are offered by "Add device" and used from where they are; a copy into the workspace is a choice."""

import json

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server


def test_shipped_python_drivers_are_listed_used_in_place_and_copied_on_request(tmp_path):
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
            plugins = call("list_plugins")["plugins"]
            assert plugins and all(p["builtin"] for p in plugins)  # the server's own plugins/ folder: shown as "come with LabOrchestra", not as the lab's plugins
            schema = call("describe_device_file", "shipped:elliptec")
            assert schema.get("class") == "Elliptec" or schema.get("name") == "Elliptec" or "Elliptec" in str(schema)
            options = {o["name"]: o for o in schema["config"]}
            assert options["port"]["choices"] == "serial_ports" and "choices" not in options["poll_seconds"]  # the dialog offers the serial ports for "port"
            ports = call("list_serial_ports")
            assert isinstance(ports, list) and all(set(p) == {"value", "label"} for p in ports)
            call("add_device", "stages", {"file": "shipped:elliptec", "config": {"simulate": True}})
            assert json.loads((workspace / "devices.json").read_text())["devices"]["stages"]["file"] == "shipped:elliptec"
            assert not (workspace / "devices").exists()  # nothing was copied
            lab.stages.wait_ready(60)
            assert call("get_devices")["stages"]["file_missing"] is False
            try:
                call("add_device", "bad", {"file": "shipped:nothing_here"})
                raise AssertionError("an unknown shipped driver must be refused")
            except Exception as e:
                assert "no shipped driver" in str(e)
            own = call("customize_shipped_driver", "stages")
            assert own == "devices/elliptec.py" and (workspace / "devices" / "elliptec.py").exists()
            assert json.loads((workspace / "devices.json").read_text())["devices"]["stages"]["file"] == "devices/elliptec.py"
            lab.stages.wait_ready(60)
    finally:
        stop_server(process, log, workspace, url)
