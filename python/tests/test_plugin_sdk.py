"""A plugin and the SDK it was built against: plugins are built on their own, so their SDK and the server's get out of step. The server has
to say which plugins do not fit, why, and which devices that stops, also before an update (the check that the tray app runs)."""

import json
import shutil
import subprocess
import sys

import pytest

import laborchestra
from helpers import DOTNET, PASSPHRASE, ROOT, free_port, launch, stop_server, wait_for
from test_tray import built  # noqa: F401  (a fixture)
from test_updates import preflight

SDK = ROOT / "server" / "LabOrchestra.Sdk"

PLUGIN = """using LabOrchestra.Sdk;

namespace SomeLab;

public sealed class Options;
public sealed class State { public int Count { get; set; } }

[Driver("lab_camera", Description = "a plugin of somebody's own")]
public sealed class Camera : Device<Options, State>
{
	[Action] public void Take() => Update(s => s.Count++);
}
"""


def build(project, *more):
    done = subprocess.run([DOTNET, "build", str(project), "-c", "Release", "-v", "q", "--nologo", *more], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.fixture(scope="module")
def plugin_for(tmp_path_factory):
    """Builds the same plugin against an SDK of some version, as somebody would have done at the time of that SDK."""
    made = {}

    def make(sdk_version):
        if sdk_version not in made:
            folder = tmp_path_factory.mktemp(f"sdk-{sdk_version}")
            build(SDK, f"-p:Version={sdk_version}", "--artifacts-path", str(folder / "sdk"))
            reference = next((folder / "sdk" / "bin").rglob("LabOrchestra.Sdk.dll"))
            (folder / "plugin").mkdir()
            (folder / "plugin" / "Camera.cs").write_text(PLUGIN)
            (folder / "plugin" / "SomeLab.Camera.csproj").write_text(f"""<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup><TargetFramework>net11.0</TargetFramework><Nullable>enable</Nullable><ImplicitUsings>enable</ImplicitUsings></PropertyGroup>
  <ItemGroup>
    <Reference Include="LabOrchestra.Sdk"><HintPath>{reference}</HintPath><Private>false</Private></Reference>
    <PackageReference Include="Microsoft.Extensions.Logging.Abstractions" Version="11.0.*-*" />
  </ItemGroup>
</Project>""")
            build(folder / "plugin" / "SomeLab.Camera.csproj")
            made[sdk_version] = folder / "plugin" / "bin" / "Release" / "net11.0" / "SomeLab.Camera.dll"
        return made[sdk_version]

    return make


def sdk_version():
    text = (SDK / "LabOrchestra.Sdk.csproj").read_text()
    return tuple(int(x) for x in text.split("<Version>")[1].split("<")[0].split("."))


def workspace_with(folder, plugin):
    workspace = folder / "ws"
    (workspace / "plugins").mkdir(parents=True)
    shutil.copy(plugin, workspace / "plugins" / plugin.name)
    (workspace / "devices.json").write_text(json.dumps({"version": 1, "devices": {"camera": {"driver": "lab_camera"}}}))
    config = folder / "config.json"
    config.write_text(json.dumps({"version": 1, "workspace": "ws", "data_dir": "data", "urls": f"http://127.0.0.1:{free_port()}"}))
    return config


def test_a_plugin_built_for_this_sdk_works(built, plugin_for, tmp_path):  # noqa: F811
    major, minor, _ = sdk_version()
    assert preflight(workspace_with(tmp_path, plugin_for(f"{major}.{minor}.0"))) == {}


@pytest.mark.parametrize("which, says", [
    ("older_major", "does not work until it is rebuilt for SDK"),
    ("newer_major", "does not work until LabOrchestra is updated"),
    ("newer_minor", "does not work until LabOrchestra is updated"),
])
def test_a_plugin_that_does_not_fit_is_named_with_the_devices_it_stops_and_why(built, plugin_for, tmp_path, which, says):  # noqa: F811
    major, minor, _ = sdk_version()
    version = {"older_major": f"{major - 1}.7.0", "newer_major": f"{major + 1}.0.0", "newer_minor": f"{major}.{minor + 1}.0"}[which]
    problems = preflight(workspace_with(tmp_path, plugin_for(version)))
    # what the tray app shows before an update: the plugin, and the device that needs it
    assert set(problems) == {"plugin:SomeLab.Camera.dll", "device:camera"}, problems
    for message in problems.values():
        assert "SomeLab.Camera.dll" in message and says in message, message
    assert problems["device:camera"].startswith("The driver 'lab_camera' cannot be used.")


def test_the_running_server_starts_all_the_same_and_the_device_says_why(built, plugin_for, tmp_path):  # noqa: F811
    major = sdk_version()[0]
    workspace_with(tmp_path, plugin_for(f"{major + 1}.0.0"))  # (newer than the server: .NET alone would fail to load it, with no reason)
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(tmp_path / "ws", tmp_path / "data", url)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            camera = lambda: lab._run(lab._async._hub.invoke("get_devices")).get("camera", {})
            wait_for(lambda: camera().get("error"), 60, "the device to say that it cannot start")
            assert "SomeLab.Camera.dll needs SDK" in camera()["error"]
    finally:
        stop_server(process, log, tmp_path / "ws", url)
