"""Plugins while the server runs: one that appears is loaded and the devices that waited for it start; one that is built again is replaced (its
devices stop, the old code is freed, they start again); one that goes is unloaded. Real plugins, built with the .NET SDK, real server."""

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

import laborchestra
from helpers import CSPROJ, DOTNET, PASSPHRASE, build_server, free_port, launch, stop_server, wait_for

SDK_DLL = CSPROJ.parent / "bin" / "Release" / "net11.0" / "LabOrchestra.Sdk.dll"

CODE = """using LabOrchestra.Sdk;

namespace ReloadProbe;

public sealed class Options { public int Number { get; set; } = 1; }
public sealed class State { public int Version { get; set; } public int Ticks { get; set; } }

[Driver("reload_probe")]
public sealed class Probe : Device<Options, State>
{
	public override Task ConnectAsync(CancellationToken cancel) { Update(s => s.Version = VERSION); return Task.CompletedTask; }

	public override async Task RunAsync(CancellationToken cancel)
	{
		try { while (true) { await Task.Delay(200, cancel); Update(s => s.Ticks++); } }
		catch (OperationCanceledException) { }
	}

	[Action] public string Which() => "v" + VERSION;
}
"""

CSPROJ_TEXT = """<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup><TargetFramework>net11.0</TargetFramework><Nullable>enable</Nullable><ImplicitUsings>enable</ImplicitUsings><AssemblyName>ReloadProbe</AssemblyName></PropertyGroup>
  <ItemGroup>
    <Reference Include="LabOrchestra.Sdk"><HintPath>SDK</HintPath><Private>false</Private></Reference>
    <PackageReference Include="Microsoft.Extensions.Logging.Abstractions" Version="11.0.*-*" />
  </ItemGroup>
</Project>"""


class Plugin:
    """The source of a plugin that can be built again with another version number, into the plugin folder of a workspace."""

    def __init__(self, folder, output):
        self.folder, self.output = folder, output
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "ReloadProbe.csproj").write_text(CSPROJ_TEXT.replace("SDK", str(SDK_DLL)))

    def build(self, version, code=None):
        (self.folder / "Probe.cs").write_text((code or CODE).replace("VERSION", str(version)))
        done = subprocess.run([DOTNET, "build", str(self.folder / "ReloadProbe.csproj"), "-c", "Release", "-o", str(self.output), "-v", "q", "--nologo"], capture_output=True, text=True)
        assert done.returncode == 0, done.stdout + done.stderr


def sdk_package_version():
    """The SDK's version on NuGet, which a new plugin project refers to."""
    text = (Path(__file__).parents[2] / "server" / "LabOrchestra.Sdk" / "LabOrchestra.Sdk.csproj").read_text()
    return text.split("<PackageVersion>")[1].split("<")[0]


@pytest.fixture(scope="module")
def built():
    build_server()


def start(tmp_path, reload, built_plugin=None):
    workspace, data = tmp_path / "ws", tmp_path / "data"
    (workspace / "plugins").mkdir(parents=True)
    plugin = Plugin(tmp_path / "src", workspace / "plugins")
    if built_plugin:
        plugin.build(built_plugin)
    (workspace / "devices.json").write_text(json.dumps({"version": 1, "devices": {"probe": {"driver": "reload_probe"}}}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url, env={"LABORCHESTRA_PLUGIN_RELOAD": "true" if reload else "false"})
    return plugin, workspace, url, process, log


def test_a_plugin_that_appears_is_loaded_replaced_and_unloaded_while_the_server_runs(built, tmp_path):
    plugin, workspace, url, process, log = start(tmp_path, reload=True)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            call = lambda method, *args: lab._run(lab._async._hub.invoke(method, *args))
            device = lambda: call("list_devices")["probe"]
            wait_for(lambda: device()["status"] == "error", 30, "the device to say that it has no driver")
            assert "There is no driver 'reload_probe'" in device()["error"]

            plugin.build(1)  # new: loaded, and the device that waited for it starts, without a restart of the server
            wait_for(lambda: device()["status"] == "ready", 60, "the device to start with the new plugin")
            assert device()["state"]["version"] == 1 and lab.probe.which() == "v1"
            listed = {Path_(p["file"]): p for p in call("list_plugins")["plugins"]}
            assert listed["ReloadProbe.dll"]["drivers"] == ["reload_probe"] and listed["ReloadProbe.dll"]["reloadable"] is True
            assert not any(name.startswith("Microsoft.Extensions") for name in listed)  # a library of the plugin is no plugin
            first_generation = listed["ReloadProbe.dll"]["generation"]

            ticks = device()["state"]["ticks"]
            plugin.build(2)  # built again: replaced
            wait_for(lambda: device()["status"] == "ready" and device()["state"]["version"] == 2, 60, "the device to run the new version")
            assert lab.probe.which() == "v2"
            assert device()["state"]["ticks"] < ticks + 50  # a new device, not the old one that went on
            replaced = call("list_plugins")
            assert next(p for p in replaced["plugins"] if p["file"].endswith("ReloadProbe.dll"))["generation"] > first_generation
            assert replaced["still_loaded"] == 0, "the old code of the plugin was not freed: something still refers to it"

            plugin.build(3)  # and again: nothing piles up
            wait_for(lambda: device()["state"].get("version") == 3 and device()["status"] == "ready", 60, "the third version")
            assert call("list_plugins")["still_loaded"] == 0

            (workspace / "plugins" / "ReloadProbe.dll").unlink()  # removed: unloaded, its device says why it cannot run
            wait_for(lambda: device()["status"] == "error" and "There is no driver" in (device()["error"] or ""), 60, "the device to lose its driver")
            assert not any(p["file"].endswith("ReloadProbe.dll") for p in call("list_plugins")["plugins"])
            assert call("list_plugins")["still_loaded"] == 0

            (workspace / "plugins" / "Broken.dll").write_bytes(b"this is not a library")  # one that cannot be loaded is listed, with why
            wait_for(lambda: any(p["file"].endswith("Broken.dll") and p["problem"] for p in call("list_plugins")["plugins"]), 30, "the broken plugin to be listed")
    finally:
        print(stop_server(process, log, workspace, url))


def Path_(file):
    return file.replace("\\", "/").split("/")[-1]


def test_without_reloading_a_new_plugin_is_loaded_but_a_changed_one_waits_for_a_restart(built, tmp_path):
    plugin, workspace, url, process, log = start(tmp_path, reload=False)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            call = lambda method, *args: lab._run(lab._async._hub.invoke(method, *args))
            plugin.build(1)
            wait_for(lambda: call("list_devices")["probe"]["status"] == "ready", 60, "the new plugin to be loaded")
            assert next(p for p in call("list_plugins")["plugins"] if p["file"].endswith("ReloadProbe.dll"))["reloadable"] is False
            plugin.build(2)
            wait_for(lambda: "restart the server to use the new one" in (workspace / f"server-{url.rsplit(':', 1)[1]}.log").read_text(), 30, "the server to say that it needs a restart")
            assert lab.probe.which() == "v1"  # unchanged: loaded as it is, as before
    finally:
        print(stop_server(process, log, workspace, url))


def _error(fn):
    try:
        fn()
    except Exception as e:
        return str(e)
    return None


def test_a_new_plugin_project_builds_and_its_driver_is_there_at_once(built, tmp_path):
    workspace, data = tmp_path / "ws", tmp_path / "data"
    workspace.mkdir()
    (workspace / "devices.json").write_text(json.dumps({"version": 1, "devices": {}}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, data, url, env={"LABORCHESTRA_PLUGIN_RELOAD": "true"})
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            call = lambda method, *args: lab._run(lab._async._hub.invoke(method, *args))
            for bad in ("camera", "Bad Name", "1Camera", "Cam-era"):
                with pytest.raises(laborchestra.LabOrchestraError, match="named like a C# class"):
                    call("scaffold_plugin", bad)
            made = call("scaffold_plugin", "SmarActCamera")
            assert made["driver"] == "smar_act_camera" and made["path"].endswith("plugin_src/SmarActCamera".replace("/", __import__("os").sep))
            said = subprocess.run([sys.executable, "-m", "laborchestra.cli", "new", "plugin", "FromTheCommand", "--url", url, "--token", PASSPHRASE], capture_output=True, text=True)
            assert said.returncode == 0 and "FromTheCommand.csproj" in said.stdout and "dotnet build" in said.stdout, said.stdout + said.stderr
            with pytest.raises(laborchestra.LabOrchestraError, match="exists already"):
                call("scaffold_plugin", "SmarActCamera")  # never over what is there
            project = tmp_path / "ws" / "plugin_src" / "SmarActCamera"
            assert (project / "SmarActCamera.csproj").exists() and f"PackageReference Include=\"LabOrchestra.Sdk\" Version=\"{sdk_package_version()}\"" in (project / "SmarActCamera.csproj").read_text() and (project / ".vscode" / "launch.json").exists()
            for text in project.rglob("*"):  # nothing of the template is left unfilled
                if text.is_file() and text.suffix in (".cs", ".csproj", ".md", ".json"):
                    assert "{{" not in text.read_text(), text

            done = subprocess.run([DOTNET, "build", str(project), "-v", "q", "--nologo"], capture_output=True, text=True)  # as the README says
            assert done.returncode == 0, done.stdout + done.stderr
            assert (workspace / "plugins" / "SmarActCamera.dll").exists()
            wait_for(lambda: any(d["driver"] == "smar_act_camera" for d in call("list_drivers")), 60, "the driver of the new plugin, without a restart")

            lab.add_device("camera", driver="smar_act_camera")
            lab.camera.wait_ready(60)
            assert lab.camera.state["simulated"] is True
            lab.camera.set_value(2.5)
            assert lab.camera.state["value"] == pytest.approx(2.5, abs=0.1)
            actions = {a["name"]: a for a in lab.camera.schema["actions"]}  # the /// comments of the scaffold are the descriptions (the project writes the XML file)
            assert "long action" in actions["ramp"]["doc"] and "Interrupts a running ramp" in actions["stop_ramp"]["doc"], actions
            assert "{" not in lab.camera.schema["doc"] and lab.camera.schema["doc"].startswith("SmarActCamera")
            import threading

            result = []
            thread = threading.Thread(target=lambda: result.append(_error(lambda: lab.camera.ramp(1000.0, 5.0))))  # the example action can be interrupted by another
            thread.start()
            wait_for(lambda: lab.camera.state["value"] > 3.0 and lab.camera.state["value"] != 1000.0, 20, "the ramp to move")
            lab.camera.stop_ramp()
            thread.join(10)
            assert result and "was stopped" in result[0], result
            with_trace = [e for e in lab.camera.get_logs() if e.get("traceback")]
            assert with_trace and all(" in /" not in e["traceback"] and ":\\" not in e["traceback"] and ".cs:line" in e["traceback"] for e in with_trace), with_trace  # no paths of the building computer
    finally:
        print(stop_server(process, log, workspace, url))


POSITIONER = """using LabOrchestra.Sdk;

namespace ReloadProbe;

public sealed class Options { }
public sealed class Axis { public string Type { get; set; } = "linear"; UNIT public double? TargetPosition { get; set; } public double? ActualPosition { get; set; } public string Status { get; set; } = "ok"; }
public sealed class State { public List<Axis> Channels { get; set; } = new() { new() }; public int Version { get; set; } }

[Driver("reload_probe")]
[Profile("positioner", 1)]
public sealed class Probe : Device<Options, State>
{
	public override Task ConnectAsync(CancellationToken cancel) { Update(s => s.Version = VERSION); return Task.CompletedTask; }
	[Action] public void SetPosition(int channel, double position) => Update(s => s.Channels[channel].TargetPosition = position);
	[Action] public void Stop(int? channel = null) { }
}
"""


def test_a_csharp_device_is_checked_against_its_profile_and_the_report_ends_when_it_is_fixed(built, tmp_path):
    plugin, workspace, url, process, log = start(tmp_path, reload=True)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            call = lambda method, *args: lab._run(lab._async._hub.invoke(method, *args))
            plugin.build(1, POSITIONER.replace("UNIT", ""))  # no `unit` in the channel: not a Positioner
            wait_for(lambda: call("list_devices")["probe"]["status"] == "ready", 60, "the device to start")
            wait_for(lambda: any("does not fit the profile" in e["message"] and "channels[0].unit is missing" in e["message"] for e in lab.probe.get_logs()), 20, "the profile error in the log")
            plugin.build(2, POSITIONER.replace("UNIT", 'public string Unit { get; set; } = "um";'))  # fixed
            wait_for(lambda: call("list_devices")["probe"]["state"].get("version") == 2, 60, "the new version")
            time.sleep(1)
            assert sum("does not fit the profile" in e["message"] for e in lab.probe.get_logs()) == 1  # the fixed device says nothing more
    finally:
        print(stop_server(process, log, workspace, url))


LOSS = """using LabOrchestra.Sdk;

namespace ReloadProbe;

public sealed class Options { public string Switch { get; set; } = ""; }
public sealed class State { public int Ticks { get; set; } public int Connects { get; set; } }

[Driver("reload_probe")]
public sealed class Probe : Device<Options, State>
{
	// the instrument is "on" while the file exists; ConnectAsync throws while it is not (a lost link at the start), RunAsync reports a loss by itself
	public override Task ConnectAsync(CancellationToken cancel)
	{
		if (!File.Exists(Options.Switch)) throw new ConnectionLostException("Cannot connect to 10.0.0.9:5025: refused");
		Update(s => s.Connects++);
		return Task.CompletedTask;
	}

	public override async Task RunAsync(CancellationToken cancel)
	{
		try
		{
			while (true)
			{
				await Task.Delay(100, cancel);
				if (File.Exists(Options.Switch + ".cable")) Offline("cable pulled"); else Online();
				Update(s => s.Ticks++);
			}
		}
		catch (OperationCanceledException) { }
	}

	[Action] public double Value() => 1.5;
}

// no RunAsync: a loss is noticed by an action
[Driver("reload_probe_quiet")]
public sealed class Quiet : Device<Options, State>
{
	public override Task ConnectAsync(CancellationToken cancel)
	{
		if (!File.Exists(Options.Switch)) throw new ConnectionLostException("refused");
		return Task.CompletedTask;
	}

	[Action] public double Read() => File.Exists(Options.Switch) ? 2.5 : throw new ConnectionLostException("no answer");
}
"""


def test_a_csharp_device_that_loses_its_instrument_is_offline_and_comes_back_by_itself(built, tmp_path):
    plugin, workspace, url, process, log = start(tmp_path, reload=False)
    switch = tmp_path / "on"
    (workspace / "devices.json").write_text(json.dumps({"version": 1, "devices": {"probe": {"driver": "reload_probe", "config": {"switch": str(switch)}}, "quiet": {"driver": "reload_probe_quiet", "config": {"switch": str(switch)}}}}))
    plugin.build(1, LOSS)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            call = lambda method, *args: lab._run(lab._async._hub.invoke(method, *args))
            status = lambda: call("list_devices")["probe"]
            wait_for(lambda: status()["status"] == "offline", 60, "offline: the instrument is off when the device starts (a ConnectionLostException, not an error)")
            assert "refused" in status()["error"]
            switch.write_text("on")  # switched on: connected by itself
            wait_for(lambda: status()["status"] == "ready", 60, "ready once the instrument is on")
            assert lab.probe.value() == 1.5
            (tmp_path / "on.cable").write_text("pulled")  # a loss while running, reported with Offline()
            wait_for(lambda: status()["status"] == "offline" and status()["error"] == "cable pulled", 20, "offline by Offline()")
            with pytest.raises(laborchestra.RemoteError, match="offline: cable pulled"):
                lab.probe.value()
            (tmp_path / "on.cable").unlink()
            wait_for(lambda: status()["status"] == "ready", 20, "online again")
            # a device without RunAsync: the action that finds the instrument gone makes it offline, and it reconnects
            assert lab.quiet.read() == 2.5
            switch.unlink()
            with pytest.raises(ConnectionError, match="no answer"):
                lab.quiet.read()
            wait_for(lambda: call("list_devices")["quiet"]["status"] == "offline", 20, "offline after the action lost the instrument")
            switch.write_text("on")
            wait_for(lambda: call("list_devices")["quiet"]["status"] == "ready", 60, "reconnected by itself")
            assert lab.quiet.read() == 2.5
            assert not [e for e in lab.probe.get_logs() if e["level"] == "ERROR" and "no driver" not in e["message"]]  # (before the plugin appeared the driver was missing) a lost link is a warning, never an error of the driver
            assert not lab.get_logs("server", "ERROR"), "a refused call (the offline device above) is no error of the server"
    finally:
        print(stop_server(process, log, workspace, url))
