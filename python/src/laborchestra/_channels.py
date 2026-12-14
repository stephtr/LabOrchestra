"""Names for the channels of a device, filled in by the framework: a driver does nothing for them.

What a lab gives is a **label** per channel ("RF out", "Photodiode"; the option ``channel_names``), shown on the dashboard. The
channel's **name** comes from it every time (``rf_out``): snake_case, like a device id, because scripts use it as a name
(``lab.laser.pump.set_power(0.05)``). It is never kept apart from the label: a label says what is connected, so when the cables are
swapped and the labels follow, the names follow too (a script reads the signal it means, and a name that is gone fails loudly instead of
reading another signal). A name is unique within its device (across all of its channel lists: the inputs and the outputs of a DAQ device
are reached the same way) and is none of the names a device already has in a script (its actions and members such as ``state``). The
server's host for C# devices does the same (``ChannelNames.cs``); keep the two alike.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

#: What a device has in a script besides its actions (``lab.<device>.<this>``): a channel cannot be called like that, nor like a list of
#: channels of a mounted profile (``lab.osc.generator``).
DEVICE_MEMBERS = frozenset({"id", "state", "status", "schema", "changed", "error", "call", "channels", "wait_for", "wait_ready", "restart", "get_logs"})

#: What a part has in a script (``lab.osc.generator.<this>``) and what a channel has (``lab.osc.photodiode.<this>``): an action of that name
#: would be hidden by them (real members win), so none may be called like that (``_schema.action_schema``).
PART_MEMBERS = frozenset({"state", "channels", "call", "wait_for"})
CHANNEL_MEMBERS = frozenset({"name", "label", "index", "state", "call", "wait_for"})

#: What a script's ``lab`` has (``Lab``, ``AsyncLab`` and a procedure's ``Run``): a device of that name could not be written as ``lab.<id>``,
#: so no device may take it (the server refuses such an id, ``Stubs.ReservedId``; a test checks both lists against the classes).
LAB_MEMBERS = frozenset({
    "abort_run", "add_device", "add_note", "checkpoint", "clean_up_environments", "close", "connect", "create_worker_token",
    "delete_preset", "delete_secret", "describe_device_file", "describe_driver", "devices", "discard_recording", "get_device_entry",
    "get_events", "get_history", "get_logs", "get_notes", "get_recording", "get_run", "list_choices", "list_device_files", "list_drivers",
    "list_environments", "list_presets", "list_procedures", "list_pythons", "list_recordings", "list_runs", "list_secrets", "list_tokens",
    "pause_run", "progress", "recording", "remove_device", "report", "restart_device", "resume_run", "revoke_token", "save_preset",
    "set_secret", "set_status", "sleep", "start_preset", "start_procedure", "start_recording", "stop_recording", "take_snapshot",
    "update_device", "wait_for_run",
    "url", "token", "raw", "run_id", "name", "params",  # attributes of an instance
})

_SNAKE = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)*$")


def snake(text: Any) -> str:
    """The name of a label, snake_case: "Fore vacuum" -> "fore_vacuum", "Turbo 1" -> "turbo_1", "RF out" -> "rf_out", "N₂ line" -> "n2_line",
    "Kühler" -> "kuhler"; "" when nothing is left. A name that starts with a digit gets "channel_" before it ("1st" -> "channel_1st")."""
    ascii_text = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode()
    words = re.findall(r"[a-z0-9]+", ascii_text.lower())
    name = "_".join(words)
    return f"channel_{name}" if name and name[0].isdigit() else name


def default_name(path: str, index: int) -> str:
    """The name of a channel without one: ``channel_0`` in the top-level list, ``<mount>_0`` in a mounted one (``generator_0``)."""
    return f"channel_{index}" if path == "channels" else f"{snake(path.rsplit('.', 1)[0].replace('.', '_'))}_{index}"


def humanize(name: str) -> str:
    """How a name reads as a label: "channel_0" -> "Channel 0", "fore_vacuum" -> "Fore vacuum"."""
    text = name.replace("_", " ")
    return text[:1].upper() + text[1:]


def label_of(text: Any) -> str:
    """The label of a text given in ``channel_names``: as typed ("RF out"), except a snake_case name, which reads as words ("pump" -> "Pump")."""
    text = str(text).strip()
    return humanize(text) if _SNAKE.match(text) else text


def name_channels(state: dict, names: list | dict | None = None, reserved: set[str] | frozenset[str] = frozenset()) -> list[str]:
    """Gives every channel in ``state`` (a ``channels`` list of dicts, at the top or under a mounted profile such as ``generator.channels``)
    a ``label`` and a ``name``, in place: the label from the option ``channel_names`` (a list for the top-level ``channels``, or a dict from
    the path of a channel list to its list: ``{"channels": [...], "generator.channels": [...]}``), the name made from it, else the defaults
    (``channel_0`` "Channel 0", ``generator_0`` "Generator 0"). A label whose name is taken (by another channel, an action in ``reserved``
    or a member of a device in a script) is not used: the channel keeps its defaults. Returns what was wrong with the labels given, for the log."""
    wanted = {"channels": names} if isinstance(names, list) else dict(names or {})
    problems: list[str] = []
    lists: list[tuple[str, list[dict]]] = []

    def walk(node: dict, path: str) -> None:
        for key, value in node.items():
            here = f"{path}.{key}" if path else key
            if key == "channels" and isinstance(value, list) and value and all(isinstance(c, dict) for c in value):
                lists.append((here, value))
            elif isinstance(value, dict):
                walk(value, here)

    walk(state, "")
    members = set(DEVICE_MEMBERS) | {path.removesuffix(".channels").replace(".", "_") for path, _ in lists if path != "channels"}
    # an action of a part (aom.set_on) reserves its mount (lab.laser.aom) and its own name (lab.laser.aom.set_on is the action, never a channel)
    reserved_all = members | {r.split(".")[0] for r in reserved} | {r.rsplit(".", 1)[-1] for r in reserved}
    # the defaults first, so that a given name cannot take the default of a channel that comes later
    defaults = {(path, i): default_name(path, i) for path, channels in lists for i in range(len(channels))}
    used = set(defaults.values())
    for path, channels in lists:
        given = wanted.get(path) or []
        for i, channel in enumerate(channels):
            name = defaults[(path, i)]
            label = humanize(name)
            raw = given[i] if i < len(given) else None
            if raw is not None and str(raw).strip():
                wish = snake(raw)
                if not wish:
                    problems.append(f"the channel {str(raw)!r} ({path}[{i}]) has no letters or digits for its name in scripts")
                elif wish in reserved_all:
                    problems.append(f"the channel {str(raw)!r} ({path}[{i}]) would be {wish!r} in scripts, which is also {'a member' if wish in members else 'an action'} of the device: choose another")
                elif wish in used and wish != name:
                    problems.append(f"the channel {str(raw)!r} ({path}[{i}]) would be {wish!r} in scripts, like another channel: the names must differ within a device")
                else:
                    used.discard(name)
                    name, label = wish, label_of(raw)
                    used.add(name)
            channel["name"] = name
            channel["label"] = label
    return problems


def mark_inverted(state: dict, inverted: list | dict | None) -> None:
    """Sets ``is_inverted: true`` on the channels the option ``inverted_channels`` lists (the same shape as ``channel_names``, with true or
    false per channel): a positioner whose plus moves the wrong way on the screen or the gamepad. Only for showing and steering; the driver
    and scripts never see it, positions keep their sign."""
    wanted = {"channels": inverted} if isinstance(inverted, list) else dict(inverted or {})
    for path, channels in channel_lists(state).items():
        given = wanted.get(path) or []
        for i, channel in enumerate(channels):
            if i < len(given) and given[i] is True:
                channel["is_inverted"] = True


def is_channel_name(text: str) -> bool:
    return bool(_SNAKE.match(text))


def channel_lists(state: dict) -> dict[str, list[dict]]:
    """Every list of channels in a state by its path (``channels``, ``generator.channels``)."""
    found: dict[str, list[dict]] = {}

    def walk(node: dict, path: str) -> None:
        for key, value in node.items():
            here = f"{path}.{key}" if path else key
            if key == "channels" and isinstance(value, list) and value and all(isinstance(c, dict) for c in value):
                found[here] = value
            elif isinstance(value, dict):
                walk(value, here)

    walk(state, "")
    return found


def is_channel_action(spec: dict) -> bool:
    """True for an action of one channel: the schema's ``of_channel`` flag (a worker pinned to an older ``laborchestra`` does not send it:
    then its first parameter is looked at, as the flag is computed)."""
    if "of_channel" in spec:
        return bool(spec["of_channel"])
    return (spec.get("params") or [{}])[0].get("name") == "channel"


def action_lists(schema: dict, state: dict | None = None) -> dict[str, str]:
    """For every action of one channel (first parameter ``channel``): the path of the channel list it addresses, as the server decides it
    (``ChannelAddress.cs``): a part's action (``generator.set_on``) the part's ``generator.channels``, the device's own the top-level
    ``channels``."""
    found: dict[str, str] = {}
    for spec in schema.get("actions") or []:
        if not is_channel_action(spec):
            continue
        mount, dot, _ = spec["name"].rpartition(".")
        found[spec["name"]] = f"{mount}.channels" if dot else "channels"
    return found
