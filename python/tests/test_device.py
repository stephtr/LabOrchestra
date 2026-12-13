import pytest

from laborchestra import Device, SchemaError, Service, action
from laborchestra._schema import (
    action_methods,
    action_schema,
    coerce_arguments,
    config_options,
    validate_state,
)
from laborchestra._channels import name_channels
from laborchestra._state import plain
from laborchestra.worker import build_schema, coerce_config


class Gauge(Device):
    """A gauge."""

    port: str
    baud = 9600
    threshold: float = 1e-2
    label = None
    state = {"channels": [{"pressure": 1.0, "status": "ok"}], "name": ""}
    persist = ["name"]

    @action
    def set_pressure(self, channel: int, pressure: float, note: str = ""):
        """Set a value."""

    def helper(self):
        pass


def make(**config):
    device = Gauge()
    device._setup("gauge", coerce_config(Gauge, config))
    return device


def test_options_from_class_attributes():
    options = {o["name"]: o for o in config_options(Gauge, Device)}
    assert set(options) == {"port", "baud", "threshold", "label", "channel_names"}  # the last: every device with channels can name them
    assert options["port"] == {"name": "port", "type": "str", "default": None, "required": True}
    assert options["baud"]["type"] == "int" and options["baud"]["default"] == 9600 and not options["baud"]["required"]
    assert options["threshold"]["type"] == "float"


def test_only_marked_methods_are_actions():
    assert list(action_methods(Gauge)) == ["set_pressure"]
    schema = action_schema("set_pressure", action_methods(Gauge)["set_pressure"])
    assert [(p["name"], p["type"], p["required"]) for p in schema["params"]] == [
        ("channel", "int", True),
        ("pressure", "float", True),
        ("note", "str", False),
    ]
    assert schema["doc"] == "Set a value."


def test_schema_is_serializable():
    import msgpack

    schema = build_schema("gauge", Gauge, action_methods(Gauge))
    assert msgpack.unpackb(msgpack.packb(schema))["class"] == "Gauge"
    assert schema["doc"] == "A gauge."
    assert schema["persist"] == ["name"]


def test_config_is_checked():
    assert make(port="COM3", baud=19200).baud == 19200
    with pytest.raises(SchemaError, match="Missing required option.*port"):
        make()
    with pytest.raises(SchemaError, match="Unknown option.*speed"):
        make(port="x", speed=1)
    with pytest.raises(TypeError, match="Option 'baud' must be int"):
        make(port="x", baud="fast")
    assert make(port="x", threshold=1).threshold == 1.0  # int is fine for float


def test_arguments_are_converted_and_checked():
    fn = action_methods(Gauge)["set_pressure"]
    assert coerce_arguments(fn, [1.0, 2]) == [1, 2.0]
    with pytest.raises(TypeError, match="missing the argument 'pressure'"):
        coerce_arguments(fn, [1])
    with pytest.raises(TypeError, match="Parameter 'channel' must be int"):
        coerce_arguments(fn, ["a", 1.0])
    with pytest.raises(TypeError, match="takes 3"):
        coerce_arguments(fn, [1, 1.0, "", 4])


def test_state_changes_are_reported_also_nested():
    device = make(port="x")
    calls = []
    device._state_hook = lambda: calls.append(1)
    device.state["name"] = "a"
    device.state["channels"][0]["pressure"] = 2.0
    device.state["channels"].append({"pressure": 3.0, "status": "ok"})
    device.state["channels"][1]["status"] = "error"
    del device.state["name"]
    assert len(calls) == 5
    assert plain(device.state)["channels"][1] == {"pressure": 3.0, "status": "error"}
    device.state = {"other": 1}  # replacing the dict stays tracked
    device.state["other"] = 2
    assert len(calls) == 7


def test_class_state_is_not_shared_between_instances():
    a, b = make(port="x"), make(port="y")
    a.state["channels"][0]["pressure"] = 5.0
    assert b.state["channels"][0]["pressure"] == 1.0
    assert Gauge.state["channels"][0]["pressure"] == 1.0


def test_naming_rule():
    validate_state({"channels": [{"pressure": 1}], "is_ok": True})
    with pytest.raises(SchemaError, match="snake_case"):
        validate_state({"channels": [{"Pressure": 1}]})

    class Bad(Device):
        camelCase = 1

    with pytest.raises(SchemaError, match="camelCase"):
        config_options(Bad, Device)

    class BadAction(Device):
        @action
        def setValue(self, x):
            pass

    with pytest.raises(SchemaError, match="setValue"):
        action_methods(BadAction)


def test_describe_prints_the_schema_even_if_the_device_prints_while_loading(tmp_path):
    import json
    import subprocess
    import sys

    file = tmp_path / "chatty.py"
    file.write_text("from laborchestra import Device, action\nprint('loading...')\n\nclass Chatty(Device):\n    port: str\n\n    @action\n    def ping(self, n: int = 1):\n        pass\n")
    out = subprocess.run([sys.executable, "-m", "laborchestra.worker", str(file), "--describe"], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    line = [l for l in out.stdout.splitlines() if l.startswith("LABORCHESTRA-SCHEMA ")][-1]
    schema = json.loads(line.split(" ", 1)[1])
    assert schema["class"] == "Chatty" and schema["config"][0]["required"] and schema["actions"][0]["params"][0]["name"] == "n"

    file.write_text("raise RuntimeError('does not load')\n")
    out = subprocess.run([sys.executable, "-m", "laborchestra.worker", str(file), "--describe"], capture_output=True, text=True)
    assert out.returncode == 2 and "does not load" in out.stderr


def test_persisted_keys_must_exist_in_the_state():
    class Bad(Device):
        state = {"a": 1}
        persist = ["b"]

    with pytest.raises(SchemaError, match="Persisted key 'b' is not in the state of Bad"):
        build_schema("bad", Bad, {})


def test_stop_flag():
    device = make(port="x")
    assert device.running
    device._stop.set()
    assert not device.running and device.sleep(5) is True


def test_a_file_saved_twice_within_a_second_with_the_same_length_runs_as_it_is_now(tmp_path):
    """Python's bytecode cache is valid for the same size and modification second: device files are loaded without it."""
    import os

    from laborchestra._load import load_file

    file = tmp_path / "quick.py"
    file.write_text("VALUE = 1\n")
    assert load_file(file, "lab_test_quick").VALUE == 1
    assert (tmp_path / "__pycache__").exists() is False  # nothing is cached
    stamp = file.stat().st_mtime_ns
    file.write_text("VALUE = 2\n")  # the same length
    os.utime(file, ns=(stamp, stamp))  # and the very same modification time
    assert load_file(file, "lab_test_quick").VALUE == 2


def test_channels_get_names_from_the_framework_the_driver_never_mentions_them():
    class Meter(Device):
        state = {"channels": []}

    assert [o["name"] for o in config_options(Meter, Device)] == ["channel_names"]  # an option of every device that has channels
    state = {"channels": [{"pressure": 1.0}, {"pressure": 2.0}, {"name": "driver's", "pressure": 3.0}], "generator": {"channels": [{"frequency": 1.0}]}, "other": {"channels": [1, 2]}}
    name_channels(state, ["Fore vacuum"])  # the list is for the top-level channels
    # the label as given, the name in scripts made from it; else the defaults: a driver does not name its channels
    assert [(c["name"], c["label"]) for c in state["channels"]] == [("fore_vacuum", "Fore vacuum"), ("channel_1", "Channel 1"), ("channel_2", "Channel 2")]
    assert state["generator"]["channels"][0]["name"] == "generator_0"  # every channel list gets names, also under a mounted profile
    assert state["other"]["channels"] == [1, 2]  # not channels of a profile: left alone
    named = {"generator": {"channels": [{"frequency": 1.0}]}, "channels": [{"x": 1}, {"x": 2}]}
    assert name_channels(named, {"generator.channels": ["RF out"], "channels": ["N₂ line", "pump"]}) == []  # a dict names lists by path
    assert [(c["name"], c["label"]) for c in named["generator"]["channels"] + named["channels"]] == [("rf_out", "RF out"), ("n2_line", "N₂ line"), ("pump", "Pump")]
    # a label whose name is taken is refused (the channel keeps its defaults), and the problem says why
    problems = name_channels(named, {"channels": ["Pump", "pump"], "generator.channels": ["state"]}, {"set_power"})
    assert [c["name"] for c in named["channels"]] == ["pump", "channel_1"] and named["generator"]["channels"][0]["name"] == "generator_0"
    assert len(problems) == 2 and any("like another channel" in p for p in problems) and any("a member" in p for p in problems)
    assert "an action" in name_channels(named, ["Set power"], {"set_power"})[0]
    assert "a member" in name_channels(named, ["Generator"])[0]  # the list lab.<device>.generator[...]
    assert "an action" in name_channels(named, ["AOM"], {"aom.set_on"})[0]  # a part without channels is lab.<device>.aom too
    # the schema says which actions are actions of a channel (every consumer reads the flag; the first parameter is only how it is computed)
    from laborchestra._schema import SchemaError, action_schema
    from laborchestra._channels import is_channel_action

    assert action_schema("a", lambda self, channel, power: None)["of_channel"] is True
    assert action_schema("a", lambda self, power: None)["of_channel"] is False
    with pytest.raises(SchemaError, match="must be the first parameter"):
        action_schema("a", lambda self, power, channel: None)
    # an action may not be called like a member of what a script calls it on: the member would win
    with pytest.raises(SchemaError, match=r"lab.<device>.restart is LabOrchestra's own"):
        action_schema("restart", lambda self: None)
    with pytest.raises(SchemaError, match=r"lab.<device>.generator.call is LabOrchestra's own"):
        action_schema("generator.call", lambda self: None)
    with pytest.raises(SchemaError, match=r"lab.<device>.<channel>.index is LabOrchestra's own"):
        action_schema("index", lambda self, channel: None)
    assert action_schema("index", lambda self: None)["name"] == "index"  # not a channel's action: a device has no member index
    assert is_channel_action({"params": [{"name": "channel"}]}) and not is_channel_action({"params": [{"name": "power"}]})  # an older worker: no flag
    assert not is_channel_action({"of_channel": False, "params": [{"name": "channel"}]})
    assert "an action" in name_channels(named, ["Set on"], {"aom.set_on"})[0]  # lab.<device>.aom.set_on is the action, never a channel
    # the names a channel may not take are exactly what a device has in a script, in every host that names channels
    import re
    from pathlib import Path

    from laborchestra import lab, procedures
    from laborchestra._channels import CHANNEL_MEMBERS, DEVICE_MEMBERS, PART_MEMBERS

    for classes, members in (((lab.AsyncDevice, lab.SyncDevice, procedures._Device), DEVICE_MEMBERS), ((lab.AsyncPart, lab.SyncPart), PART_MEMBERS),
                             ((lab.AsyncChannel, lab.SyncChannel), CHANNEL_MEMBERS)):
        for cls in classes:
            assert {n for n in dir(cls) if not n.startswith("_")} | ({"id"} if members is DEVICE_MEMBERS else set()) <= members, cls  # every member is reserved
    root = Path(__file__).parents[2]
    cs = (root / "server/LabOrchestra.Server/Drivers/ChannelNames.cs").read_text()
    for name, members in (("PartMembers", PART_MEMBERS), ("ChannelMembers", CHANNEL_MEMBERS)):
        assert set(re.findall(r"\"([a-z_]+)\"", re.search(name + r" = \[(.*?)\]", cs).group(1))) == members, name
    for copy, pattern in ((root / "server/LabOrchestra.Server/Drivers/ChannelNames.cs", r"DeviceMembers = \[(.*?)\]"), (root / "client/src/channelNames.ts", r"DEVICE_MEMBERS = new Set\(\[(.*?)\]")):
        assert set(re.findall(r"[\"']([a-z_]+)[\"']", re.search(pattern, copy.read_text()).group(1))) == DEVICE_MEMBERS, copy
    name_channels(named, None)
    assert named["channels"][0]["name"] == "channel_0"  # no option: the default

    class Task(Service):
        state = {"channels": []}

    assert [o["name"] for o in config_options(Task, Device)] == []  # a service has no channels to name


def test_a_driver_cannot_take_a_name_the_framework_relies_on_and_is_told_which():
    import pytest

    from laborchestra import Device

    class Greedy(Device):
        state = {}

    device = Greedy()
    device._setup("greedy", {})
    with pytest.raises(AttributeError, match="'_stop' is used by LabOrchestra itself"):
        device._stop = [1]
    with pytest.raises(AttributeError, match="'lock'"):
        device.lock = None
    with pytest.raises(AttributeError, match="'id'"):
        device.id = "other"
    device._stop_flags = [1]  # an own name is fine
    assert device.running
