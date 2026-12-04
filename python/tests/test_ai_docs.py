"""The guides for AI assistants (docs/ai): their examples must be real, and the server must hand them out (MCP get_docs, skills)."""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOPICS = sorted((ROOT / "docs" / "ai").glob("*.md"))


def blocks(text: str, lang: str):
    return re.findall(rf"```{lang}\n(.*?)```", text, re.S)


def test_every_topic_has_a_description():
    assert {p.stem for p in TOPICS} == {"overview", "device", "profiles", "service", "procedure", "widget", "script"}
    for p in TOPICS:
        assert re.match(r"---\ndescription: .+\n---\n", p.read_text()), p


def test_python_examples_parse_and_use_real_names():
    import laborchestra
    for p in TOPICS:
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
