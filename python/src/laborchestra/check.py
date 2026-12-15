"""``laborchestra check``: finds the mistakes in a device, service, procedure or widget file without hardware and without a running server.

    laborchestra check devices/gauge.py procedures/scan.py      these files
    laborchestra check                                         every file of the workspace (devices/, services/, procedures/, widgets/)
    laborchestra check --hook                                  for a Claude Code hook: reads the edited file from the hook's input

What it does with a Python file: it loads it as the server would (its top level runs, so a file must not open hardware when it is imported:
that belongs in ``connect``), then builds what the worker builds at registration: the schema of the device (names, options, actions, the
profiles it names and their actions, the keys it persists) or the form of each procedure (parameter types, events). It adds a few checks of
its own: a procedure calling a device it does not declare, ``asyncio.sleep``/``time.sleep`` in a procedure (a pause would not stop the
clock), an initial state that is too large or does not fit a profile. A widget is built with esbuild as the server builds it.

A file with its own dependencies (a ``# /// script`` header) is checked with them: uv installs those that this Python lacks into a folder of
their own (kept for the next check), so that a library missing from the developer's own Python is not reported as a mistake of the file.

Exit code 0: nothing wrong (notes may be printed); 1: a mistake was found; 2: no workspace found, or with ``--hook`` a mistake, printed for
the AI assistant to read.
"""

from __future__ import annotations

import argparse
import ast
import copy
import io
import json
import os
import re
import shutil
import subprocess
import sys
import traceback
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass, field
from pathlib import Path


FOLDERS = ("devices", "services", "procedures", "widgets")


@dataclass
class Problem:
    level: str  # "error", "warning" or "note"
    message: str
    line: int | None = None

    def as_dict(self) -> dict:
        return {"level": self.level, "message": self.message, **({"line": self.line} if self.line else {})}


@dataclass
class Result:
    file: str
    kind: str = "unknown"  # device, service, procedure, widget
    summary: str = ""
    problems: list[Problem] = field(default_factory=list)
    checked: bool = True  # False: it could not be checked (a widget without esbuild), so it is not "ok" either

    @property
    def ok(self) -> bool:
        return not any(p.level == "error" for p in self.problems)

    def add(self, level: str, message: str, line: int | None = None) -> None:
        self.problems.append(Problem(level, message, line))

    def as_dict(self) -> dict:
        return {"file": self.file, "kind": self.kind, "ok": self.ok, "checked": self.checked, "summary": self.summary, "problems": [p.as_dict() for p in self.problems]}


# --- the workspace ---------------------------------------------------------------------------------------------------------------------------
def find_workspace(start: Path) -> Path | None:
    """The folder with devices.json at or above ``start`` (a file or a folder)."""
    for folder in [start, *start.parents] if start.is_dir() else start.parents:
        if (folder / "devices.json").is_file():
            return folder
    return None


def declared_devices(workspace: Path | None) -> set[str] | None:
    if workspace is None:
        return None
    try:
        return set((json.loads((workspace / "devices.json").read_text("utf-8")).get("devices") or {}).keys())
    except (OSError, json.JSONDecodeError, AttributeError):
        return None


def workspace_files(workspace: Path) -> list[Path]:
    files = []
    for folder in FOLDERS:
        base = workspace / folder
        if not base.is_dir():
            continue
        pattern = "*.tsx" if folder == "widgets" else "*.py"
        files += sorted(p for p in base.glob(pattern) if not p.name.startswith("_"))
        if folder == "widgets":
            files += sorted(p / "index.tsx" for p in base.iterdir() if (p / "index.tsx").is_file())
    return files


# --- dependencies of a file (PEP 723) --------------------------------------------------------------------------------------------------------
_SCRIPT = re.compile(r"(?m)^# /// script\s*$\n((?:^#(?:| .*)$\n)+?)^# ///\s*$")


def script_metadata(text: str) -> dict:
    match = _SCRIPT.search(text)
    if not match:
        return {}
    import tomllib

    body = "".join(line[2:] if line.startswith("# ") else line[1:] for line in match.group(1).splitlines(keepends=True))
    try:
        return tomllib.loads(body)
    except tomllib.TOMLDecodeError:
        return {}


def dependency_folder(dependencies: list[str], workspace: Path | None = None) -> Path:
    """A folder with the file's dependencies for this Python, installed once by uv (``uv pip install --target``) and kept in the temporary folder;
    the check puts it on ``sys.path``. Raises RuntimeError with uv's reason when they cannot be installed, or when there is no uv."""
    import hashlib
    import tempfile

    uv = os.environ.get("LABORCHESTRA_UV") or shutil.which("uv")
    if not uv:
        raise RuntimeError("uv was not found (--uv, LABORCHESTRA_UV, or on the PATH)")
    vendor = workspace / "vendor" if workspace and (workspace / "vendor").is_dir() else None  # as the server: libraries that are not on PyPI
    if workspace:  # a relative path is one of the workspace, as for the server
        dependencies = [str((workspace / d).resolve()) if not Path(d).is_absolute() and "://" not in d and "@" not in d and (d.startswith(".") or "/" in d or "\\" in d) else d for d in dependencies]
    listing = sorted(f"{f.name}:{f.stat().st_size}:{f.stat().st_mtime_ns}" for f in vendor.iterdir() if f.is_file()) if vendor else []
    key = hashlib.sha256(json.dumps([sys.executable, sys.version, sorted(dependencies), listing]).encode()).hexdigest()[:16]
    folder = Path(tempfile.gettempdir()) / "laborchestra-check" / key
    if (folder / ".complete").is_file():
        return folder
    shutil.rmtree(folder, ignore_errors=True)
    done = subprocess.run([uv, "pip", "install", "--quiet", "--python", sys.executable, "--target", str(folder), *(["--find-links", str(vendor)] if vendor else []), *dependencies], capture_output=True, text=True)
    if done.returncode != 0:
        lines = [line for line in (done.stderr or done.stdout).strip().splitlines() if line.strip()]
        raise RuntimeError(lines[-1].strip() if lines else f"uv failed ({done.returncode})")
    (folder / ".complete").write_text("")
    return folder


# --- Python files ----------------------------------------------------------------------------------------------------------------------------
def _line_in(error: BaseException, path: Path) -> int | None:
    """The line of the file where an exception happened (the last frame in it), or of a syntax error."""
    if isinstance(error, SyntaxError) and error.filename and Path(error.filename).resolve() == path.resolve():
        return error.lineno
    line = None
    for frame in traceback.extract_tb(error.__traceback__):
        if frame.filename and Path(frame.filename).resolve() == path.resolve():
            line = frame.lineno
    return line


def _load(path: Path, result: Result):
    """Runs the file as the server does; None and an error when that fails."""
    from ._load import load_file

    captured = io.StringIO()
    try:
        with redirect_stdout(captured), redirect_stderr(captured):
            return load_file(path, f"lab_check_{re.sub(r'\W', '_', path.stem)}")
    except SystemExit as e:
        result.add("error", f"The file calls exit({e.code}) when it is loaded")
    except BaseException as e:  # whatever the file raises is a finding, not a crash of the check
        if isinstance(e, ModuleNotFoundError):
            result.add("error", f"{type(e).__name__}: {e}. If it is a library the file needs, name it in a '# /// script' header "
                       f"(dependencies = [\"{(e.name or '').split('.')[0]}\"]): the server installs what that lists", _line_in(e, path))
        else:
            result.add("error", f"Loading the file fails: {type(e).__name__}: {e}", _line_in(e, path))
    return None


def check_python(path: Path, result: Result, workspace: Path | None) -> None:
    from .device import Device
    from .procedures import describe

    module = _load(path, result)
    if module is None:
        return
    classes = [c for c in vars(module).values() if isinstance(c, type) and issubclass(c, Device) and c is not Device and c.__module__ == module.__name__ and not c.__name__.startswith("_")]
    procedures = [f for f in vars(module).values() if callable(f) and hasattr(f, "__lab_procedure__") and getattr(f, "__module__", None) == module.__name__]
    tree = ast.parse(path.read_text("utf-8"), str(path))
    if procedures:
        result.kind = "procedure"
        for fn in procedures:
            try:
                describe(fn)
            except Exception as e:
                result.add("error", f"The procedure {fn.__name__}: {type(e).__name__}: {e}")
        _check_procedure_source(tree, procedures, result, declared_devices(workspace))
        result.summary = ", ".join(f"procedure {f.__name__}" for f in procedures)
    if classes:
        if len(classes) > 1:
            result.add("error", f"The file defines {len(classes)} Device classes ({', '.join(c.__name__ for c in classes)}): a file is one device class; "
                       "put each device class in its own file; code they share can go into a module whose name starts with _ (devices/_common.py), which the devices import and which is not listed as a driver")
        for cls in classes:
            _check_device(cls, result)
    if not procedures and not classes:
        result.add("error", "The file has no Device class and no @procedure function")
    _check_later_imports(tree, path, result)
    _check_array_results(tree, path, result)


# actions of the shipped drivers whose result is an array: a numpy array in a script, so the file's environment needs numpy
ARRAY_ACTIONS = {"get_fft", "get_image"}


def _check_array_results(tree: ast.AST, path: Path, result: Result) -> None:
    """A file that calls an action returning an array must have numpy in its environment, and the server builds that from its header only:
    without it every such call fails (and only after the whole result came over the network). The editing environment may have numpy anyway,
    so this looks at the header, not at what can be imported here."""
    dependencies = script_metadata(path.read_text("utf-8", errors="replace")).get("dependencies") or []
    if any(re.split(r"[<>=!~;\[ ]", d.strip(), maxsplit=1)[0].lower() == "numpy" for d in dependencies):
        return
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ARRAY_ACTIONS:
            result.add("warning", f"{node.func.attr}() returns a numpy array, and numpy is not in the file's header: every call would fail with an ImportError. "
                       'Add it: # dependencies = ["numpy"]', node.lineno)
            return


def _check_later_imports(tree: ast.AST, path: Path, result: Result) -> None:
    """Imports inside functions (a driver imports its library in connect, which only runs on real hardware): loading the file does not run
    them, so a library that is missing would only show on the lab computer."""
    import importlib.util

    top = {id(n) for n in getattr(tree, "body", [])}
    # an import that is allowed to fail (try: import x / except ImportError) is the file's own choice
    for t in ast.walk(tree):
        if isinstance(t, ast.Try) and any(h.type is None or "Error" in ast.unparse(h.type) or "Exception" in ast.unparse(h.type) for h in t.handlers):
            top.update(id(n) for b in t.body for n in ast.walk(b))
    seen: set[str] = set()
    for node in ast.walk(tree):
        if id(node) in top:
            continue
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module]
        else:
            continue
        for name in names:
            root = name.split(".")[0]
            if root in seen or root in sys.stdlib_module_names or root == "laborchestra":
                continue
            seen.add(root)
            try:
                found = importlib.util.find_spec(root) is not None
            except (ImportError, ValueError):
                found = False
            if not found:
                result.add("warning", f"It imports {root} (inside a function, so only when that runs, e.g. on real hardware), which is not installed. "
                           "Name it in the file's header (# dependencies = [...]); a vendor library that is not on PyPI goes into the workspace's vendor/ folder", node.lineno)


def _check_device(cls, result: Result) -> None:
    from ._channels import name_channels
    from ._improvements import find as find_improvements
    from ._schema import action_methods, config_options, state_size_problems, validate_state
    from .device import Device, parts
    from .errors import SchemaError
    from .profiles import check_state, device_profiles
    from .worker import build_schema

    result.kind = getattr(cls, "kind", "device")
    try:
        actions = action_methods(cls)
        schema = build_schema("check", cls, actions)
    except (SchemaError, TypeError, ValueError) as e:
        result.add("error", f"{cls.__name__}: {e}")
        return
    initial = {**dict(cls.state), **{mount: copy.deepcopy(type(part)._initial_state) for mount, part in parts(cls).items()}}  # as the device starts
    try:
        validate_state(initial)
    except (SchemaError, TypeError, ValueError) as e:
        result.add("error", f"{cls.__name__}: the initial state: {e}")
    for problem in state_size_problems(initial):
        result.add("error", f"{cls.__name__}: the initial state is too large: {problem}. A series belongs behind an @action, not in the state")
    named = copy.deepcopy(initial)
    for problem in name_channels(named, getattr(cls, "channel_names", None), set(actions)):  # the worker adds the names before anything leaves it
        result.add("error", f"{cls.__name__}: channel_names: {problem}")
    _check_channel_parameters(cls, actions, initial, result)
    claimed: dict[str, list[str]] = {}
    for profile in device_profiles(cls):
        claimed.setdefault(profile.name, []).append(profile.mount or "the device itself")
    for profile_name, places in claimed.items():
        if len(places) > 1:  # widgets and the picker find a profile once per device: the second is never shown
            result.add("warning", f"{cls.__name__}: the profile {profile_name} is declared {len(places)} times ({', '.join(places)}). The dashboard's "
                       "widgets show only the first: make it one part with several channels")
    for profile in device_profiles(cls):
        problems = check_state(profile, named)
        if problems and cls.state:
            result.add("note", f"{cls.__name__}: the initial state does not fit {profile.name} yet ({'; '.join(problems[:3])}). "
                       "That is fine if connect() fills it in; the server checks every state the device sends")
    try:
        json.dumps(cls.state)
    except (TypeError, ValueError) as e:
        result.add("error", f"{cls.__name__}: the initial state is not JSON: {e}")
    names = {o["name"] for o in config_options(cls, Device)}
    if "simulate" not in names and result.kind != "service":
        result.add("note", f"{cls.__name__}: no option 'simulate': a device that can run without its instrument is easier to try and to test")
    for item in find_improvements(cls, schema["config"])[0]:
        result.add("note", f"{cls.__name__}: improvement {item['id']}: {item['reason']}")
    profiles = ", ".join(p["name"] for p in schema["profiles"])
    on_channel = [a["name"] for a in schema["actions"] if a.get("of_channel")]
    result.summary = (f"{result.kind} {cls.__name__}: {len(schema['actions'])} actions, {len(schema['config'])} options"
                      + (f", fits {profiles}" if profiles else "")
                      + (f"; of one channel (called on it, lab.<device>.<channel>.<action>): {', '.join(on_channel)}" if on_channel else ""))


#: First parameters that look like a channel under another name: the framework knows a channel action only by ``channel``.
_LIKE_CHANNEL = {"ch", "chan", "channel_index", "channel_number"}  # only names that can mean nothing else (an axis or an index may be anything)


def _check_channel_parameters(cls: type, actions: dict, initial: dict, result: "Result") -> None:
    """The two ways the ``channel`` convention goes wrong: an action that takes ``channel`` where its class has no channels (it can never
    be called: the server looks for the channel in a list that is not there), and a first parameter that looks like a channel under
    another name (the action is no channel action, so ``lab.<device>.<channel>.<action>`` does not offer it)."""
    import inspect

    for name, fn in actions.items():
        mount, dot, short = name.rpartition(".")
        owner = initial.get(mount) if dot else initial
        where = f"{cls.__name__}.{mount}" if dot else cls.__name__
        params = list(inspect.signature(fn).parameters)[1:]
        has_list = isinstance(owner, dict) and "channels" in owner
        if params[:1] == ["channel"] and not has_list:
            result.add("warning", f"{where}.{short}: its first parameter 'channel' makes it an action of one channel, but {where} has no 'channels' "
                       "in its state, so it cannot be called. Give the state a 'channels' list (it may start empty), or call the parameter by what it is")
        elif params[:1] and params[0] in _LIKE_CHANNEL and has_list:
            result.add("note", f"{where}.{short}: its first parameter '{params[0]}' looks like a channel; only a parameter called 'channel' makes "
                       f"it an action of one channel (lab.<device>.<channel>.{short}(...)). As it is, it is an ordinary argument")


def _procedure_own() -> set[str]:
    """What a procedure's ``lab`` has besides its devices."""
    from .procedures import Run

    return {n for n in dir(Run) if not n.startswith("_")} | {"raw", "params", "name", "run_id"}


def _check_procedure_source(tree: ast.AST, procedures: list, result: Result, configured: set[str] | None) -> None:
    by_name = {f.__name__: f for f in procedures}
    for node in ast.walk(tree):
        if not isinstance(node, ast.AsyncFunctionDef) or node.name not in by_name:
            continue
        declared = set(by_name[node.name].__lab_procedure__["devices"])
        lab = node.args.args[0].arg if node.args.args else "lab"
        reported: set[str] = set()
        own = _procedure_own()
        for inner in ast.walk(node):
            device = None
            if isinstance(inner, ast.Attribute) and isinstance(inner.value, ast.Name) and inner.value.id == lab and inner.attr not in own:
                device = inner.attr
            if device and device not in declared and device not in reported:
                reported.add(device)
                result.add("error", f"The procedure {node.name} uses lab.{device} but does not declare it: @procedure(devices=[..., \"{device}\"]); a run may call only its declared devices", inner.lineno)
            if (isinstance(inner, ast.Call) and isinstance(inner.func, ast.Attribute) and inner.func.attr == "sleep" and isinstance(inner.func.value, ast.Name)
                    and inner.func.value.id in ("asyncio", "time")):
                result.add("warning", f"The procedure {node.name} calls {inner.func.value.id}.sleep: use await {lab}.sleep(...), so that a pause stops the clock and an abort is not held up", inner.lineno)
        if configured is not None:
            for device in sorted(declared - configured):
                result.add("warning", f"The procedure {node.name} declares the device '{device}', which devices.json does not have", node.lineno)


# --- widgets ---------------------------------------------------------------------------------------------------------------------------------
_EXTERNALS = ["react", "react/jsx-runtime", "react-dom", "react-dom/client", "@laborchestra/widget"]


def find_esbuild() -> str | None:
    found = os.environ.get("LABORCHESTRA_ESBUILD") or shutil.which("esbuild")
    if found:
        return found
    here = Path(__file__).resolve()
    for folder in here.parents:  # a checkout: the client's own
        candidate = folder / "client" / "node_modules" / ".bin" / ("esbuild.cmd" if os.name == "nt" else "esbuild")
        if candidate.is_file():
            return str(candidate)
    return None


def check_widget(path: Path, result: Result) -> None:
    result.kind = "widget"
    esbuild = find_esbuild()
    if not esbuild:
        result.checked = False
        result.add("note", "Not built, so not checked: esbuild was not found (--esbuild, LABORCHESTRA_ESBUILD, the server's tools in .laborchestra/tools.json, "
                   "or on the PATH). The server builds it and shows a mistake in the widget's place")
        return
    command = [esbuild, str(path), "--bundle", "--format=esm", "--jsx=automatic", "--target=es2022", "--log-level=error", "--color=false", *[f"--external:{e}" for e in _EXTERNALS]]
    done = subprocess.run(command, capture_output=True, text=True)
    if done.returncode != 0:
        message = (done.stderr or done.stdout).strip()
        message = message.split("\n    at ")[0]  # the message, not the Node stack after it
        line = re.search(r":(\d+):\d+:", message)
        result.add("error", f"It does not build: {message}", int(line.group(1)) if line else None)
        return
    code = done.stdout
    if not re.search(r"export\s*\{[^}]*\bas default\b|export default", code):
        result.add("error", "It has no default export: export default function MyWidget({ id, device, info, props }) { ... }")
    if not re.search(r"export\s*\{[^}]*\bmeta\b|export (const|let|var) meta\b", code):
        result.add("error", "It has no meta: export const meta = { title: '...', size: 'S' }")
    result.summary = f"widget, {len(code) // 1024 + 1} KB built"


# --- one file --------------------------------------------------------------------------------------------------------------------------------
def use_workspace_tools(workspace: Path | None) -> None:
    """The uv and esbuild of the server that runs this workspace (it writes .laborchestra/tools.json), unless given otherwise."""
    if workspace is None:
        return
    try:
        tools = json.loads((workspace / ".laborchestra" / "tools.json").read_text("utf-8"))
    except (OSError, ValueError):
        return
    for name, variable in (("uv", "LABORCHESTRA_UV"), ("esbuild", "LABORCHESTRA_ESBUILD")):
        if isinstance(tools.get(name), str) and Path(tools[name]).is_file():
            os.environ.setdefault(variable, tools[name])


def check_file(path: Path, workspace: Path | None) -> Result:
    use_workspace_tools(workspace)
    shown = os.path.relpath(path, workspace) if workspace and path.resolve().is_relative_to(workspace.resolve()) else str(path)
    result = Result(shown.replace(os.sep, "/"))
    if not path.is_file():
        result.add("error", "There is no such file")
        return result
    if path.suffix == ".tsx":
        check_widget(path, result)
        return result
    if path.suffix != ".py":
        result.add("error", "Only .py files (devices, services, procedures) and .tsx files (widgets) can be checked")
        return result
    metadata = script_metadata(path.read_text("utf-8", errors="replace"))
    missing = [d for d in metadata.get("dependencies") or [] if not _installed(d)]
    if missing:
        try:
            folder = str(dependency_folder(missing, workspace))
            if folder not in sys.path:
                sys.path.insert(0, folder)
                import importlib

                importlib.invalidate_caches()
        except RuntimeError as e:
            result.add("note", f"Its dependencies could not be installed ({', '.join(missing)}: {e}), so it is checked without them. A vendor library that is "
                       "not on PyPI goes into the workspace's vendor/ folder (its wheel, or its source folder or archive), where the server and this check find it")
    check_python(path, result, workspace)
    return result


def _installed(requirement: str) -> bool:
    from importlib.metadata import PackageNotFoundError, version

    name = re.split(r"[<>=!~;\[ ]", requirement.strip(), maxsplit=1)[0]
    try:
        version(name)
        return True
    except PackageNotFoundError:
        return False


# --- the command -----------------------------------------------------------------------------------------------------------------------------
def render(results: list[Result]) -> str:
    lines = []
    for r in results:
        lines.append(f"{r.file}: {('ok' if r.checked else 'NOT CHECKED') if r.ok else 'MISTAKES'}" + (f" ({r.summary})" if r.summary else ""))
        for p in r.problems:
            lines.append(f"  {r.file}{f':{p.line}' if p.line else ''}: {p.level}: {p.message}")
    return "\n".join(lines)


def build_parser(prog: str = "laborchestra check") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=prog, description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="*", help="files to check (default: every device, service, procedure and widget of the workspace)")
    parser.add_argument("--workspace", help="the workspace (default: the folder with devices.json at or above the file, or here)")
    parser.add_argument("--json", action="store_true", help="the result as JSON")
    parser.add_argument("--uv", help="the uv that makes the environment of a file with its own dependencies (or LABORCHESTRA_UV; default: on the PATH)")
    parser.add_argument("--esbuild", help="the esbuild that builds widgets (or LABORCHESTRA_ESBUILD; default: the server's, on the PATH)")
    parser.add_argument("--hook", action="store_true", help="for a Claude Code hook (PostToolUse): the file comes from the hook's input on stdin; "
                        "files that are not of a workspace are left alone; mistakes go to stderr with exit code 2")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.uv:
        os.environ["LABORCHESTRA_UV"] = args.uv
    if args.esbuild:
        os.environ["LABORCHESTRA_ESBUILD"] = args.esbuild
    if args.hook:
        return hook(sys.stdin.read())
    workspace = Path(args.workspace).resolve() if args.workspace else None
    if args.files:
        paths = [Path(f).resolve() for f in args.files]
    else:
        workspace = workspace or find_workspace(Path.cwd())
        if workspace is None:
            print("No workspace here (a folder with devices.json): name the files, or --workspace", file=sys.stderr)
            return 2
        paths = workspace_files(workspace)
    results = [check_file(p, workspace or find_workspace(p)) for p in paths]
    if args.json:
        print(json.dumps({"ok": all(r.ok for r in results), "files": [r.as_dict() for r in results]}, indent=2))
    else:
        print(render(results) if results else "Nothing to check")
    return 0 if all(r.ok for r in results) else 1


def hook(text: str) -> int:
    """A Claude Code hook: checks the file the tool wrote, if it belongs to a workspace; a mistake is printed for the assistant (exit 2)."""
    try:
        data = json.loads(text or "{}")
    except json.JSONDecodeError:
        return 0
    tool_input = data.get("tool_input") or {}
    name = tool_input.get("file_path") or tool_input.get("path") or tool_input.get("notebook_path")
    if not name:
        return 0
    path = Path(name)
    if not path.is_absolute() and data.get("cwd"):
        path = Path(data["cwd"]) / path
    workspace = find_workspace(path)
    if workspace is None or path.suffix not in (".py", ".tsx"):
        return 0
    relative = path.resolve().relative_to(workspace.resolve()).parts
    listed = {str((workspace / (d.get("file") or "")).resolve()) for d in _devices_json(workspace).values() if isinstance(d, dict) and d.get("file")}
    if not ((relative and relative[0] in FOLDERS) or str(path.resolve()) in listed):
        return 0
    result = check_file(path, workspace)
    if result.ok:
        return 0
    print(f"laborchestra check found mistakes:\n{render([result])}", file=sys.stderr)
    return 2


def _devices_json(workspace: Path) -> dict:
    try:
        return json.loads((workspace / "devices.json").read_text("utf-8")).get("devices") or {}
    except (OSError, json.JSONDecodeError, AttributeError):
        return {}


if __name__ == "__main__":
    sys.exit(main())
