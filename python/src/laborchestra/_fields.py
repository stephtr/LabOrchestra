"""A state field by its address, as a script writes it: ``"pressure.chamber.pressure"`` or ``lambda s: s.pressure.chamber.pressure``.

The first segment is the device; then keys of its state, list indices, and channels by name (``chamber``) or index
(``pressure.1``, short for ``pressure.channels.1``), also of a part (``osc.generator.rf_out.frequency``). Everything is turned
into the field's path in the state (``channels.1.pressure``), which is what the history and the events of a recording store."""

from __future__ import annotations

from typing import Any, Callable

from ._channels import snake

Key = str | int


def _channel(node: dict, name: str, top: bool) -> list[Key] | None:
    """The path of a channel by name in a node's channel lists (on the device: also those of its parts)."""
    wanted = snake(name)
    lists: list[list[Key]] = [["channels"]]
    if top:
        lists += [[key, "channels"] for key, value in node.items() if isinstance(value, dict) and isinstance(value.get("channels"), list)]
    for where in lists:
        items = node.get(where[0]) if len(where) == 1 else node[where[0]].get("channels")
        if not isinstance(items, list):
            continue
        for i, item in enumerate(items):
            if isinstance(item, dict) and wanted in (item.get("name"), snake(item.get("label") or "")):
                return [*where, i]
    return None


def _names(node: Any, top: bool) -> str:
    if isinstance(node, list):
        names = [str(i) for i in range(len(node))] + [str(c["name"]) for c in node if isinstance(c, dict) and c.get("name")]
    elif isinstance(node, dict):
        names = list(map(str, node))
        for where in [node.get("channels")] + ([v.get("channels") for v in node.values() if isinstance(v, dict)] if top else []):
            names += [str(c["name"]) for c in where or [] if isinstance(c, dict) and c.get("name")]
    else:
        return "none (it is a value)"
    return ", ".join(dict.fromkeys(names)) or "none"


def step(node: Any, segment: Key, top: bool = False) -> tuple[list[Key], Any]:
    """One segment of an address: the keys it stands for and the value there. KeyError names what there is."""
    if isinstance(node, list):
        if isinstance(segment, int) or (isinstance(segment, str) and segment.lstrip("-").isdigit()):
            index = int(segment)
            if -len(node) <= index < len(node):
                index %= len(node)
                return [index], node[index]
        elif isinstance(segment, str):
            for i, item in enumerate(node):
                if isinstance(item, dict) and snake(segment) in (item.get("name"), snake(item.get("label") or "")):
                    return [i], item
    elif isinstance(node, dict):
        if isinstance(segment, str) and segment in node:
            return [segment], node[segment]
        if (isinstance(segment, int) or str(segment).lstrip("-").isdigit()) and isinstance(node.get("channels"), list):
            keys, value = step(node["channels"], segment)
            return ["channels", *keys], value
        if isinstance(segment, str) and (path := _channel(node, segment, top)) is not None:
            value = node
            for key in path:
                value = value[key]
            return path, value
    raise KeyError(f"'{segment}' is not there (there: {_names(node, top)})")


def resolve(states: dict[str, dict], address: str) -> tuple[str, list[Key]]:
    """``"pressure.chamber.pressure"`` -> ``("pressure", ["channels", 1, "pressure"])``."""
    device, *segments = address.split(".")
    if device not in states:
        raise KeyError(f"No device '{device}' (devices: {', '.join(states) or 'none'})")
    node, path = states[device], []
    for i, segment in enumerate(segments):
        try:
            keys, node = step(node, segment, top=i == 0)
        except KeyError as e:
            raise KeyError(f"{address}: {e.args[0]}") from None
        path += keys
    return device, path


def text(path: list[Key]) -> str:
    return ".".join(map(str, path))


class _Node:
    """A container of the state inside a lambda: attributes and ``[...]`` step into it; a plain value is returned as itself."""

    __slots__ = ("_value", "_device", "_path", "_reads")

    def __init__(self, value: Any, device: str, path: list[Key], reads: set):
        self._value, self._device, self._path, self._reads = value, device, path, reads

    def _step(self, segment: Key) -> Any:
        try:
            keys, value = step(self._value, segment, top=not self._path)
        except KeyError as e:
            raise AttributeError(f"{self._device}{''.join('.' + str(k) for k in self._path)}: {e.args[0]}") from None
        path = self._path + keys
        if isinstance(value, (dict, list)):
            return _Node(value, self._device, path, self._reads)
        self._reads.add((self._device, text(path)))
        return value

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        return self._step(name)

    def __getitem__(self, key: Key) -> Any:
        return self._step(key)

    def __len__(self) -> int:
        return len(self._value)

    def __iter__(self):
        return (self._step(i) for i in range(len(self._value))) if isinstance(self._value, list) else iter(self._value)

    def __repr__(self) -> str:
        return repr(self._value)


class _States:
    """The argument of the lambda: ``s.<device>`` is that device's state."""

    def __init__(self, states: dict[str, dict], reads: set):
        self._states, self._reads = states, reads

    def __getattr__(self, device: str) -> _Node:
        if device.startswith("__"):
            raise AttributeError(device)
        if device not in self._states:
            raise AttributeError(f"No device '{device}' (devices: {', '.join(self._states) or 'none'})")
        return _Node(self._states[device], device, [], self._reads)

    __getitem__ = __getattr__


def evaluate(function: Callable, states: dict[str, dict]) -> tuple[Any, set[tuple[str, str]]]:
    """Runs a lambda on states; returns its value (a container as plain data) and the fields it read, as (device, path)."""
    reads: set[tuple[str, str]] = set()
    value = function(_States(states, reads))
    return (value._value if isinstance(value, _Node) else value), reads


def setter(path: str) -> list[Key]:
    return [int(p) if p.isdigit() else p for p in path.split(".")] if path else []


def put(state: dict, path: list[Key], value: Any) -> None:
    """Sets a field in a skeleton state (dicts and lists made as needed)."""
    node: Any = state
    for key, after in zip(path, path[1:] + [None]):
        if after is None:
            if isinstance(node, list):
                node.extend([None] * (int(key) + 1 - len(node)))
            node[key] = value
            return
        empty: Any = [] if isinstance(after, int) else {}
        if isinstance(node, list):
            node.extend([None] * (int(key) + 1 - len(node)))
            if not isinstance(node[key], (dict, list)):
                node[key] = empty
        elif not isinstance(node.get(key), (dict, list)):
            node[key] = empty
        node = node[key]
