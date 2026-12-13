"""The Python drivers that ship with LabOrchestra are offered by "Add device", named by "driver" like C# drivers and used from where they are; a copy
into the workspace is a choice."""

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
            names = {d["name"]: d for d in call("list_shipped_drivers")}
            assert {"thorlabs_elliptec", "scpi_frequency_generator"} <= set(names) and "elliptec" not in names  # old names are not offered
            elliptec = names["thorlabs_elliptec"]  # title, maker and the docstring's first line, for the Add device list
            assert "Elliptec" in elliptec["title"] and elliptec["maker"] == "Thorlabs" and "serial bus" in elliptec["doc"]
            assert names["scpi_frequency_generator"]["maker"] is None
            plugins = call("list_plugins")["plugins"]
            assert plugins and all(p["builtin"] for p in plugins)  # the server's own plugins/ folder: shown as "come with LabOrchestra", not as the lab's plugins
            # "driver" names C# drivers and shipped Python drivers alike, so no name may be both
            assert not set(names) & {d["driver"] for d in call("list_drivers")}
            schema = call("describe_driver", "thorlabs_elliptec")
            assert schema.get("class") == "ThorlabsElliptec" and call("describe_device_file", "shipped:thorlabs_elliptec")["class"] == "ThorlabsElliptec"
            options = {o["name"]: o for o in schema["config"]}
            assert options["port"]["choices"] == "serial_ports" and "choices" not in options["poll_s"]  # the dialog offers the serial ports for "port"
            ports = call("list_serial_ports")
            assert isinstance(ports, list) and all(set(p) == {"value", "label"} for p in ports)
            call("add_device", "stages", {"driver": "thorlabs_elliptec", "config": {"simulate": True}})
            assert json.loads((workspace / "devices.json").read_text())["devices"]["stages"] == {"driver": "thorlabs_elliptec", "config": {"simulate": True}}
            assert not (workspace / "devices").exists()  # nothing was copied
            # a devices.json written before the drivers and their options were renamed keeps working: the old names are read as the new ones and saved so
            call("add_device", "old_stages", {"file": "shipped:elliptec", "config": {"simulate": True, "poll_seconds": 30}})
            call("add_device", "old_camera", {"driver": "gentl", "config": {"producer": str(tmp_path / "missing.cti")}})
            saved = json.loads((workspace / "devices.json").read_text())["devices"]
            assert saved["old_stages"] == {"driver": "thorlabs_elliptec", "config": {"simulate": True, "poll_s": 30}} and saved["old_camera"]["driver"] == "genicam_camera"
            lab.old_stages.wait_ready(60)
            call("remove_device", "old_stages")
            call("remove_device", "old_camera")
            lab.stages.wait_ready(60)
            assert call("list_devices")["stages"]["file_missing"] is False
            try:
                call("add_device", "bad", {"driver": "nothing_here"})
                raise AssertionError("an unknown driver must be refused")
            except Exception as e:
                assert "no driver 'nothing_here'" in str(e)
            own = call("customize_shipped_driver", "stages")
            assert own == "devices/thorlabs_elliptec.py" and (workspace / "devices" / "thorlabs_elliptec.py").exists()
            assert json.loads((workspace / "devices.json").read_text())["devices"]["stages"]["file"] == "devices/thorlabs_elliptec.py"
            lab.stages.wait_ready(60)
    finally:
        stop_server(process, log, workspace, url)
