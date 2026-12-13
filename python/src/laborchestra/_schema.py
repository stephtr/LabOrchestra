"""Derive the public description of a device (options, actions, state) and enforce conventions."""

from __future__ import annotations

import inspect
import json
import re
import types
import typing
from typing import Any, Callable

from .errors import SchemaError

_SNAKE = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)*$")
RESERVED = frozenset({"state", "persist", "id", "lab", "log", "running", "lock", "widget", "profiles", "units", "kind", "channel_names", "option_choices"})
CHOICE_KINDS = frozenset({"serial_ports"})
MISSING = object()


def check_name(name: Any, what: str) -> None:
    if not isinstance(name, str) or not _SNAKE.match(name):
        raise SchemaError(f"{what} '{name}' must be snake_case (lowercase letters, digits, underscores)")


def _from_annotation(annotation: Any) -> str | None:
    if isinstance(annotation, str):
        parts = [p for p in annotation.replace(" ", "").split("|") if p != "None"]
        return parts[0] if len(parts) == 1 and parts[0] in ("bool", "int", "float", "str") else None
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        return _from_annotation(args[0]) if len(args) == 1 else None
    return annotation.__name__ if annotation in (bool, int, float, str) else None


def base_type(annotation: Any = MISSING, default: Any = MISSING) -> str:
    if annotation is not MISSING and annotation is not inspect.Parameter.empty:
        if found := _from_annotation(annotation):
            return found
    if default is not MISSING and default is not inspect.Parameter.empty:
        for python_type, name in ((bool, "bool"), (int, "int"), (float, "float"), (str, "str")):
            if isinstance(default, python_type):
                return name
    return "json"


def _json_default(value: Any) -> Any:
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return None


def config_options(cls: type, base: type) -> list[dict]:
    """Options are class attributes: annotated without default = required, with default = optional."""
    annotations: dict[str, Any] = {}
    defaults: dict[str, Any] = {}
    for klass in reversed(cls.__mro__):
        if klass is object or klass is base:
            continue
        annotations.update(inspect.get_annotations(klass))
        for name, value in vars(klass).items():
            if name.startswith("_") or name in RESERVED:
                continue
            if callable(value) or isinstance(value, (property, classmethod, staticmethod)):
                continue
            defaults[name] = value
    if getattr(cls, "kind", "device") not in ("device", "service"):
        raise SchemaError(f"'kind' is the framework's (\"device\", or \"service\" for a Service), not {getattr(cls, 'kind')!r}: give the option another name")
    # an option may be picked from a list the server makes when the device is added: option_choices = {"port": "serial_ports"}
    choices = dict(getattr(cls, "option_choices", None) or {})
    for name, kind in choices.items():
        if kind not in CHOICE_KINDS and not _is_lookup(cls, kind):
            raise SchemaError(
                f"option_choices['{name}'] is '{kind}': it is neither one of the lists that exist ({', '.join(sorted(CHOICE_KINDS))}) "
                f"nor the name of a @staticmethod or @classmethod of the class that returns the choices"
            )
    options = []
    for name in {**annotations, **defaults}:
        if name.startswith("_") or name in RESERVED:
            continue
        default = defaults.get(name, MISSING)
        check_name(name, "Option")
        option = {
            "name": name,
            "type": base_type(annotations.get(name, MISSING), default),
            "default": None if default is MISSING else _json_default(default),
            "required": default is MISSING,
        }
        if name in choices:
            option["choices"] = choices[name] if choices[name] in CHOICE_KINDS else "lookup"  # "lookup": the driver finds them (list_choices)
        options.append(option)
    # a device with channels can name them (the framework puts the names into the state, see Device.channel_names): no driver has to say so
    state = getattr(cls, "state", None)
    has_channels = isinstance(state, dict) and ("channels" in state or any(isinstance(v, dict) and "channels" in v for v in state.values()))  # also under a mount
    if has_channels and getattr(cls, "kind", "device") != "service" and not any(o["name"] == "channel_names" for o in options):
        options.append({"name": "channel_names", "type": "json", "default": _json_default(list(getattr(cls, "channel_names", []) or [])), "required": False})
    return options


def _is_lookup(cls: type, name: Any) -> bool:
    return isinstance(name, str) and isinstance(inspect.getattr_static(cls, name, None), (staticmethod, classmethod))


def list_choices(cls: type, option: str) -> list[dict[str, str]]:
    """What the driver offers for an option (``option_choices = {"serial": "find_units"}``): the lookup returns strings, ``(value, label)`` pairs
    or dicts with ``value`` and ``label``. It runs in the device's own environment, so it can use the vendor's library."""
    kind = (getattr(cls, "option_choices", None) or {}).get(option)
    if kind is None or kind in CHOICE_KINDS:
        raise SchemaError(f"The option '{option}' has no list of its own (option_choices = {{'{option}': 'name of a staticmethod'}} gives it one)")
    if not _is_lookup(cls, kind):
        raise SchemaError(f"option_choices['{option}'] is '{kind}', which is not a @staticmethod or @classmethod of the class")
    found = getattr(cls, kind)()
    if inspect.isawaitable(found):
        import asyncio

        found = asyncio.run(found)
    choices = []
    for item in found:
        if isinstance(item, dict):
            value, label = item["value"], item.get("label", item["value"])
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            value, label = item
        else:
            value = label = item
        choices.append({"value": str(value), "label": str(label)})
    return choices


def action_methods(cls: type) -> dict[str, Callable]:
    found = {}
    for name in dir(cls):
        if name.startswith("_"):
            continue
        value = inspect.getattr_static(cls, name)
        if inspect.isfunction(value) and getattr(value, "__lab_action__", False):
            check_name(name, "Action")
            found[name] = value
    return found


def _parameters(fn: Callable) -> list[inspect.Parameter]:
    params = list(inspect.signature(fn).parameters.values())[1:]  # without self
    for p in params:
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD, p.KEYWORD_ONLY):
            raise SchemaError(f"Action '{fn.__name__}': parameter '{p.name}' must be a plain positional parameter")
        check_name(p.name, f"Parameter of action '{fn.__name__}'")
    return params


def action_schema(name: str, fn: Callable) -> dict:
    params = [
        {
            "name": p.name,
            "type": base_type(p.annotation, p.default),
            "default": None if p.default is p.empty else _json_default(p.default),
            "required": p.default is p.empty,
        }
        for p in _parameters(fn)
    ]
    found = {"name": name, "doc": inspect.getdoc(fn), "params": params}
    channels = getattr(fn, "__lab_channels__", None)
    if channels is not None:
        if not params or params[0]["name"] != "channel":
            raise SchemaError(f"Action '{name}' names its channel list ({channels!r}) but has no first parameter 'channel'")
        found["channels"] = channels
    return found


def validate_state(value: Any, path: str = "state") -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            check_name(key, f"Key in {path}")
            validate_state(item, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for i, item in enumerate(value):
            validate_state(item, f"{path}[{i}]")


MAX_STATE_LIST = 500
MAX_STATE_VALUES = 20_000


def state_size_problems(state: Any) -> list[str]:
    """What makes a state too large to follow: a list of more than ``MAX_STATE_LIST`` elements (a history, a spectrum), or more than
    ``MAX_STATE_VALUES`` values in all. The text carries no counts, so that a list that grows is one problem, not a new one at every change."""
    problems: list[str] = []
    total = 0

    def walk(value: Any, path: str) -> None:
        nonlocal total
        total += 1
        if isinstance(value, dict):
            for key, item in value.items():
                walk(item, f"{path}.{key}" if path else str(key))
        elif isinstance(value, (list, tuple)):
            if len(value) > MAX_STATE_LIST:
                problems.append(f"{path or 'the state'} is a list of more than {MAX_STATE_LIST} elements")
                total += len(value)  # counted, not walked
                return
            for i, item in enumerate(value):
                walk(item, f"{path}.{i}")

    walk(state, "")
    if total > MAX_STATE_VALUES:
        problems.append(f"the state holds more than {MAX_STATE_VALUES} values")
    return problems


def coerce(value: Any, type_name: str, what: str, allow_none: bool = False) -> Any:
    if value is None:
        if allow_none or type_name == "json":
            return None
        raise TypeError(f"{what} must be {type_name}, got None")
    ok = isinstance(value, bool) if type_name == "bool" else not isinstance(value, bool)
    if type_name == "float" and isinstance(value, (int, float)) and ok:
        return float(value)
    if type_name == "int" and ok:
        if isinstance(value, int):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
    if type_name == "bool" and isinstance(value, bool):
        return value
    if type_name == "str" and isinstance(value, str):
        return value
    if type_name == "json":
        return value
    raise TypeError(f"{what} must be {type_name}, got {type(value).__name__}")


def coerce_arguments(fn: Callable, args: list) -> list:
    params = _parameters(fn)
    if len(args) > len(params):
        raise TypeError(f"{fn.__name__}() takes {len(params)} argument(s), got {len(args)}")
    result = []
    for i, p in enumerate(params):
        if i < len(args):
            result.append(
                coerce(args[i], base_type(p.annotation, p.default), f"Parameter '{p.name}'", p.default is None)
            )
        elif p.default is p.empty:
            raise TypeError(f"{fn.__name__}() is missing the argument '{p.name}'")
    return result
