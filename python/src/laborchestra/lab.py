"""Access to a running LabOrchestra server from scripts, notebooks and other devices."""

from __future__ import annotations

import asyncio
import os
import threading
from typing import TYPE_CHECKING, Any, Callable, Self

from ._arrays import decode as decode_arrays
from ._channels import action_lists, channel_lists, is_channel_action
from ._hub import Hub
from ._local import resolve
from ._patch import PatchError, apply_patch
from ._versions import warn_if_outdated
from .stream import AsyncStream, SyncStream
from .errors import LabOrchestraError, RemoteError, RunFailed, ServerConnectionLost, UnknownDevice

if TYPE_CHECKING:  # for editors: the lab with its devices, from the workspace's typings/laborchestra_lab.pyi (else the plain classes)
    import laborchestra_lab

# errors that say the call was refused (a wrong value, a stopped move): the device's traceback adds nothing to the message
_REFUSALS = frozenset({"ValueError", "TypeError", "KeyError", "LookupError", "IndexError", "InterruptedError", "DeviceNotReady", "PermissionError"})

DEFAULT_URL = "http://127.0.0.1:5095"


class AsyncDevice:
    def __init__(self, lab: "AsyncLab", device_id: str):
        self._lab = lab
        self.id = device_id

    @property
    def _info(self) -> dict:
        try:
            return self._lab._devices[self.id]
        except KeyError:
            raise UnknownDevice(f"Device '{self.id}' does not exist (devices: {', '.join(self._lab.devices)})") from None

    @property
    def state(self) -> dict:
        """Last known state (read-only, kept up to date by the server)."""
        return self._info["state"]

    @property
    def status(self) -> str:
        """``ready``, ``starting``/``preparing``, ``waiting`` (for ``laborchestra dev`` or a remote worker), ``degraded``, ``offline`` (the instrument cannot be reached; it reconnects by itself), ``reconnecting``, ``error``, ``stopped``."""
        return self._info["status"]

    @property
    def schema(self) -> dict:
        """What the device offers: options, actions with their parameters, units, profiles."""
        return self._info["schema"]

    @property
    def changed(self) -> bool:
        """True when the device's file changed after it started: what runs is not what is on disk."""
        return bool(self._info.get("changed"))

    @property
    def error(self) -> str | None:
        """Why the device does not work, or None."""
        return self._info.get("error")

    async def call(self, action: str, *args: Any) -> Any:
        """Calls an action by its name (the same as ``device.<action>(...)``); returns when the device is done."""
        return await self._lab._call(self.id, action, args)

    async def wait_for(self, predicate, timeout: float = 30) -> dict:
        """Wait until the device is ready and ``predicate(state)`` is true; returns the state. Raises TimeoutError."""
        return await self._lab._wait_for(self.id, predicate, timeout)

    async def wait_ready(self, timeout: float = 30) -> dict:
        """Wait until the device is ready (registered and running); returns its state."""
        return await self._lab._wait_for(self.id, lambda state: True, timeout)

    async def restart(self) -> None:
        """Stop the worker of this device and start it again."""
        await self._lab.restart_device(self.id)

    async def get_logs(self, level: str | None = None, since: int = 0, limit: int = 200) -> list[dict]:
        """Log entries of this device (see ``lab.get_logs``)."""
        return await self._lab.get_logs(f"device:{self.id}", level, since, limit)

    @property
    def channels(self) -> "AsyncChannels":
        """The device's own channels: ``lab.stage.channels[1]`` by index, ``lab.stage.channels["qwp"]`` by name, ``for channel in
        lab.stage.channels``, ``len(...)``. Short: ``lab.stage[1]``, ``lab.stage["qwp"]``, ``lab.stage.qwp``. A part has the same
        (``lab.daq.inputs.channels[2]``, ``lab.daq.inputs[2]``)."""
        return AsyncChannels(self, "channels")

    def __getitem__(self, key: int | str) -> "AsyncChannel":
        """``lab.stage[1]``, ``lab.stage["qwp"]``: short for ``lab.stage.channels[...]``, as on a part (``lab.daq.inputs[2]``)."""
        return self.channels[key]

    def __len__(self) -> int:
        return len(self.channels)

    def __iter__(self):
        return iter(self.channels)

    def __bool__(self) -> bool:
        return True  # a device without channels has len() 0 and is still there

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        schema = self._info.get("schema")
        names = [a["name"] for a in (schema or {}).get("actions", [])]
        if schema is not None and name not in names:
            mounts = _mounts(self._info)
            if name in mounts:
                return AsyncPart(self, name)  # lab.laser.aom, lab.osc.generator
            lists = channel_lists(self._info.get("state") or {})
            channels = [c.get("name") for found in lists.values() for c in found]
            if name in channels:
                return AsyncChannel(self, name)
            own = [n for n in names if "." not in n]
            moved = [n for n in names if n.rpartition(".")[2] == name]
            if moved:  # an action of a part, called on the device (an oscilloscope's set_frequency is its generator's)
                where = " or ".join(f"lab.{self.id}.{n}(...)" for n in moved)
                raise AttributeError(f"'{name}' is an action of the part{'s' if len(moved) > 1 else ''} "
                                     f"{', '.join(repr(n.rpartition('.')[0]) for n in moved)} of '{self.id}': call {where}")
            raise AttributeError(f"Device '{self.id}' has no action, part or channel '{name}' (actions: {', '.join(own)}"
                                 + (f"; parts: {', '.join(mounts)}" if mounts else "")
                                 + (f"; channels: {', '.join(map(str, channels))}" if channels else "") + ")")

        async def call(*args: Any) -> Any:
            return await self._lab._call(self.id, name, args)

        call.__name__ = name
        return call

    def __repr__(self) -> str:
        return f"<device {self.id}>"


def _mounts(info: dict) -> list[str]:
    """The parts of a device (``aom`` of ``lab.laser.aom``): from its actions (``aom.set_on``), its profiles (``at``) and its channel lists."""
    schema = info.get("schema") or {}
    found = [a["name"].split(".")[0] for a in schema.get("actions") or [] if "." in a["name"]]
    found += [p["at"] for p in schema.get("profiles") or [] if p.get("at")]
    found += [path.removesuffix(".channels") for path in channel_lists(info.get("state") or {}) if path != "channels"]
    return list(dict.fromkeys(found))


def _no_list(device: str, path: str, lists: dict) -> str:
    """Why ``lab.<device>.<list>`` has no channels: the lists the device has instead."""
    mounts = [p.removesuffix(".channels") for p in lists]
    what = "no channels of its own" if path == "channels" else f"no list of channels '{path.removesuffix('.channels')}'"
    return f"Device '{device}' has {what}" + (f" (its lists: {', '.join(mounts)})" if mounts else "")


class AsyncChannels:
    """A list of channels of a device: ``lab.osc.channels`` (its own), ``lab.osc.generator``, ``lab.daq.inputs`` (a mounted profile's).
    ``[1]`` is a channel by its index in this list, ``["pump"]`` by its name; iterating gives every channel, ``len()`` counts them."""

    def __init__(self, device: AsyncDevice, path: str, before=None):
        self._device, self._path, self._before = device, path, before

    def _list(self) -> list[dict] | None:
        state = self._device._info.get("state") or {}
        found = channel_lists(state).get(self._path)
        if found is None:  # an empty list (a part with no channel: a PicoScope without a generator) is still a list
            node: Any = state
            for key in self._path.split("."):
                node = node.get(key) if isinstance(node, dict) else None
            return node if node == [] else None
        return found

    def __getitem__(self, key: int | str) -> "AsyncChannel":
        if isinstance(key, bool) or not isinstance(key, (int, str)):
            raise TypeError(f"A channel is asked for by its index or its name, not {key!r}")
        found = self._list()
        if found is None and self._device._info.get("state"):
            raise LabOrchestraError(_no_list(self._device.id, self._path, channel_lists(self._device._info["state"])))
        if isinstance(key, int) and found is not None:
            if not -len(found) <= key < len(found):
                raise IndexError(f"Device '{self._device.id}' has {len(found)} channels in {self._path}, no channel {key}")
            key %= len(found)
        return AsyncChannel(self._device, key, self._before, self._path)

    def __len__(self) -> int:
        return len(self._list() or [])

    def __iter__(self):
        return (self[i] for i in range(len(self)))

    def __repr__(self) -> str:
        return f"<channels {', '.join(str(c.get('name')) for c in self._list() or [])} of {self._device.id}>"


class AsyncPart(AsyncChannels):
    """A part of a device (``lab.laser.aom``, ``lab.osc.generator``, ``lab.daq.inputs``): its own state and actions, and its channels by
    index or name (``lab.daq.inputs[2]``, ``lab.daq.inputs["supply_voltage"]``), iterated and counted."""

    def __init__(self, device: AsyncDevice, mount: str, before=None):
        super().__init__(device, f"{mount}.channels", before)
        self._mount = mount

    @property
    def state(self) -> dict:
        """The part's state (``state[<mount>]`` of the device)."""
        return self._device.state.get(self._mount) or {}

    @property
    def channels(self) -> "AsyncChannels":
        """The part's channels, as a device's: ``lab.daq.inputs.channels[2]`` is ``lab.daq.inputs[2]``."""
        return AsyncChannels(self._device, self._path, self._before)

    def _actions(self) -> list[str]:
        prefix = f"{self._mount}."
        return [a["name"][len(prefix):] for a in (self._device._info.get("schema") or {}).get("actions", [])
                if a["name"].startswith(prefix) and not is_channel_action(a)]

    async def call(self, action: str, *args: Any) -> Any:
        """Calls an action of the part by its name (the same as ``part.<action>(...)``)."""
        if self._before is not None:
            await self._before()
        return await self._device._lab._call(self._device.id, f"{self._mount}.{action}", args)

    async def wait_for(self, predicate, timeout: float = 30) -> dict:
        """Wait until the device is ready and ``predicate(part_state)`` is true; returns the part's state."""
        state = await self._device.wait_for(lambda s: predicate(s.get(self._mount) or {}), timeout)
        return state.get(self._mount) or {}

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        if name not in self._actions():
            channels = [c.get("name") for c in self._list() or []]
            if name in channels:
                return AsyncChannel(self._device, name, self._before, self._path)
            schema = self._device._info.get("schema") or {}
            if name in _short(action_lists(schema), self._path) and len(channels) <= 1:  # one channel: no need to say which, as on a device
                async def single(*args: Any) -> Any:
                    if self._before is not None:
                        await self._before()
                    return await self._device._lab._call(self._device.id, f"{self._mount}.{name}", args)

                single.__name__ = name
                return single
            if name in _short(action_lists(schema), self._path):
                example = f"{self._mount}[0].{name}(...)" if channels else f"{self._mount}.<channel>.{name}(...)"
                raise AttributeError(f"'{name}' is an action of each channel of part '{self._mount}' of '{self._device.id}': call {example}")
            if schema:
                raise AttributeError(f"Part '{self._mount}' of '{self._device.id}' has no action or channel '{name}' (actions: "
                                     f"{', '.join(self._actions()) or 'none'}" + (f"; channels: {', '.join(map(str, channels))}" if channels else "") + ")")

        async def call(*args: Any) -> Any:
            return await self.call(name, *args)

        call.__name__ = name
        return call

    def __bool__(self) -> bool:
        return True  # a part without channels has len() 0 and is still there

    def __repr__(self) -> str:
        return f"<part {self._mount} of {self._device.id}>"


class AsyncChannel:
    """One channel of a device (``lab.laser.pump``, ``lab.laser.channels[0]``): the device's actions that take a channel, called without
    it, and the channel's state. The server finds the channel by its name at every call, in the list of channels that the action addresses
    (a mounted profile's own, such as an oscilloscope's ``generator.channels``)."""

    def __init__(self, device: AsyncDevice, channel: int | str, before=None, path: str | None = None):
        self._device, self._channel, self._before, self._path = device, channel, before, path

    @property
    def name(self) -> str:
        """The channel's name in scripts (``pump`` of ``lab.laser.pump``), made from its label."""
        return self.state.get("name") or str(self._channel)

    @property
    def label(self) -> str:
        """What the lab calls the channel ("Pump"), as the dashboard shows it."""
        return self.state.get("label") or self.name

    @property
    def index(self) -> int:
        """The channel's place in its list, counted from 0 (``lab.laser.channels[index]``)."""
        path, channel = self._locate(self._device.state)
        return next(i for i, c in enumerate(channel_lists(self._device.state)[path]) if c is channel)

    @property
    def state(self) -> dict:
        """The channel's part of the device's state (``{"name": "pump", "is_on": ..., ...}``)."""
        return self._find(self._device.state)

    def _find(self, state: dict) -> dict:
        return self._locate(state)[1]

    def _locate(self, state: dict) -> tuple[str, dict]:
        """The path of the channel's list and the channel."""
        lists = channel_lists(state)
        if self._path is not None and self._path not in lists:
            raise LabOrchestraError(_no_list(self._device.id, self._path, lists))
        if isinstance(self._channel, str):
            for path, found in lists.items():
                if self._path in (None, path):
                    for c in found:
                        if c.get("name") == self._channel:
                            return path, c
            names = [c.get("name") for path, found in lists.items() if self._path in (None, path) for c in found]
            raise LabOrchestraError(f"Device '{self._device.id}' has no channel '{self._channel}'"
                                    + (f" in {self._path.removesuffix('.channels')}" if self._path not in (None, "channels") else "")
                                    + f" (channels: {', '.join(map(str, names)) or 'none'})")
        found = lists[self._path]
        if not 0 <= self._channel < len(found):
            raise LabOrchestraError(f"Device '{self._device.id}' has {len(found)} channels in {self._path}, no channel {self._channel}")
        return self._path, found[self._channel]

    def _address(self) -> int | str:
        """What the server is told: the channel's name (an index is looked up in its own list, so that it cannot mean a channel of another
        list); the index itself only for the device's own list while its state is not known yet."""
        if isinstance(self._channel, str):
            return self._channel
        try:
            return self._locate(self._device._info.get("state") or {})[1].get("name") or self._channel
        except LabOrchestraError:
            if self._path == "channels" and not self._device._info.get("state"):
                return self._channel
            raise

    async def call(self, action: str, *args: Any) -> Any:
        """Calls an action of the channel by its name (the same as ``channel.<action>(...)``)."""
        if self._before is not None:
            await self._before()
        address = self._address()
        state = self._device._info.get("state") or {}
        try:
            path = self._locate(state)[0]
        except LabOrchestraError:
            path = self._path
        full = _short(action_lists(self._device._info.get("schema") or {}, state), path).get(action, action)  # set_on -> aom.set_on
        return await self._device._lab._call(self._device.id, full, args, address)

    async def wait_for(self, predicate, timeout: float = 30) -> dict:
        """Wait until the device is ready and ``predicate(channel_state)`` is true; returns the channel's state."""
        state = await self._device.wait_for(lambda s: predicate(self._find(s)), timeout)
        return self._find(state)

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        state = self._device._info.get("state") or {}
        addressed = action_lists(self._device._info.get("schema") or {}, state)
        try:
            path = self._locate(state)[0]
        except LabOrchestraError:
            path = self._path  # not known yet: the server says what is wrong at the call
        # the actions of this channel's list (an output of a DAQ device has set_voltage, not the inputs' set_range), without the part's name
        actions = _short(addressed, path)
        if name not in actions:
            raise AttributeError(f"A channel of '{self._device.id}' has no action '{name}' (actions of a channel: {', '.join(actions)})")

        async def call(*args: Any) -> Any:
            return await self.call(name, *args)

        call.__name__ = name
        return call

    def __repr__(self) -> str:
        return f"<channel {self._channel} of {self._device.id}>"


def _short(addressed: dict[str, str], path: str | None) -> dict[str, str]:
    """The actions of a channel in the list at ``path``, by the name a channel calls them (``set_frequency``) to the name on the wire
    (``generator.set_frequency``)."""
    return {a.rpartition(".")[2]: a for a, at in addressed.items() if path is None or at == path}


class AsyncLab:
    def __init__(self, url: str | None = None, token: str | None = None, name: str = "script"):
        self.url, self.token = resolve(url, token)  # on the lab PC, without a token: the passphrase of the server installed there
        self._devices: dict[str, dict] = {}
        self._synced = asyncio.Event()
        self._hub = Hub(f"{self.url}/hub/control?client={name}", self.token, on_connected=self._sync)  # name: who changes things
        self._hub.on("device")(self._on_device)
        self._hub.on("device_patch")(self._on_patch)
        self._resyncing: set[str] = set()
        self._touched: set[str] = set()
        self._waiters: list[asyncio.Future] = []
        self._subscriptions: dict[str, AsyncStream] = {}
        self._streams_hub: Hub | None = None
        self._name = name
        self._hub.on("device_removed")(lambda device_id: self._devices.pop(device_id, None) and None)

    async def connect(self, timeout: float = 10) -> Self:
        await self._hub.start()
        try:
            await self._hub.wait_connected(timeout)
            await asyncio.wait_for(self._synced.wait(), timeout)
            info = await self._hub.invoke("get_info")
        except asyncio.TimeoutError:
            await self._hub.close()
            raise TimeoutError(f"Could not connect to {self.url} within {timeout} s: is the server running, and is the address right?") from None
        except BaseException:
            await self._hub.close()
            raise
        warn_if_outdated(info.get("version"))  # a notebook's pip install is not updated with the server
        return self

    async def _stream_hub(self) -> Hub:
        """The second connection, for frames; made when the first stream is opened."""
        if self._streams_hub is None:
            self._streams_hub = Hub(f"{self.url}/hub/streaming?client={self._name}", self.token, on_connected=self._resubscribe)
            self._streams_hub.on("frame")(self._on_frame)
            await self._streams_hub.start()
        await self._streams_hub.wait_connected(10)
        return self._streams_hub

    def _on_frame(self, subscription: str, sequence: int, meta: dict, data: bytes) -> None:
        if (stream := self._subscriptions.get(subscription)) is not None:
            stream._on_frame(sequence, meta, data)

    async def _resubscribe(self) -> None:
        """After a reconnect the server knows nothing of our subscriptions: subscribe again."""
        for old_id, stream in list(self._subscriptions.items()):
            if self._streams_hub is not None and stream._id == old_id and self._streams_hub.connects > 1:
                self._subscriptions.pop(old_id)
                await stream._subscribe()

    def _stream(self, device: str, stream: str, parameters: dict | None = None, window: int = 8, max_fps: float = 30) -> AsyncStream:
        """A continuous subscription to a stream, as the dashboard has; not public (a script gets data from actions such as ``get_fft`` or
        ``get_image``). The tests of the server's flow control use it."""
        return AsyncStream(self, device, stream, parameters, window, max_fps)

    async def close(self) -> None:
        """Closes the connection to the server."""
        if self._streams_hub is not None:
            await self._streams_hub.close()
        await self._hub.close()

    async def __aenter__(self) -> Self:
        return await self.connect()

    async def __aexit__(self, *exc) -> None:
        await self.close()

    async def _sync(self) -> None:
        self._touched = set()  # devices that events told us about while we ask
        fetched = dict(await self._hub.invoke("list_devices"))
        for device_id, info in fetched.items():  # events that arrived while we were asking are newer than the answer
            self._take(device_id, info)
        for device_id in set(self._devices) - set(fetched) - self._touched:
            self._devices.pop(device_id, None)  # gone while we were away
        self._wake()
        self._synced.set()

    def _wake(self) -> None:
        waiters, self._waiters = self._waiters, []
        for waiter in waiters:
            if not waiter.done():
                waiter.set_result(None)

    async def _wait_for(self, device_id: str, predicate, timeout: float) -> dict:
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while True:
            info = self._devices.get(device_id)
            if info is not None and info.get("status") in ("ready", "degraded") and info.get("state") is not None and predicate(info["state"]):
                return info["state"]
            remaining = end - loop.time()
            if remaining <= 0:
                status = info.get("status") if info else "missing"
                raise TimeoutError(f"Device '{device_id}' ({status}) did not get there within {timeout} s")
            waiter = loop.create_future()  # no change can slip in between the check above and this registration
            self._waiters.append(waiter)
            try:
                await asyncio.wait_for(waiter, remaining)
            except asyncio.TimeoutError:
                pass

    def _take(self, device_id: str, info: dict) -> None:
        """Keeps the newer one of what we have and what we are given."""
        self._touched.add(device_id)
        known = self._devices.get(device_id)
        if known is not None and known.get("version", -1) > info.get("version", -1):
            return
        self._devices[device_id] = info

    def _on_device(self, device_id: str, info: dict) -> None:
        self._take(device_id, info)
        self._wake()

    def _on_patch(self, device_id: str, revision: int, patch: dict, version: int | None = None) -> None:
        info = self._devices.get(device_id)
        if info and info.get("state") is not None and info.get("revision", -1) + 1 == revision:
            try:
                apply_patch(info["state"], patch)
                info["revision"] = revision
                if version is not None:
                    info["version"] = version
                self._wake()
                return
            except PatchError:
                pass
        # a patch was missed or does not fit: fetch the whole device again
        if device_id not in self._resyncing:
            self._resyncing.add(device_id)
            asyncio.get_running_loop().create_task(self._resync(device_id))

    async def _resync(self, device_id: str) -> None:
        try:
            self._take(device_id, await self._hub.invoke("get_device", device_id))
            self._wake()
        except Exception:
            pass  # the next change or reconnect brings it back
        finally:
            self._resyncing.discard(device_id)

    async def _call(self, device_id: str, action: str, args: tuple, channel: int | str | None = None) -> Any:
        try:
            if channel is None:
                result = await self._hub.invoke("action", device_id, action, list(args), timeout=None)
            else:
                result = await self._hub.invoke("channel_action", device_id, channel, action, list(args), timeout=None)
        except ServerConnectionLost as e:  # say which call: a script or service may have many going
            what = f"{device_id}.{action}" + (f" (channel {channel})" if channel is not None else "")
            error = ServerConnectionLost(
                f"{e} while waiting for {what}: the call had reached the server, so it may have run on the device"
                if e.sent
                else f"{what} was not sent. {e}"
            )
            error.device, error.action, error.sent = device_id, action, e.sent
            raise error from None
        except RemoteError as e:
            e.device, e.action = device_id, action
            if e.traceback and e.type not in _REFUSALS:  # a failure of the device: its side of the story, printed with the script's traceback
                e.add_note(f"The traceback of {device_id}.{action} on the device's side:\n{e.traceback.rstrip()}")
            raise
        return decode_arrays(result, f"The result of {device_id}.{action}")  # an array in it becomes a numpy array

    async def get_recording(self) -> dict:
        """{"active": False} or name, start_time, elapsed_s, events, tags, tag_units of the running recording."""
        return await self._hub.invoke("get_recording")

    async def start_recording(self, name: str, tags: dict | None = None) -> dict:
        """Start recording every change of every device (and the data streams) under this name."""
        return await self._hub.invoke("start_recording", name, tags)

    async def stop_recording(self) -> dict:
        """Stops the recording that is going on and returns its header (name, files, end time)."""
        return await self._hub.invoke("stop_recording")

    async def discard_recording(self) -> dict:
        """Stops the recording that is going on and deletes its files (its number is given back)."""
        return await self._hub.invoke("discard_recording")

    async def take_snapshot(self, name: str, tags: dict | None = None) -> dict:
        """Save the state of all devices now, in one file."""
        return await self._hub.invoke("take_snapshot", name, tags)

    async def list_recordings(self, limit: int = 100) -> list[dict]:
        """The latest recordings and snapshots (name, time, tags, path), newest first."""
        return await self._hub.invoke("list_recordings", limit)

    def recording(self, name: str, tags: dict | None = None) -> "_AsyncRecording":
        """``async with lab.recording("scan 1", tags={...}):`` starts and, even after an error, stops it."""
        return _AsyncRecording(self, name, tags)

    async def restart_device(self, device_id: str) -> None:
        """Stops a device and starts it again (refused while a recording is going on)."""
        await self._hub.invoke("restart_device", device_id)

    # --- procedures ------------------------------------------------------------------------------------------------
    async def list_procedures(self) -> list[dict]:
        """The procedures of the workspace: name, title, doc, devices, params (name, type, default, required). A file that cannot be loaded has an ``error``."""
        return await self._hub.invoke("list_procedures", timeout=180)

    async def start_procedure(self, procedure: str, /, **params: Any) -> dict:
        """Starts a procedure with these parameters and returns the run (see :meth:`wait_for_run`). Raises ``RemoteError`` whose ``type`` is
        ``"ReservationError"`` when a device it declares is reserved by another run."""
        return await self._hub.invoke("start_procedure", procedure, params, timeout=180)

    async def get_run(self, run_id: str) -> dict:
        """A run: status (preparing, starting, running, paused, aborting, finished, failed, aborted, crashed), progress, message, result, error, ..."""
        return await self._hub.invoke("get_run", run_id)

    async def list_runs(self, limit: int = 50) -> list[dict]:
        """The latest procedure runs with status, progress and outcome, newest first."""
        return await self._hub.invoke("list_runs", limit)

    async def abort_run(self, run_id: str, force: bool = False) -> None:
        """Asks the procedure to stop (its finally blocks run). ``force=True`` kills its process at once."""
        await self._hub.invoke("abort_run", run_id, force)

    async def pause_run(self, run_id: str) -> None:
        """Pauses at the procedure's next sleep, checkpoint or device call."""
        await self._hub.invoke("pause_run", run_id)

    async def resume_run(self, run_id: str) -> None:
        """Resumes a paused procedure run."""
        await self._hub.invoke("resume_run", run_id)

    async def wait_for_run(self, run_id: str, timeout: float = 3600, check: bool = True) -> dict:
        """Waits until the run is over and returns it. A run that did not finish (failed, crashed, aborted) raises :class:`RunFailed`
        (its ``run`` has the error), unless ``check=False``. Raises TimeoutError when it is still going after ``timeout`` seconds."""
        end = asyncio.get_running_loop().time() + timeout
        while True:
            run = await self.get_run(run_id)
            if run["ended"] is not None:
                if check and run.get("status") != "finished":
                    raise RunFailed(run)
                return run
            if asyncio.get_running_loop().time() > end:
                raise TimeoutError(f"The run {run_id} is still going after {timeout} s")
            await asyncio.sleep(0.2)

    async def list_presets(self) -> list[dict]:
        """Saved parameter sets of procedures, the shipped ones included: id, title, procedure, params, the required parameters they leave open."""
        return (await self._hub.invoke("list_presets"))["presets"]

    async def start_preset(self, preset: str, /, **params) -> dict:
        """Starts a preset's procedure; ``params`` add to its parameters or replace them. Returns the run."""
        return await self._hub.invoke("start_preset", preset, params)

    async def save_preset(self, preset: str, procedure: str, /, title: str | None = None, **params) -> None:
        """Saves parameters of a procedure as a preset of the workspace (``presets.json``); the dashboard shows it as a button."""
        await self._hub.invoke("save_preset", preset, title or preset.replace("_", " ").capitalize(), procedure, params)

    async def delete_preset(self, preset: str) -> None:
        """Removes a preset of the workspace."""
        await self._hub.invoke("delete_preset", preset)

    async def list_device_files(self) -> list[dict]:
        """Python files of the workspace with the ids of the devices that use them: {"file", "devices"}."""
        return await self._hub.invoke("list_device_files")

    async def describe_device_file(self, file: str) -> dict:
        """What a device file offers, without starting it: class, doc, options (name, type, default, required), actions."""
        return await self._hub.invoke("describe_device_file", file, timeout=180)

    _KINDS = ("file", "driver", "package", "remote")  # what runs a device: exactly one of them in its entry

    async def list_drivers(self) -> list[dict]:
        """The C# drivers that can be used with ``driver=``: driver, class, doc (``driver=`` also takes the Python drivers that come with
        LabOrchestra, listed in "Add device" and on the docs' page of supported instruments)."""
        return await self._hub.invoke("list_drivers")

    async def describe_driver(self, driver: str) -> dict:
        """What a C# driver offers: its options, actions, state and profiles."""
        return await self._hub.invoke("describe_driver", driver)

    async def list_choices(self, driver: str, option: str, options: dict[str, str] | None = None) -> list[dict]:
        """The list an option of a C# driver is picked from, such as the connected units: ``[{"value": ..., "label": ...}]``.
        A list that depends on other options (the cameras of a producer) takes them as ``options``: ``{"producer": "/path/vendor.cti"}``."""
        request: dict = {"driver": driver, "option": option}
        if options is not None:
            request["options"] = {k: str(v) for k, v in options.items()}
        return await self._hub.invoke("list_choices", request)

    async def add_device(self, device_id: str, *, file: str | None = None, driver: str | None = None, package: str | None = None,
                         entry: str | None = None, remote: bool = False, python: str | None = None, config: dict | None = None,
                         description: str | None = None, auto_restart: bool | None = None) -> None:
        """Add a device to devices.json and start it. What runs it, exactly one of: a Python ``file`` of the workspace, a ``driver`` (C#, or a
        Python driver that comes with LabOrchestra), a ``package`` (``"laborchestra-elliptec==1.2"``, a folder or a wheel; ``entry`` picks
        one of its devices), or ``remote=True`` for a worker on another machine (``create_worker_token`` gives it its token). ``config`` holds
        its options (a value ``{"secret": "name"}`` refers to a secret), ``python`` the Python version or interpreter for its environment.
        The keys are those of devices.json."""
        given = {"file": file, "driver": driver, "package": package, "entry": entry, "remote": remote or None, "python": python,
                 "config": config, "description": description, "auto_restart": auto_restart}
        await self._hub.invoke("add_device", device_id, {k: v for k, v in given.items() if v is not None})

    async def list_environments(self) -> list[dict]:
        """The Python environments of the devices: key, python, dependencies, size_mb, last_used (unix time), used_by (device ids)."""
        return await self._hub.invoke("list_environments")

    async def clean_up_environments(self, older_than_days: int = 30) -> list[dict]:
        """Delete environments that no device runs in and that were not used for ``older_than_days`` days; returns those removed."""
        return await self._hub.invoke("clean_up_environments", older_than_days)

    async def list_pythons(self) -> list[dict]:
        """Pythons on this computer that a device may use (``python=`` of ``add_device``): version, path, implementation."""
        return await self._hub.invoke("list_pythons")

    async def create_worker_token(self, device_id: str, label: str | None = None) -> dict:
        """A token for a worker on another machine that runs the remote device ``device_id``. Returns ``{"token", "id", ...}``; the token is
        shown only now. Start the worker with ``laborchestra worker device.py --id <device_id> --url <server> --token <token>``."""
        return await self._hub.invoke("create_worker_token", device_id, label)

    async def list_tokens(self) -> list[dict]:
        """The tokens of remote workers, without the tokens themselves."""
        return await self._hub.invoke("list_tokens")

    async def revoke_token(self, token_id: str) -> None:
        """Revokes a token: whoever uses it cannot connect again."""
        await self._hub.invoke("revoke_token", token_id)

    async def update_device(self, device_id: str, *, file: str | None = None, driver: str | None = None, package: str | None = None,
                            entry: str | None = None, remote: bool | None = None, python: str | None = None, config: dict | None = None,
                            description: str | None = None, auto_restart: bool | None = None) -> None:
        """Change the entry of a device in devices.json: what is given replaces what was there (``config`` as a whole), the rest stays;
        ``""`` removes a text (``python=""``: the default Python again). Giving what runs it (``file``, ``driver``, ``package``, ``remote``)
        replaces the old one. The device restarts if anything but the description changed."""
        current = dict(await self.get_device_entry(device_id))
        given = {"file": file, "driver": driver, "package": package, "entry": entry, "remote": remote, "python": python,
                 "config": config, "description": description, "auto_restart": auto_restart}
        if any(given[kind] not in (None, False) for kind in self._KINDS):  # another way to run it: the old one (and its entry) goes
            for kind in (*self._KINDS, "entry"):
                current.pop(kind, None)
        for key, value in given.items():
            if value is not None:
                current[key] = value
        await self._hub.invoke("update_device", device_id, {k: v for k, v in current.items() if v not in (None, "", False) or k == "auto_restart" and v is False})

    async def remove_device(self, device_id: str) -> None:
        """Stops a device and removes it from ``devices.json`` (its file stays in the workspace)."""
        await self._hub.invoke("remove_device", device_id)

    async def get_device_entry(self, device_id: str) -> dict:
        """The entry of devices.json: file, driver or package, python, config, description."""
        return await self._hub.invoke("get_device_entry", device_id)

    async def list_secrets(self) -> list[str]:
        """Names of the stored secrets (their values are never sent back)."""
        return await self._hub.invoke("list_secrets")

    async def set_secret(self, name: str, value: str) -> None:
        """Store a secret; devices whose config has {"secret": name} are restarted."""
        await self._hub.invoke("set_secret", name, value)

    async def delete_secret(self, name: str) -> None:
        """Deletes a stored secret."""
        await self._hub.invoke("delete_secret", name)

    async def get_events(self, device: str | None = None, kind: str | None = None, since: float = 0, until: float = 0, limit: int = 500) -> list[dict]:
        """What happened to devices, oldest first (persistent, also when nothing was recording): ``kind`` is "action" (data: action, args)
        or "status" (data: status, error); ``by`` says who caused it. ``since``/``until`` are unix times."""
        return await self._hub.invoke("get_events", device, kind, since, until, limit)

    async def get_history(self, field: str | Callable[[Any], Any], since: float = 0, until: float = 0, max_points: int | None = None) -> list[list[float]]:
        """A numeric state field over time as [unix time, value] pairs, e.g. ``get_history("pressure.chamber.pressure", since=time.time() - 86400)``.
        ``field`` is its address, the device first, as in a script: a channel by its name (``pressure.chamber``) or index (``pressure.channels.1``),
        also of a part (``"osc.generator.rf_out.frequency"``); or a function of the states for a quantity made of several fields,
        ``lambda s: s.pressure.chamber.pressure / s.pressure.load_lock.pressure``: the history of each field it reads is fetched and the
        function evaluated at every stored change (with the last value of the others; leaving out the times before all of them have one).
        The server keeps a field's value when it changes, at most one per ten seconds (``history_interval_s``; a constant field adds nothing), for 30 days by default (``history_days``, set in the dashboard under Settings, Data); every stored value is returned unless you give ``max_points``, which averages a longer series down to that many points (with a function: each field it reads).
        A field that changes all the time gives about 260,000 pairs a month; more than 1,000,000 without ``max_points`` is an error that says so (give a shorter ``since`` or a ``max_points``)."""
        from . import _fields

        async def fetch(device: str, path: str) -> list[list[float]]:
            return await self._hub.invoke("get_history", device, path, since, until, 0 if max_points is None else max_points)

        states = {d: info.get("state") or {} for d, info in self._devices.items()}
        if not callable(field):
            device, _, rest = field.partition(".")
            try:
                device, path = _fields.resolve(states, field)
            except KeyError as e:
                # the field may be gone from the state now (or the device removed) while its history is still kept
                points = await fetch(device, rest)
                if points:
                    return points
                raise KeyError(e.args[0]) from None
            return await fetch(device, _fields.text(path))
        fetched: dict[tuple[str, str], list[list[float]]] = {}
        for _ in range(8):  # a function that reads other fields in some cases: those are fetched too, and it is run again
            _, reads = _fields.evaluate(field, states)
            missing = reads - set(fetched)
            if not missing and fetched:
                break
            for key in missing:
                fetched[key] = await fetch(*key)
        import copy

        base = copy.deepcopy(states)
        for device, path in fetched:
            _fields.put(base.setdefault(device, {}), _fields.setter(path), None)
        changes = sorted((t, device, path, value) for (device, path), points in fetched.items() for t, value in points)
        result: list[list[float]] = []
        i = 0
        while i < len(changes):
            t = changes[i][0]
            while i < len(changes) and changes[i][0] == t:
                _, device, path, value = changes[i]
                _fields.put(base[device], _fields.setter(path), value)
                i += 1
            try:
                value, _ = _fields.evaluate(field, base)
            except (AttributeError, KeyError, IndexError, TypeError, ValueError, ArithmeticError):
                continue  # a field it needs has no value yet
            if value is not None and (not result or result[-1][1] != value):
                result.append([t, value])
        return result

    async def add_note(self, text: str, refs: list[str] | None = None) -> str:
        """A note, optionally pointing at devices, recordings or other ids (``refs``); returns its id."""
        return await self._hub.invoke("add_note", text, refs or [])

    async def get_notes(self, ref: str | None = None, since: float = 0, limit: int = 200) -> list[dict]:
        """Notes (id, time, author, text, refs), oldest first; with ``ref`` only those that point at it."""
        return await self._hub.invoke("get_notes", ref, since, limit)

    async def get_logs(self, source: str | None = None, level: str | None = None, since: int = 0, limit: int = 200) -> list[dict]:
        """Log entries as dicts (seq, time, level, source, logger, message, traceback).

        ``source`` is "server", "device:<id>" or None for all. With ``since=0`` you get the latest entries,
        otherwise the entries after that ``seq``, so that ``since=entries[-1]["seq"]`` follows the log.
        """
        return await self._hub.invoke("get_logs", source, level, since, limit)

    @property
    def devices(self) -> list[str]:
        """The ids of all devices and services."""
        return list(self._devices)

    def __getitem__(self, device_id: str) -> AsyncDevice:
        return AsyncDevice(self, device_id)

    def __getattr__(self, name: str) -> AsyncDevice:
        if name.startswith("_"):
            raise AttributeError(name)
        return AsyncDevice(self, name)


class _AsyncRecording:
    def __init__(self, lab: AsyncLab, name: str, tags: dict | None):
        self._lab, self._name, self._tags = lab, name, tags

    async def __aenter__(self) -> AsyncLab:
        self.started = await self._lab.start_recording(self._name, self._tags)
        return self._lab

    async def __aexit__(self, exc_type, exc, tb) -> None:
        # only the recording that this block started: someone may have stopped it by hand, and may have started another one
        current = await self._lab.get_recording()
        if current.get("active") and current.get("name") == self.started.get("name") and current.get("start_time") == self.started.get("start_time"):
            await self._lab.stop_recording()


class _Recording:
    def __init__(self, lab: "Lab", name: str, tags: dict | None):
        self._lab, self._name, self._tags = lab, name, tags

    def __enter__(self) -> "Lab":
        self.started = self._lab.start_recording(self._name, self._tags)
        return self._lab

    def __exit__(self, exc_type, exc, tb) -> None:
        current = self._lab.get_recording()  # only the recording that this block started, see _AsyncRecording
        if current.get("active") and current.get("name") == self.started.get("name") and current.get("start_time") == self.started.get("start_time"):
            self._lab.stop_recording()


class SyncDevice:
    def __init__(self, lab: "Lab", device_id: str):
        self._lab = lab
        self._device = AsyncDevice(lab._async, device_id)
        self.id = device_id

    state = property(lambda self: self._device.state)
    status = property(lambda self: self._device.status)
    schema = property(lambda self: self._device.schema)
    error = property(lambda self: self._device.error)
    changed = property(lambda self: self._device.changed)

    def call(self, action: str, *args: Any) -> Any:
        return self._lab._run(self._device.call(action, *args))

    def get_logs(self, level: str | None = None, since: int = 0, limit: int = 200) -> list[dict]:
        return self._lab._run(self._device.get_logs(level, since, limit))

    def restart(self) -> None:
        self._lab._run(self._device.restart())

    def wait_for(self, predicate, timeout: float = 30) -> dict:
        """Wait until the device is ready and ``predicate(state)`` is true; returns the state. Raises TimeoutError."""
        return self._lab._run(self._device.wait_for(predicate, timeout))

    def wait_ready(self, timeout: float = 30) -> dict:
        return self._lab._run(self._device.wait_ready(timeout))

    @property
    def channels(self) -> "SyncChannels":
        """The device's own channels: ``lab.stage.channels[1]`` by index, ``lab.stage.channels["qwp"]`` by name, ``for channel in
        lab.stage.channels``, ``len(...)``. Short: ``lab.stage[1]``, ``lab.stage["qwp"]``, ``lab.stage.qwp``. A part has the same
        (``lab.daq.inputs.channels[2]``, ``lab.daq.inputs[2]``)."""
        return SyncChannels(self._lab, self._device.channels)

    def __getitem__(self, key: int | str) -> "SyncChannel":
        """``lab.stage[1]``, ``lab.stage["qwp"]``: short for ``lab.stage.channels[...]``, as on a part (``lab.daq.inputs[2]``)."""
        return self.channels[key]

    def __len__(self) -> int:
        return len(self._device)

    def __iter__(self):
        return iter(self.channels)

    def __bool__(self) -> bool:
        return True

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        async_call = getattr(self._device, name)
        if isinstance(async_call, AsyncChannel):
            return SyncChannel(self._lab, async_call)
        if isinstance(async_call, AsyncPart):
            return SyncPart(self._lab, async_call)

        def call(*args: Any) -> Any:
            return self._lab._run(async_call(*args))

        call.__name__ = name
        return call

    def __repr__(self) -> str:
        return f"<device {self.id}>"


class SyncChannels:
    """A list of channels of a device, blocking: see ``AsyncChannels``."""

    def __init__(self, lab: "Lab", channels: AsyncChannels):
        self._lab, self._channels = lab, channels

    def __getitem__(self, key: int | str) -> "SyncChannel":
        return SyncChannel(self._lab, self._channels[key])

    def __len__(self) -> int:
        return len(self._channels)

    def __iter__(self):
        return (SyncChannel(self._lab, c) for c in self._channels)

    def __repr__(self) -> str:
        return repr(self._channels)


class SyncPart(SyncChannels):
    """A part of a device (``lab.laser.aom``, ``lab.daq.inputs``), blocking: see ``AsyncPart``."""

    _channels: AsyncPart

    state = property(lambda self: self._channels.state)

    @property
    def channels(self) -> "SyncChannels":
        """The part's channels, as a device's: ``lab.daq.inputs.channels[2]`` is ``lab.daq.inputs[2]``."""
        return SyncChannels(self._lab, self._channels.channels)

    def call(self, action: str, *args: Any) -> Any:
        return self._lab._run(self._channels.call(action, *args))

    def wait_for(self, predicate, timeout: float = 30) -> dict:
        """Wait until the device is ready and ``predicate(part_state)`` is true; returns the part's state."""
        return self._lab._run(self._channels.wait_for(predicate, timeout))

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        found = getattr(self._channels, name)
        if isinstance(found, AsyncChannel):
            return SyncChannel(self._lab, found)

        def call(*args: Any) -> Any:
            return self._lab._run(found(*args))

        call.__name__ = name
        return call

    def __bool__(self) -> bool:
        return True


class SyncChannel:
    """One channel of a device (``lab.laser.pump``), blocking: see ``AsyncChannel``."""

    def __init__(self, lab: "Lab", channel: AsyncChannel):
        self._lab, self._channel = lab, channel

    name = property(lambda self: self._channel.name)
    label = property(lambda self: self._channel.label)
    index = property(lambda self: self._channel.index)
    state = property(lambda self: self._channel.state)

    def call(self, action: str, *args: Any) -> Any:
        return self._lab._run(self._channel.call(action, *args))

    def wait_for(self, predicate, timeout: float = 30) -> dict:
        """Wait until the device is ready and ``predicate(channel_state)`` is true; returns the channel's state."""
        return self._lab._run(self._channel.wait_for(predicate, timeout))

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        async_call = getattr(self._channel, name)

        def call(*args: Any) -> Any:
            return self._lab._run(async_call(*args))

        call.__name__ = name
        return call

    def __repr__(self) -> str:
        return repr(self._channel)


class Lab:
    """Blocking client. ``lab = laborchestra.connect()``, then ``lab.pressure.state``."""

    def __init__(self, url: str | None = None, token: str | None = None, timeout: float = 10, name: str = "script"):
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="laborchestra-lab", daemon=True)
        self._thread.start()
        self._async: AsyncLab = self._run(self._create(url, token, timeout, name))

    @staticmethod
    async def _create(url, token, timeout, name) -> AsyncLab:
        return await AsyncLab(url, token, name).connect(timeout)

    def _run(self, coroutine, timeout: float | None = None):
        return asyncio.run_coroutine_threadsafe(coroutine, self._loop).result(timeout)

    def close(self) -> None:
        if self._loop.is_running():
            try:
                self._run(self._async.close(), 5)
            finally:
                self._loop.call_soon_threadsafe(self._loop.stop)
                self._thread.join(5)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def get_logs(self, source: str | None = None, level: str | None = None, since: int = 0, limit: int = 200) -> list[dict]:
        return self._run(self._async.get_logs(source, level, since, limit))

    def get_events(self, device: str | None = None, kind: str | None = None, since: float = 0, until: float = 0, limit: int = 500) -> list[dict]:
        return self._run(self._async.get_events(device, kind, since, until, limit))

    def get_history(self, field: str | Callable[[Any], Any], since: float = 0, until: float = 0, max_points: int | None = None) -> list[list[float]]:
        return self._run(self._async.get_history(field, since, until, max_points))

    def add_note(self, text: str, refs: list[str] | None = None) -> str:
        return self._run(self._async.add_note(text, refs))

    def get_notes(self, ref: str | None = None, since: float = 0, limit: int = 200) -> list[dict]:
        return self._run(self._async.get_notes(ref, since, limit))

    def _stream(self, device: str, stream: str, parameters: dict | None = None, window: int = 8, max_fps: float = 30) -> SyncStream:
        """A continuous subscription (not public, see ``AsyncLab._stream``)."""
        return SyncStream(self, self._async._stream(device, stream, parameters, window, max_fps))

    def get_recording(self) -> dict:
        return self._run(self._async.get_recording())

    def start_recording(self, name: str, tags: dict | None = None) -> dict:
        return self._run(self._async.start_recording(name, tags))

    def stop_recording(self) -> dict:
        return self._run(self._async.stop_recording())

    def discard_recording(self) -> dict:
        return self._run(self._async.discard_recording())

    def take_snapshot(self, name: str, tags: dict | None = None) -> dict:
        return self._run(self._async.take_snapshot(name, tags))

    def list_recordings(self, limit: int = 100) -> list[dict]:
        return self._run(self._async.list_recordings(limit))

    def recording(self, name: str, tags: dict | None = None) -> _Recording:
        """``with lab.recording("scan 1", tags={...}):`` starts and, even after an error, stops it."""
        return _Recording(self, name, tags)

    def restart_device(self, device_id: str) -> None:
        self._run(self._async.restart_device(device_id))

    def list_procedures(self) -> list[dict]:
        return self._run(self._async.list_procedures())

    def start_procedure(self, procedure: str, /, **params: Any) -> dict:
        return self._run(self._async.start_procedure(procedure, **params))

    def get_run(self, run_id: str) -> dict:
        return self._run(self._async.get_run(run_id))

    def list_runs(self, limit: int = 50) -> list[dict]:
        return self._run(self._async.list_runs(limit))

    def abort_run(self, run_id: str, force: bool = False) -> None:
        self._run(self._async.abort_run(run_id, force))

    def pause_run(self, run_id: str) -> None:
        self._run(self._async.pause_run(run_id))

    def resume_run(self, run_id: str) -> None:
        self._run(self._async.resume_run(run_id))

    def wait_for_run(self, run_id: str, timeout: float = 3600, check: bool = True) -> dict:
        return self._run(self._async.wait_for_run(run_id, timeout, check), timeout + 5)

    def list_presets(self) -> list[dict]:
        return self._run(self._async.list_presets())

    def start_preset(self, preset: str, /, **params) -> dict:
        return self._run(self._async.start_preset(preset, **params))

    def save_preset(self, preset: str, procedure: str, /, title: str | None = None, **params) -> None:
        self._run(self._async.save_preset(preset, procedure, title=title, **params))

    def delete_preset(self, preset: str) -> None:
        self._run(self._async.delete_preset(preset))

    def list_device_files(self) -> list[dict]:
        return self._run(self._async.list_device_files())

    def describe_device_file(self, file: str) -> dict:
        return self._run(self._async.describe_device_file(file))

    def list_drivers(self) -> list[dict]:
        return self._run(self._async.list_drivers())

    def describe_driver(self, driver: str) -> dict:
        return self._run(self._async.describe_driver(driver))

    def list_choices(self, driver: str, option: str, options: dict[str, str] | None = None) -> list[dict]:
        return self._run(self._async.list_choices(driver, option, options))

    def add_device(self, device_id: str, *, file: str | None = None, driver: str | None = None, package: str | None = None,
                   entry: str | None = None, remote: bool = False, python: str | None = None, config: dict | None = None,
                   description: str | None = None, auto_restart: bool | None = None) -> None:
        self._run(self._async.add_device(device_id, file=file, driver=driver, package=package, entry=entry, remote=remote, python=python,
                                         config=config, description=description, auto_restart=auto_restart))

    def list_environments(self) -> list[dict]:
        return self._run(self._async.list_environments())

    def clean_up_environments(self, older_than_days: int = 30) -> list[dict]:
        return self._run(self._async.clean_up_environments(older_than_days))

    def list_pythons(self) -> list[dict]:
        return self._run(self._async.list_pythons())

    def create_worker_token(self, device_id: str, label: str | None = None) -> dict:
        return self._run(self._async.create_worker_token(device_id, label))

    def list_tokens(self) -> list[dict]:
        return self._run(self._async.list_tokens())

    def revoke_token(self, token_id: str) -> None:
        self._run(self._async.revoke_token(token_id))

    def update_device(self, device_id: str, *, file: str | None = None, driver: str | None = None, package: str | None = None,
                      entry: str | None = None, remote: bool | None = None, python: str | None = None, config: dict | None = None,
                      description: str | None = None, auto_restart: bool | None = None) -> None:
        self._run(self._async.update_device(device_id, file=file, driver=driver, package=package, entry=entry, remote=remote, python=python,
                                            config=config, description=description, auto_restart=auto_restart))

    def remove_device(self, device_id: str) -> None:
        self._run(self._async.remove_device(device_id))

    def get_device_entry(self, device_id: str) -> dict:
        return self._run(self._async.get_device_entry(device_id))

    def list_secrets(self) -> list[str]:
        return self._run(self._async.list_secrets())

    def set_secret(self, name: str, value: str) -> None:
        self._run(self._async.set_secret(name, value))

    def delete_secret(self, name: str) -> None:
        self._run(self._async.delete_secret(name))

    @property
    def devices(self) -> list[str]:
        return self._async.devices

    def __getitem__(self, device_id: str) -> SyncDevice:
        return SyncDevice(self, device_id)

    def __getattr__(self, name: str) -> SyncDevice:
        if name.startswith("_"):
            raise AttributeError(name)
        return SyncDevice(self, name)


def connect(url: str | None = None, token: str | None = None, timeout: float = 10, name: str = "script") -> laborchestra_lab.Lab:
    """Connect to the server (``LABORCHESTRA_URL`` / ``LABORCHESTRA_TOKEN`` if not given).

    On the lab PC, ``connect()`` needs nothing: it finds the address and passphrase of the server installed there. For another
    computer, give its address and the passphrase (or a token).

    ``name`` says who you are in the record of changes ("script", or e.g. "notebook").
    """
    return Lab(url, token, timeout, name)


async def connect_async(url: str | None = None, token: str | None = None, timeout: float = 10, name: str = "script") -> laborchestra_lab.AsyncLab:
    return await AsyncLab(url, token, name).connect(timeout)
