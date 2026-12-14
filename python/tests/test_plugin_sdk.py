"""A plugin and the SDK it was built against: plugins are built on their own, so their SDK and the server's get out of step. The server has
to say which plugins do not fit, why, and which devices that stops, also before an update (the check that the tray app runs)."""

import json
import shutil
import subprocess
import sys

import pytest

import laborchestra
from helpers import DOTNET, PASSPHRASE, ROOT, build_server, free_port, launch, stop_server, wait_for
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
def built():
    """Only the server: the preflight is the server's (building the tray app here too collided with test_tray's build on Windows)."""
    build_server()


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
    major, minor, patch = sdk_version()
    assert preflight(workspace_with(tmp_path, plugin_for(f"{major}.{minor}.0"))) == {}


@pytest.mark.parametrize("which, says", [
    ("older_line", "does not work until it is rebuilt for SDK"),
    ("newer_line", "does not work until LabOrchestra is updated"),
    ("newer_within", "does not work until LabOrchestra is updated"),
])
def test_a_plugin_that_does_not_fit_is_named_with_the_devices_it_stops_and_why(built, plugin_for, tmp_path, which, says):  # noqa: F811
    major, minor, patch = sdk_version()
    # a line that keeps plugins working: a major from 1.0 on, a minor before (0.1 plugins do not load on 0.2); inside it, the newer part
    if major == 0:
        if which == "older_line" and minor == 0:
            pytest.skip("there is no line before 0.0")
        version = {"older_line": f"0.{minor - 1}.7", "newer_line": f"0.{minor + 1}.0", "newer_within": f"0.{minor}.{patch + 1}"}[which]
    else:
        version = {"older_line": f"{major - 1}.7.0", "newer_line": f"{major + 1}.0.0", "newer_within": f"{major}.{minor + 1}.0"}[which]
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
            camera = lambda: lab._run(lab._async._hub.invoke("list_devices")).get("camera", {})
            wait_for(lambda: camera().get("error"), 60, "the device to say that it cannot start")
            assert "SomeLab.Camera.dll needs SDK" in camera()["error"]
    finally:
        stop_server(process, log, tmp_path / "ws", url)


def test_a_plugin_builds_against_the_nuget_package_and_loads(built, tmp_path):  # noqa: F811
    """The package that is to be published: an author who has only it (no repository) can build a plugin, and the server takes it."""
    import zipfile

    feed = tmp_path / "feed"
    build(SDK.parent / "LabOrchestra.Sdk", "--no-incremental")
    done = subprocess.run([DOTNET, "pack", str(SDK), "-c", "Release", "-o", str(feed), "-v", "q", "--nologo"], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    package = next(feed.glob("LabOrchestra.Sdk.*.nupkg"))
    major, minor, patch = sdk_version()
    assert package.name == f"LabOrchestra.Sdk.{major}.{minor}.{patch}.nupkg"
    with zipfile.ZipFile(package) as z:
        names = z.namelist()
        spec = next(z.read(n).decode() for n in names if n.endswith(".nuspec"))
    assert any(n.endswith("lib/net11.0/LabOrchestra.Sdk.dll") for n in names) and "README.md" in names and any(n.endswith(".xml") for n in names)
    assert "<license type=\"expression\">Apache-2.0</license>" in spec and "<authors>LabOrchestra contributors</authors>" in spec
    assert "@" not in spec.split("<authors>")[0] + spec.split("</authors>")[1].split("<description>")[0]  # nobody's address in it

    project = tmp_path / "plugin"
    project.mkdir()
    (project / "SomeLab.Camera.csproj").write_text(f"""<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup><TargetFramework>net11.0</TargetFramework><Nullable>enable</Nullable><ImplicitUsings>enable</ImplicitUsings><RestoreSources>{feed};https://api.nuget.org/v3/index.json</RestoreSources></PropertyGroup>
  <ItemGroup><PackageReference Include="LabOrchestra.Sdk" Version="{major}.{minor}.{patch}" /></ItemGroup>
</Project>""")
    (project / "Camera.cs").write_text(PLUGIN)
    build(project / "SomeLab.Camera.csproj")
    plugin_dll = project / "bin" / "Release" / "net11.0" / "SomeLab.Camera.dll"
    assert plugin_dll.exists()
    config = workspace_with(tmp_path, plugin_dll)
    # a copy of the SDK may travel with a plugin (a package reference can copy it): the server uses its own, and the copy is no plugin
    package_copy = plugin_dll.parent / "LabOrchestra.Sdk.dll"
    if package_copy.exists():
        shutil.copy(package_copy, tmp_path / "ws" / "plugins" / "LabOrchestra.Sdk.dll")
    problems = preflight(config)
    assert problems == {}, problems


SCOPE = """using LabOrchestra.Sdk;
using LabOrchestra.Sdk.Oscilloscopes;

namespace SomeLab;

/// <summary>An oscilloscope of somebody's own: only the acquisition is written, the rest (FFT, display, recording, controls) comes with the SDK.</summary>
[Driver("lab_scope", Category = "oscilloscope", Widget = "oscilloscope")]
public sealed class Scope : OscilloscopeBase<OscilloscopeOptions>
{
	protected override int InitialChannelCount => 2;

	protected override Task OpenHardwareAsync(CancellationToken cancel)
	{
		Update(s => s.Channels[0].IsActive = true);
		return Task.CompletedTask;
	}

	protected override async Task AcquireAsync(AcquisitionSink sink, CancellationToken cancel)
	{
		var rate = Read(s => s.SampleRate);
		sink.Begin(1 / rate);
		var block = new float[4096];
		long position = 0;
		var clock = System.Diagnostics.Stopwatch.StartNew();
		while (!cancel.IsCancellationRequested)
		{
			for (var i = 0; i < block.Length; i++) block[i] = (float)(0.1 * Math.Sin(2 * Math.PI * 50e3 * (position + i) / rate));
			sink.Write(0, block);
			position += block.Length;
			var early = position / rate - clock.Elapsed.TotalSeconds;
			if (early > 0.001) await Task.Delay(TimeSpan.FromSeconds(early), cancel);
		}
	}
}
"""


def test_an_oscilloscope_of_its_own_builds_against_the_sdk_alone_and_shares_the_servers_fft(built, tmp_path):  # noqa: F811
    """OscilloscopeBase is part of the SDK: a third-party scope driver needs nothing but the SDK, and the server's pffft serves it too."""
    import os

    import numpy as np

    reference = ROOT / "server" / "LabOrchestra.Server" / "bin" / "Release" / "net11.0" / "LabOrchestra.Sdk.dll"
    project = tmp_path / "scope"
    project.mkdir()
    (project / "Scope.cs").write_text(SCOPE)
    (project / "SomeLab.Scope.csproj").write_text(f"""<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup><TargetFramework>net11.0</TargetFramework><Nullable>enable</Nullable><ImplicitUsings>enable</ImplicitUsings></PropertyGroup>
  <ItemGroup>
    <Reference Include="LabOrchestra.Sdk"><HintPath>{reference}</HintPath><Private>false</Private></Reference>
    <PackageReference Include="Microsoft.Extensions.Logging.Abstractions" Version="11.0.*-*" />
  </ItemGroup>
</Project>""")
    build(project / "SomeLab.Scope.csproj")
    workspace = tmp_path / "ws"
    (workspace / "plugins").mkdir(parents=True)
    shutil.copy(project / "bin" / "Release" / "net11.0" / "SomeLab.Scope.dll", workspace / "plugins")
    (workspace / "devices.json").write_text(json.dumps({"version": 1, "devices": {"scope": {"driver": "lab_scope"}}}))
    url = f"http://127.0.0.1:{free_port()}"
    process, log = launch(workspace, tmp_path / "data", url)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            wait_for(lambda: lab.scope.status in ("ready", "error"), 60, "the scope to start")
            assert lab.scope.status == "ready", lab.scope.error
            wait_for(lambda: lab.scope.state["is_running"], 20, "the scope to acquire")
            assert lab.scope.state["fft_engine"] == ("managed" if os.environ.get("LABORCHESTRA_MANAGED_FFT") else "pffft")
            wait_for(lambda: lab.scope.channels[0].get_fft(40e3, 60e3)[0].size, 15, "a spectrum")
            f, psd = lab.scope.channels[0].get_fft(40e3, 60e3)
            assert abs(f[int(np.argmax(psd))] - 50e3) <= 500
    finally:
        stop_server(process, log, workspace, url)
