"""Loading a Python file of the workspace (a device, a procedure) as a module."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

from .errors import SchemaError


def load_file(path: str | Path, module_name: str) -> ModuleType:
    """Runs the file as a module and returns it.

    The source is compiled each time, and no bytecode cache is read or written: Python decides whether a cached copy is still good by the
    modification time of the file in whole seconds and its size, so a file that is saved twice within a second, with a change that keeps
    its length, would run as it was before. A device file is small and loaded once per start: the cache would buy nothing.
    """
    file = Path(path).resolve()
    spec = importlib.util.spec_from_file_location(module_name, file)
    if spec is None or spec.loader is None:
        raise SchemaError(f"Cannot load {path}")
    folder = str(file.parent)
    # the file may import a helper next to it, but an installed library comes first: a driver named like the library it uses (elliptec.py
    # importing elliptec) would otherwise import itself
    if folder not in sys.path:
        sys.path.append(folder)
    sys.meta_path.insert(0, _NotItself(file))
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    code = compile(file.read_bytes(), str(file), "exec")  # bytes: the encoding line of the file is honoured
    exec(code, module.__dict__)
    return module


class _NotItself:
    """Keeps a file from being imported under the name of the library it is named after: `import elliptec` in elliptec.py finds the installed
    library, or fails with a message that says what to do, instead of running the device file again as a module of its own."""

    def __init__(self, file: Path):
        self.file = file

    def find_spec(self, name, path=None, target=None):
        if path is not None or name != self.file.stem:
            return None
        folder = str(self.file.parent)
        spec = importlib.machinery.PathFinder.find_spec(name, [p for p in sys.path if p != folder])
        if spec is None:
            raise ModuleNotFoundError(
                f"No module named '{name}': the library is not installed in the device's environment (only this file, {self.file.name}, has that name). "
                f"Name it in the file's header (# dependencies = [\"...\"]), or see 'Vendor libraries' in the guide for one that is not on PyPI.",
                name=name,
            )
        return spec
