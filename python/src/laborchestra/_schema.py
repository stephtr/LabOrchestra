"""Derive the public description of a device (options, actions, state) and enforce conventions."""

from __future__ import annotations

import enum
import inspect
import json
import re
import sys
import types
import typing
from typing import Any, Callable

from ._choices import Choices, DeviceRef, is_kind, normalize
from .errors import SchemaError

_SNAKE = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)*$")
RESERVED = frozenset({"state", "persist", "id", "lab", "log", "running", "lock", "widget", "profiles", "units", "kind", "channel_names", "inverted_channels", "option_choices"})
#: Names LabOrchestra may give a device class later (as it has ``kind`` or ``persist``): no option or action may take them now, so that adding
#: one never changes what an existing driver means.
FUTURE = frozenset({"title", "description", "category", "maker", "version", "stop_timeout_s", "connect_timeout_s", "update"})
MISSING = object()


def check_name(name: Any, what: str) -> None:
    if not isinstance(name, str) or not _SNAKE.match(name):
        raise SchemaError(f"{what} '{name}' must be snake_case (lowercase letters, digits, underscores)")


def _resolve(annotation: Any, where: Any = None) -> Any:
    """A string annotation (``from __future__ import annotations``) evaluated in the module it was written in; left as text when that fails."""
    if not isinstance(annotation, str) or where is None:
        return annotation
    module = sys.modules.get(getattr(where, "__module__", "") or "")
    scope = getattr(where, "__globals__", None) or (vars(module) if module else {})
    try:
        return eval(annotation, {"typing": typing, **scope})  # noqa: S307 (the driver's own annotation, in its own process)
    except Exception:
        return annotation


def _plain(value: Any) -> str:
    for python_type, name in ((bool, "bool"), (int, "int"), (float, "float"), (str, "str")):
        if isinstance(value, python_type):
            return name
    return "json"


def type_info(annotation: Any = MISSING, default: Any = MISSING, where: Any = None) -> dict:
    """What a type hint allows: ``type`` (bool, int, float, str, json), ``nullable`` (``X | None``, ``Optional[X]`` or a default of None),
    ``values`` (the allowed values of a ``Literal[...]``, an ``Enum`` or a ``Choices([...])``; ``labels`` the list's labels where one differs
    from its value) and ``enum`` (the Enum class, whose member the driver gets). ``Annotated[X, ...]`` is X. Without a hint the default's type
    counts."""
    info = _type_info(annotation, default, where)
    if annotation is not MISSING and annotation is not inspect.Parameter.empty and isinstance(fixed := _choice_of(annotation, where), tuple):
        info["values"] = [value for value, _ in fixed]
        info["type"] = "str"
        if any(value != label for value, label in fixed):
            info["labels"] = [label for _, label in fixed]
    return info


def _type_info(annotation: Any, default: Any, where: Any) -> dict:
    info: dict = {"type": "json", "nullable": default is None, "values": None, "enum": None}
    a = _resolve(annotation, where)
    if a is MISSING or a is inspect.Parameter.empty:
        if default is not MISSING and default is not inspect.Parameter.empty and default is not None:
            info["type"] = _plain(default.value if isinstance(default, enum.Enum) else default)
        return info
    while typing.get_origin(a) is typing.Annotated:
        a = typing.get_args(a)[0]
    if a is DeviceRef:  # any device: its id
        a = str
    if isinstance(a, str):  # could not be evaluated: read the plain forms
        parts = [p for p in a.replace(" ", "").split("|")]
        info["nullable"] = info["nullable"] or "None" in parts or a.startswith("Optional[")
        rest = [p for p in parts if p != "None"]
        if len(rest) == 1 and rest[0] in ("bool", "int", "float", "str"):
            info["type"] = rest[0]
        return info
    if typing.get_origin(a) in (typing.Union, types.UnionType):
        args = typing.get_args(a)
        info["nullable"] = info["nullable"] or type(None) in args
        rest = [x for x in args if x is not type(None)]
        if len(rest) != 1:
            return info
        a = rest[0]
        while typing.get_origin(a) is typing.Annotated:
            a = typing.get_args(a)[0]
        if a is DeviceRef:
            a = str
    if typing.get_origin(a) is typing.Literal:
        info["values"] = list(typing.get_args(a))
    elif isinstance(a, type) and issubclass(a, enum.Enum):
        info["values"], info["enum"] = [m.value for m in a], a
    elif a in (bool, int, float, str):
        info["type"] = a.__name__
        return info
    else:
        return info
    kinds = {_plain(v) for v in info["values"]}
    info["type"] = kinds.pop() if len(kinds) == 1 else "json"
    return info


def base_type(annotation: Any = MISSING, default: Any = MISSING, where: Any = None) -> str:
    return type_info(annotation, default, where)["type"]


def _json_default(value: Any) -> Any:
    if isinstance(value, enum.Enum):
        value = value.value
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return None


def option_docs(cls: type) -> dict[str, str]:
    """The comment behind each option of a device class (``port: SerialPort = ""  # e.g. "COM4"``), by option name: the help text under the
    option in the dialog. Read from the source, own class last so that a subclass's comment wins; no source or no comment, no text."""
    import ast
    import io
    import textwrap
    import tokenize

    docs: dict[str, str] = {}
    for klass in reversed(cls.__mro__):
        if klass is object:
            continue
        try:
            source = textwrap.dedent(inspect.getsource(klass))
            tree = ast.parse(source)
            comments = {t.start[0]: t.string.lstrip("#").strip() for t in tokenize.generate_tokens(io.StringIO(source).readline) if t.type == tokenize.COMMENT}
        except (OSError, TypeError, SyntaxError, tokenize.TokenError, IndentationError):
            continue
        body = next((n.body for n in ast.walk(tree) if isinstance(n, ast.ClassDef)), [])
        for node in body:
            targets = [node.target] if isinstance(node, ast.AnnAssign) else node.targets if isinstance(node, ast.Assign) else []
            comment = comments.get(node.end_lineno or node.lineno) if targets else None
            if comment:
                for target in targets:
                    if isinstance(target, ast.Name):
                        docs[target.id] = comment
    return docs


def config_options(cls: type, base: type, infos: dict | None = None) -> list[dict]:
    """Options are class attributes: annotated without default = required, with default = optional. ``infos`` (if given) gets each option's
    :func:`type_info`, for checking a configuration."""
    from .device import Part

    annotations: dict[str, Any] = {}
    defaults: dict[str, Any] = {}
    owners: dict[str, type] = {}
    for klass in reversed(cls.__mro__):
        if klass is object or klass is base:
            continue
        own = inspect.get_annotations(klass)
        annotations.update(own)
        owners.update(dict.fromkeys(own, klass))
        for name, value in vars(klass).items():
            if name.startswith("_") or name in RESERVED:
                continue
            if isinstance(value, Part) and name in annotations:
                raise SchemaError(f"{cls.__name__}.{name} is a part and an option of the same name: rename the option")
            if callable(value) or isinstance(value, (property, classmethod, staticmethod, Part)):  # a part is no option
                continue
            defaults[name] = value
    for mount, value in ((n, inspect.getattr_static(cls, n)) for n in dir(cls) if not n.startswith("_")):
        if not isinstance(value, Part):
            continue
        # an annotated attribute reads like an option, and a part has none: the devices.json entry belongs to the device
        declared = [n for klass in type(value).__mro__ if klass not in (object, Part) for n in inspect.get_annotations(klass) if not n.startswith("_")]
        if declared:
            raise SchemaError(f"The part {type(value).__name__} ({cls.__name__}.{mount}) declares {', '.join(declared)}: a part has no options. "
                              f"Declare the option on {cls.__name__} and read it in the part as self.device.{declared[0]}")
    if getattr(cls, "kind", "device") not in ("device", "service"):
        raise SchemaError(f"'kind' is the framework's (\"device\", or \"service\" for a Service), not {getattr(cls, 'kind')!r}: give the option another name")
    choices = option_sources(cls, annotations, owners)
    docs = option_docs(cls)
    options = []
    for name in {**annotations, **defaults}:
        if name.startswith("_") or name in RESERVED:
            continue
        default = defaults.get(name, MISSING)
        check_name(name, "Option")
        _check_framework_name(name, base, f"{cls.__name__}.{name}", "The option")
        info = type_info(annotations.get(name, MISSING), default, owners.get(name, cls))
        option = {
            "name": name,
            "type": info["type"],
            "default": None if default is MISSING else _json_default(default),
            "required": default is MISSING,
            **_extras(info),
        }
        if infos is not None:
            infos[name] = info
        if name in choices:
            option["choices"] = choices[name] if is_kind(choices[name]) else "lookup"  # "lookup": the driver finds them (list_choices)
        if name in docs:
            option["doc"] = docs[name]  # the comment behind the option: its help text
        options.append(option)
    # a device with channels can name them (the framework puts the names into the state, see Device.channel_names): no driver has to say so
    from .device import parts

    states = [getattr(cls, "state", None), *(type(p)._initial_state for p in parts(cls).values())]  # also a part's
    has_channels = any(isinstance(state, dict) and ("channels" in state or any(isinstance(v, dict) and "channels" in v for v in state.values())) for state in states)
    if has_channels and getattr(cls, "kind", "device") != "service" and not any(o["name"] == "channel_names" for o in options):
        options.append({"name": "channel_names", "type": "json", "default": _json_default(list(getattr(cls, "channel_names", []) or [])), "required": False})
    # a positioner's channel can be turned round on the screen (the framework marks it in the state, see Device.inverted_channels)
    from .profiles import device_profiles

    if has_channels and any(p.name == "positioner" for p in device_profiles(cls)) and not any(o["name"] == "inverted_channels" for o in options):
        options.append({"name": "inverted_channels", "type": "json", "default": [], "required": False})
    return options


def framework_names(base: type) -> set[str]:
    """What LabOrchestra has on a device (or part) besides what a driver sets on purpose (``state``, ``persist``, ...): methods and hooks
    (``connect``, ``close``, ``offline``, ``sleep``, ...), what it sets on every instance (``id``, ``lock``, ``log``) and the names kept for
    later (:data:`FUTURE`)."""
    from .device import Device, Part

    root = Part if issubclass(base, Part) else Device
    return {n for n in dir(root) if not n.startswith("_")} | ({"device", "name"} if root is Part else {"id"}) | {"lock", "log"} | FUTURE


def _check_framework_name(name: str, base: type, where: str, what: str) -> None:
    """An option or action may not take a name of the framework: an option ``offline`` would replace the method the worker calls, an action
    ``close`` would silently be the hook that ends the device."""
    if name in RESERVED or name not in framework_names(base):
        return
    if name in FUTURE:
        raise SchemaError(f"{what} '{name}' ({where}): the name is kept for a setting LabOrchestra may add: choose another name")
    from .device import Part

    owner = "Part" if issubclass(base, Part) else "Device"
    raise SchemaError(f"{what} '{name}' ({where}) would replace {owner}.{name}, which LabOrchestra uses: choose another name")


def check_plain_functions(cls: type, actions: dict[str, Callable]) -> None:
    """``async def`` is not part of the device contract (v1): the worker would run it on the loop that talks to the server, where a blocking
    call, ``self.sleep`` or ``with self.lock`` would hold up the whole device. A plain ``def`` runs in its own thread, so blocking is fine."""
    hooks = [(n, inspect.getattr_static(cls, n, None)) for n in ("connect", "run", "close")]
    for name, fn in [*hooks, *actions.items()]:
        if inspect.iscoroutinefunction(fn):
            raise SchemaError(f"{cls.__name__}.{name} is an async def: devices use plain def (each runs in its own thread, so a blocking call or "
                              f"self.sleep is fine there); write it as def {name.rsplit('.', 1)[-1]}(self, ...)")


def _is_lookup(cls: type, name: Any) -> bool:
    return isinstance(name, str) and isinstance(inspect.getattr_static(cls, name, None), (staticmethod, classmethod))


def _choice_of(annotation: Any, where: Any) -> str | tuple | None:
    """The list an option's annotation names: ``Choices(...)`` in an ``Annotated`` (also inside ``X | None``), or a plain ``DeviceRef``."""
    a = _resolve(annotation, where)
    if a is DeviceRef:
        return "devices"
    if typing.get_origin(a) in (typing.Union, types.UnionType):
        rest = [x for x in typing.get_args(a) if x is not type(None)]
        a = rest[0] if len(rest) == 1 else a
    found = None
    while typing.get_origin(a) is typing.Annotated:
        found = next((m.source for m in reversed(a.__metadata__) if isinstance(m, Choices)), found)
        a = typing.get_args(a)[0]
    return "devices" if found is None and a is DeviceRef else found


def option_sources(cls: type, annotations: dict[str, Any] | None = None, owners: dict[str, type] | None = None) -> dict[str, str]:
    """The options of a class that are picked from a list, and where the list comes from: a kind LabOrchestra makes or the name of the
    class's lookup. Declared on the option (``port: SerialPort``, ``Annotated[str, Choices("find_units")]``), or in the older form
    ``option_choices = {"port": "serial_ports"}``, which is still read."""
    if annotations is None:
        annotations, owners = {}, {}
        for klass in reversed(cls.__mro__):
            own = inspect.get_annotations(klass)
            annotations.update(own)
            owners.update(dict.fromkeys(own, klass))
    found: dict[str, str] = {}
    for name, annotation in annotations.items():
        if not name.startswith("_") and name not in RESERVED and isinstance(source := _choice_of(annotation, (owners or {}).get(name, cls)), str):
            found[name] = source  # a fixed list (Choices([...])) is not looked up: it is the option's values (type_info)
    for name, source in dict(getattr(cls, "option_choices", None) or {}).items():
        if name in found and found[name] != source:
            raise SchemaError(f"The option '{name}' has its list twice, on the option ({found[name]!r}) and in option_choices ({source!r}): keep the one on the option")
        found[name] = source
    for name, source in found.items():
        if not is_kind(source) and not _is_lookup(cls, source):
            raise SchemaError(
                f"The list of the option '{name}' is {source!r}: that is neither a list LabOrchestra makes (serial_ports, ip_addresses, devices, devices:<profile>) "
                f"nor the name of a @staticmethod or @classmethod of {cls.__name__} that returns the choices"
            )
    return found


def list_choices(cls: type, option: str) -> list[dict[str, str]]:
    """What the driver offers for an option (``serial: Annotated[str, Choices("find_units")]``): the lookup returns strings, ``(value, label)``
    pairs or dicts with ``value`` and ``label``. It runs in the device's own environment, so it can use the vendor's library."""
    kind = option_sources(cls).get(option)
    if kind is None or is_kind(kind):
        raise SchemaError(f"The option '{option}' has no list of its own (Annotated[str, Choices(\"name of a staticmethod\")] gives it one)")
    found = getattr(cls, kind)()
    if inspect.isawaitable(found):
        import asyncio

        found = asyncio.run(found)
    return [{"value": value, "label": label} for value, label in normalize(found)]


def action_methods(cls: type) -> dict[str, Callable]:
    """The actions of a device class by their name on the wire: its own methods marked ``@action``, and those of its parts as
    ``<mount>.<name>`` (``generator.set_frequency``)."""
    from .device import Part, parts

    def own(klass: type) -> dict[str, Callable]:
        found = {}
        for name in dir(klass):
            if name.startswith("_"):
                continue
            value = inspect.getattr_static(klass, name)
            if inspect.isfunction(value) and getattr(value, "__lab_action__", False):
                check_name(name, "Action")
                _check_framework_name(name, klass, f"{klass.__name__}.{name}", "The action")
                found[name] = value
        return found

    found = own(cls)
    if not (isinstance(cls, type) and issubclass(cls, Part)):
        for mount, part in parts(cls).items():
            check_name(mount, "Part")
            found.update({f"{mount}.{name}": fn for name, fn in own(type(part)).items()})
    return found


def _parameters(fn: Callable) -> list[inspect.Parameter]:
    params = list(inspect.signature(fn).parameters.values())[1:]  # without self
    for p in params:
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD, p.KEYWORD_ONLY):
            raise SchemaError(f"Action '{fn.__name__}': parameter '{p.name}' must be a plain positional parameter")
        check_name(p.name, f"Parameter of action '{fn.__name__}'")
    return params


def action_schema(name: str, fn: Callable) -> dict:
    """The schema of one action. ``of_channel`` is true for an action of one channel: its first parameter is ``channel`` (the only place the
    word may be); every consumer (the server's channel addressing, the stubs, the dashboard, scripts) reads this flag."""
    from ._channels import CHANNEL_MEMBERS, DEVICE_MEMBERS, PART_MEMBERS

    names = [p.name for p in _parameters(fn)]
    mount, dot, short = name.rpartition(".")
    # a script reaches an action as an attribute of its owner (and of each channel, for a channel's action): where the owner has a member of
    # that name, the member wins and the action could never be called that way
    owner, members = (f"lab.<device>.{mount}", PART_MEMBERS) if dot else ("lab.<device>", DEVICE_MEMBERS)
    if names[:1] == ["channel"]:
        members = members | CHANNEL_MEMBERS
    if short in members:
        where = f"lab.<device>.<channel>.{short}" if short in CHANNEL_MEMBERS and names[:1] == ["channel"] else f"{owner}.{short}"
        raise SchemaError(f"Action '{name}': {where} is LabOrchestra's own in a script, so this action could not be called by its name there: "
                          f"choose another name (taken: {', '.join(sorted(members))})")
    if "channel" in names[1:]:
        raise SchemaError(f"Action '{fn.__name__}': 'channel' is the framework's word for the channel an action addresses and must be the first parameter "
                          f"(callers name the channel apart: lab.<device>.<channel>.{fn.__name__}(...)); call this one something else")
    params = []
    for p in _parameters(fn):
        info = type_info(p.annotation, p.default, fn)
        params.append({
            "name": p.name,
            "type": info["type"],
            "default": None if p.default is p.empty else _json_default(p.default),
            "required": p.default is p.empty,
            **_extras(info),
        })
    return {"name": name, "doc": inspect.getdoc(fn), "of_channel": names[:1] == ["channel"], "params": params}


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


def _extras(info: dict) -> dict:
    """What the schema says beyond the type, only where it applies (so that older readers see what they saw)."""
    return {**({"nullable": True} if info["nullable"] else {}), **({"values": [_json_default(v) for v in info["values"]]} if info["values"] is not None else {}),
            **({"labels": info["labels"]} if info.get("labels") else {})}


def coerce_typed(value: Any, info: dict, what: str) -> Any:
    """A value checked against a type hint (:func:`type_info`): the type, None only where the hint allows it, one of the values of a Literal or
    an Enum (the driver gets the Enum's member)."""
    if isinstance(value, enum.Enum):
        value = value.value
    if value is None:
        if info["nullable"] or (info["type"] == "json" and info["values"] is None):
            return None
        raise TypeError(f"{what} must be {info['type'] if info['values'] is None else 'one of ' + ', '.join(map(repr, info['values']))}, got None")
    value = coerce(value, info["type"], what)
    if info["values"] is not None:
        if not any(v == value and isinstance(v, bool) == isinstance(value, bool) for v in info["values"]):
            raise ValueError(f"{what} must be one of {', '.join(map(repr, info['values']))}, got {value!r}")
        if info["enum"] is not None:
            return info["enum"](value)
    return value


def coerce_arguments(fn: Callable, args: list) -> list:
    params = _parameters(fn)
    if len(args) > len(params):
        raise TypeError(f"{fn.__name__}() takes {len(params)} argument(s), got {len(args)}")
    result = []
    for i, p in enumerate(params):
        if i < len(args):
            result.append(coerce_typed(args[i], type_info(p.annotation, p.default, fn), f"Parameter '{p.name}'"))
        elif p.default is p.empty:
            raise TypeError(f"{fn.__name__}() is missing the argument '{p.name}'")
    return result
