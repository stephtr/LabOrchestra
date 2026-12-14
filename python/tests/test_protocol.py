"""The protocol number is raised whenever the hub surface changes in a way an older client would not understand.

A client of another protocol version is refused at connect with a message that says what to install (test_lifecycle); that only helps if
the number goes up with every renamed or removed method or event and every change of an argument count (SignalR refuses a call whose
number of arguments differs). This test keeps the surface in protocol_surface.json and fails when it changes while the number stays.
After raising the number (Protocol.cs, _hub.py, client/src/store.ts), record the new surface with LABORCHESTRA_UPDATE_PROTOCOL=1.
"""

import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "server" / "LabOrchestra.Server"
RECORDED = Path(__file__).with_name("protocol_surface.json")


def _split_top(text: str) -> list[str]:
    """Splits at commas that are not inside <>, (), [] or {}."""
    parts, depth, current = [], 0, ""
    for ch in text:
        if ch in "<([{":
            depth += 1
        elif ch in ">)]}":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(current)
            current = ""
        else:
            current += ch
    if current.strip():
        parts.append(current)
    return [p.strip() for p in parts]


def _methods(hub: str) -> dict[str, int]:
    text = (SERVER / "Hubs" / f"{hub}.cs").read_text(encoding="utf-8")
    found = re.findall(r'\[HubMethodName\("([a-z_]+)"\)\]\s*(?:\[[^\]]*\]\s*)*public [^(]*\(([^)]*)\)', text)
    return {name: len(_split_top(params)) for name, params in found}


def _events() -> dict[str, int]:
    """What the server sends or calls on clients and workers, with the number of arguments (a cancellation token is not one)."""
    events: dict[str, int] = {}
    for file in SERVER.rglob("*.cs"):
        if "/obj/" in file.as_posix() or "/bin/" in file.as_posix():
            continue
        text = file.read_text(encoding="utf-8")
        for match in re.finditer(r'\b(?:SendAsync|Send|InvokeAsync<[^>]*>)\("([a-z_]+)"', text):
            depth, i = 1, text.index("(", match.start()) + 1
            start = i
            while depth:
                depth += {"(": 1, ")": -1}.get(text[i], 0)
                i += 1
            args = _split_top(text[start:i - 1])[1:]
            if args and re.fullmatch(r"cancel\w*|ct|token|CancellationToken\.None", args[-1]):
                args = args[:-1]
            events[match.group(1)] = len(args)
    return events


def _current() -> dict:
    return {
        "protocol": int(re.search(r"public const int Current = (\d+);", (SERVER / "Protocol.cs").read_text(encoding="utf-8")).group(1)),
        "methods": {hub: _methods(hub) for hub in ("ControlHub", "DeviceHub", "StreamHub")},
        "events": dict(sorted(_events().items())),
    }


def test_all_sides_speak_the_same_protocol_number():
    import laborchestra._hub as hub

    client = int(re.search(r"export const PROTOCOL = (\d+);", (ROOT / "client" / "src" / "store.ts").read_text(encoding="utf-8")).group(1))
    assert _current()["protocol"] == hub.PROTOCOL == client, "Protocol.Current, PROTOCOL in _hub.py and in client/src/store.ts must be equal"


def test_the_hub_surface_changes_only_with_a_new_protocol_number():
    current = _current()
    assert len(current["methods"]["ControlHub"]) > 50 and "call" in current["events"]  # the parsing still finds them
    if os.environ.get("LABORCHESTRA_UPDATE_PROTOCOL") == "1":
        RECORDED.write_text(json.dumps(current, indent=1) + "\n")
    recorded = json.loads(RECORDED.read_text(encoding="utf-8"))
    if current == recorded:
        return
    changed = sorted(
        f"{hub}.{name}" for hub in current["methods"] for name in set(current["methods"][hub]) ^ set(recorded["methods"].get(hub, {}))
        | {n for n in current["methods"][hub] if recorded["methods"].get(hub, {}).get(n, current["methods"][hub][n]) != current["methods"][hub][n]}
    ) + sorted(f"event {name}" for name in set(current["events"]) ^ set(recorded["events"])
               | {n for n in current["events"] if recorded["events"].get(n, current["events"][n]) != current["events"][n]})
    if current["protocol"] == recorded["protocol"]:
        raise AssertionError(
            f"The hub surface changed ({', '.join(changed) or 'see protocol_surface.json'}) but the protocol is still {current['protocol']}. "
            "An older client would fail later with a missing method instead of at connect: raise Protocol.Current, PROTOCOL in _hub.py and "
            "client/src/store.ts, then run this test with LABORCHESTRA_UPDATE_PROTOCOL=1. (Only an addition that no older client calls "
            "may keep the number: then record it the same way.)")
    raise AssertionError(f"Protocol {current['protocol']} has a new surface ({', '.join(changed)}): record it with LABORCHESTRA_UPDATE_PROTOCOL=1")
