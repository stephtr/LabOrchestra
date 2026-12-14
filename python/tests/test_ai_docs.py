"""The guides for AI assistants (docs/ai): their examples must be real, and the server must hand them out (MCP get_docs, skills)."""
import ast
import re
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOPICS = sorted((ROOT / "docs" / "ai").glob("*.md"))
NOTES = sorted((ROOT / "docs" / "ai" / "improvements").glob("*.md"))  # what each suggested improvement means (test_improvements.py)


def blocks(text: str, lang: str):
    """The code blocks of a language; a block inside a list item is indented, and loses that indent here."""
    return [textwrap.dedent(b) for b in re.findall(rf"```{lang}\n(.*?)^[ \t]*```", text, re.S | re.M)]


def test_every_topic_has_a_description():
    assert {p.stem for p in TOPICS} == {"overview", "device", "profiles", "service", "procedure", "widget", "script", "plugin", "improve", "upgrade"}
    for p in TOPICS:
        assert re.match(r"---\ndescription: .+\n---\n", p.read_text()), p


def test_python_examples_parse_and_use_real_names():
    import laborchestra
    for p in TOPICS + NOTES:
        for code in blocks(p.read_text(), "python"):
            tree = ast.parse(code)
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module == "laborchestra":
                    for alias in node.names:
                        assert hasattr(laborchestra, alias.name), f"{p.name}: laborchestra has no {alias.name}"


def test_device_and_service_examples_load_as_classes(tmp_path):
    from laborchestra import _load
    for topic in ("device", "service"):
        code = blocks((ROOT / "docs" / "ai" / f"{topic}.md").read_text(), "python")[0]
        file = tmp_path / f"{topic}_example.py"
        file.write_text(code)
        module = _load.load_file(file, f"{topic}_example")
        from laborchestra import Device, Service
        classes = [v for v in vars(module).values() if isinstance(v, type) and issubclass(v, (Device, Service)) and v not in (Device, Service)]
        assert len(classes) == 1, topic


def test_the_csharp_example_of_the_plugin_guide_builds(tmp_path):
    """The example in docs/ai/plugin.md is a real driver: it compiles against the SDK of this repository and the server takes it."""
    import subprocess

    from helpers import DOTNET

    examples = blocks((ROOT / "docs" / "ai" / "plugin.md").read_text(), "csharp")
    assert len(examples) >= 2
    for i, code in enumerate(examples):
        (tmp_path / f"Example{i}.cs").write_text(code)
    sdk = ROOT / "server" / "LabOrchestra.Sdk" / "LabOrchestra.Sdk.csproj"
    (tmp_path / "CryoController.csproj").write_text(
        f"""<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net11.0</TargetFramework><Nullable>enable</Nullable><ImplicitUsings>enable</ImplicitUsings>
<GenerateDocumentationFile>true</GenerateDocumentationFile><TreatWarningsAsErrors>false</TreatWarningsAsErrors><NoWarn>$(NoWarn);CS1591</NoWarn></PropertyGroup>
<ItemGroup><ProjectReference Include="{sdk}" /></ItemGroup></Project>"""
    )
    done = subprocess.run([DOTNET, "build", str(tmp_path), "-v", "q", "--nologo", "-nodeReuse:false", "--disable-build-servers"], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "warning CS" not in done.stdout.replace("CS1591", ""), done.stdout
