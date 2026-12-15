"""Runs one device in its own process and connects it to the server.

    python -m laborchestra.worker path/to/device.py --id my_device

Exit codes: 0 stopped, 1 runtime error, 2 configuration error, 3 had to be forced, 4 rejected by server.
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import contextvars
import importlib
import importlib.util
import inspect
import json
import logging
import os
import signal
import sys
import threading
import traceback
from pathlib import Path
from typing import Any, NoReturn

from ._arrays import encode as encode_arrays
from ._stdin import wait_for_end_of_stdin
from ._hub import Hub
from ._improvements import find as find_improvements
from ._load import load_file
from ._schema import (
    action_methods,
    action_schema,
    _SNAKE,
    check_name,
    check_plain_functions,
    coerce,
    coerce_arguments,
    coerce_typed,
    config_options,
    list_choices,
    state_size_problems,
    validate_state,
)
from ._channels import mark_inverted, name_channels
from ._patch import diff
from ._state import plain
from . import __version__
from .device import Device
from ._versions import warn_if_outdated
from .errors import RemoteError, SchemaError, ServerConnectionLost
from ._local import resolve

EXIT_OK, EXIT_ERROR, EXIT_CONFIG, EXIT_FORCED, EXIT_AUTH = 0, 1, 2, 3, 4
log = logging.getLogger("laborchestra.worker")

# who called the action that is running ("ui", "script", "device:other", ...); state changes during it are attributed to them
_current_caller: contextvars.ContextVar[str | None] = contextvars.ContextVar("lab_caller", default=None)


DEVICES_GROUP = "laborchestra.devices"
WIDGETS_GROUP = "laborchestra.widgets"


RECONNECT_MAX_S = 30.0  # longest wait between attempts to reach an instrument that went away
RUN_STOP_S = 1.5  # how long run() has to end after a stop; close() follows only once it has
STOP_S = 3.0  # then the process ends, also when close() hangs (the server ends it after 4 s: WorkerSupervisor.StopGrace)


def _entry_points(group: str):
    from importlib.metadata import entry_points

    return list(entry_points(group=group))


def entry_point_info() -> dict:
    """What the installed packages offer LabOrchestra: devices (entry point group ``laborchestra.devices``, ``name = "module:Class"``) and
    widgets (group ``laborchestra.widgets``, ``name = "package.folder"``: that package's folder holds ``<name>.js``, a built ES module with
    the widget's default export and ``meta``; ``name`` is snake_case). Nothing is imported here, not even the package's ``__init__.py``:
    this only reads the packages' metadata and looks for the files, so that it is quick and cannot fail on a broken driver."""
    devices = [
        {"name": ep.name, "value": ep.value, "package": ep.dist.name if ep.dist else None, "version": ep.dist.version if ep.dist else None}
        for ep in sorted(_entry_points(DEVICES_GROUP), key=lambda e: e.name)
    ]
    widgets = []
    for ep in sorted(_entry_points(WIDGETS_GROUP), key=lambda e: e.name):
        found = {"name": ep.name, "value": ep.value, "package": ep.dist.name if ep.dist else None, "file": None, "error": None}
        try:
            if not _SNAKE.match(ep.name):
                found["error"] = f"The widget name '{ep.name}' must be snake_case (lowercase letters, digits, underscores): rename the entry point and its .js file"
            else:
                folders, problem = _package_folders(ep.value)
                candidate = next((Path(f) / f"{ep.name}.js" for f in folders if (Path(f) / f"{ep.name}.js").is_file()), None)
                if problem:
                    found["error"] = problem
                elif candidate is None:
                    found["error"] = f"The folder of {ep.value} has no {ep.name}.js (searched {', '.join(folders)}): build the widget into it and list it in package-data"
                else:
                    found["file"] = str(candidate)
        except Exception as e:  # a broken package must not hide the others
            found["error"] = f"{type(e).__name__}: {e}"
        widgets.append(found)
    return {"devices": devices, "widgets": widgets}


def _package_folders(dotted: str) -> tuple[list[str], str | None]:
    """The folders of the package ``dotted`` (several for a namespace package), found without importing it: only the top-level name is
    looked up (which runs no code of the package), the rest is walked as folders. A module that is no package is refused."""
    top, *rest = dotted.split(".")
    spec = importlib.util.find_spec(top)
    if spec is None:
        return [], f"The package {top} is not installed in this environment"
    folders = list(spec.submodule_search_locations or [])
    if not folders:
        return [], f"{dotted} must name a package (a folder) that holds the widget's .js file, not the module {top}"
    for i, part in enumerate(rest):
        inner = [str(Path(f) / part) for f in folders if (Path(f) / part).is_dir()]
        if not inner:
            here = ".".join([top, *rest[: i + 1]])
            is_module = any((Path(f) / f"{part}.py").is_file() for f in folders)
            return [], (f"{dotted} must name a package (a folder) that holds the widget's .js file, not the module {here}" if is_module
                        else f"There is no package {here} (searched {', '.join(folders)})")
        folders = inner
    return folders, None


def _load_entry_point(name: str) -> type[Device]:
    entries = _entry_points(DEVICES_GROUP)
    chosen = [e for e in entries if e.name == name] if name else entries
    if not chosen:
        offered = ", ".join(sorted(e.name for e in entries)) or "none"
        raise SchemaError(f"No installed package offers a device '{name}' (entry point group {DEVICES_GROUP}; found: {offered})" if name else f"No installed package offers a device (entry point group {DEVICES_GROUP})")
    if len(chosen) > 1:
        offered = ", ".join(sorted(f"{e.name} (from {e.dist.name if e.dist else 'an unknown package'})" for e in chosen))
        raise SchemaError(f"Several devices are offered ({offered}): name the one to run with \"entry\" in devices.json")
    cls = chosen[0].load()
    if not (isinstance(cls, type) and issubclass(cls, Device)):
        raise SchemaError(f"The entry point {chosen[0].name} = {chosen[0].value} is not a Device class")
    return cls


def _warn_without_numpy(path: str) -> None:
    """A file that asks another device for an array (get_fft, get_image) needs numpy in its own environment: say so at the start, not at the first call
    (which would fail with an ImportError only after the whole result had come over the network)."""
    if importlib.util.find_spec("numpy") is not None:
        return
    import ast

    try:
        tree = ast.parse(Path(path).read_text("utf-8", errors="replace"))
    except (OSError, SyntaxError):
        return
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("get_fft", "get_image"):
            log.warning("%s() returns a numpy array, and numpy is not installed in this device's environment: every such call will fail with an ImportError "
                        'after the data has arrived. Add it to the header of %s: # dependencies = ["numpy"]', node.func.attr, Path(path).name)
            return


def load_class(target: str) -> type[Device]:
    if target.startswith("entry:"):  # a device that an installed package offers: entry:<name>
        return _load_entry_point(target[len("entry:"):])
    path = target
    if path.endswith(".py") or os.path.isfile(path):
        module = load_file(path, f"lab_device_{Path(path).stem}")
        _warn_without_numpy(path)
    else:
        module = importlib.import_module(path)
    found = {
        n: c
        for n, c in vars(module).items()
        if isinstance(c, type) and issubclass(c, Device) and c is not Device and c.__module__ == module.__name__
    }
    if not found:
        raise SchemaError(f"{path} defines no Device class")
    if len(found) > 1:
        raise SchemaError(f"{path} defines {len(found)} Device classes ({', '.join(found)}): a file is one device class; put each device class in its own file; code they share can go into a module whose name starts with _ (devices/_common.py), which the devices import and which is not listed as a driver")
    return next(iter(found.values()))


def _profile_schema(cls: type[Device]) -> dict:
    """The profiles of a device and the units of its fields. A driver that does not fit a profile it names is refused, with what is wrong."""
    from .device import parts
    from .profiles import check_driver, device_profiles, units

    all_units: dict[str, str] = {}
    profiles = device_profiles(cls)
    for profile in profiles:
        if problems := check_driver(profile, cls):
            owner = f"{cls.__name__}.{profile.mount}" if profile.mount else cls.__name__
            raise SchemaError(f"{owner} says it is a {profile.name} (version {profile.version}), but " + "; ".join(problems))
        all_units.update(units(profile))
    for mount, part in parts(cls).items():
        all_units.update({f"{mount}.{key}": unit for key, unit in type(part).units.items()})
        if mount in cls.state:
            raise SchemaError(f"{cls.__name__} has a part '{mount}' and a state field of that name: the part's state lives there")
    all_units.update(cls.units)
    return {"profiles": [{"name": p.name, "version": p.version, **({"at": p.mount} if p.mount else {})} for p in profiles], "units": all_units}


def _check_persist(keys: list, state: dict, where: str) -> None:
    """A persisted key is a key of the state, or ``<list>.*.<field>``: a field of every element of a list (``channels.*.target_position``)."""
    for key in keys:
        if isinstance(key, str) and key.count(".") == 2 and key.split(".")[1] == "*":
            name, _, field = key.split(".")
            check_name(name, "Persisted state key")
            check_name(field, f"Field of persisted '{key}'")
            if not isinstance(state.get(name), list):
                raise SchemaError(f"Persisted '{key}': '{name}' is not a list in the state of {where}")
            continue
        check_name(key, "Persisted state key")
        if key not in state:
            raise SchemaError(f"Persisted key '{key}' is not in the state of {where}")


def _persisted_values(keys: list, state: dict) -> dict:
    values = {}
    for key in keys:
        if "." in key:  # <list>.*.<field>: one value per element, None where an element has none
            name, _, field = key.split(".")
            if isinstance(state.get(name), list):
                values[key] = [item.get(field) if isinstance(item, dict) else None for item in state[name]]
        elif key in state:
            values[key] = state[key]
    return values


def _restore(keys: list, state: dict, saved: dict, where: str) -> None:
    """Puts saved values into the state before connect(). A list that is shorter than the saved one (a driver that makes its channels in
    connect()) gets an element per saved one, holding only the saved fields: connect() reads them before it builds the list."""
    for key, value in saved.items():
        if key not in keys:
            log.warning("Ignoring the saved setting '%s%s' (not in persist)", where, key)
        elif "." not in key:
            state[key] = value
        elif isinstance(value, list):
            name, _, field = key.split(".")
            items = state[name]
            for i, item in enumerate(value):
                if item is None:
                    continue
                while len(items) <= i:
                    items.append({})
                if isinstance(items[i], dict):
                    items[i][field] = item


# what says that the instrument cannot be reached (switched off, unplugged, the port missing or taken by another program): the device is
# offline and connects again by itself. The same everywhere: the first connect(), run(), an action, and a reconnect. pyserial's errors are
# OSErrors; a driver on laborchestra.transport raises ConnectionLost (a ConnectionError) or TransportTimeout (a TimeoutError).
LOST = (ConnectionError, TimeoutError, OSError)


def saved_settings(device: Device, state: dict) -> dict:
    """What the device keeps over a restart (its ``persist`` keys and those of its parts, under the part's name), from a plain ``state``."""
    from .device import parts

    values = _persisted_values(type(device).persist, state)
    for mount, part in parts(type(device)).items():
        if type(part).persist and isinstance(state.get(mount), dict):
            values[mount] = _persisted_values(type(part).persist, state[mount])
    return values


def restore_settings(device: Device, settings: dict) -> None:
    """Puts saved settings into the device's state, before its connect()."""
    from .device import parts

    kept = {mount: type(part).persist for mount, part in parts(type(device)).items() if type(part).persist}
    _restore(type(device).persist, device.state, {k: v for k, v in settings.items() if k not in kept}, "")
    for mount, persist in kept.items():  # a part's values, saved under its name
        if isinstance(settings.get(mount), dict):
            _restore(persist, device.state[mount], settings[mount], f"{mount}.")


def build_schema(device_id: str, cls: type[Device], actions: dict) -> dict:
    check_plain_functions(cls, actions)
    _check_persist(cls.persist, cls.state, cls.__name__)
    from .device import parts

    for mount, part in parts(cls).items():  # a part's own persist list: keys of the part's state
        _check_persist(type(part).persist, type(part)._initial_state, f"{cls.__name__}.{mount}")
    options = config_options(cls, Device)
    improvements, kept = find_improvements(cls, options)
    return {
        "id": device_id,
        "class": cls.__name__,
        "doc": inspect.cleandoc(cls.__doc__) if cls.__doc__ else None,
        "laborchestra_version": __version__,
        "widget": getattr(cls, "widget", None),  # the built-in widget of the client for this device, if any
        "kind": getattr(cls, "kind", "device"),  # "service": a background task (laborchestra.Service)
        "config": options,
        "actions": [action_schema(n, f) for n, f in sorted(actions.items())],
        "persist": [*cls.persist, *(f"{mount}.{key}" for mount, part in parts(cls).items() for key in type(part).persist)],
        "improvements": improvements,  # what a newer LabOrchestra offers that this file does not use yet (see _improvements)
        "improvements_skipped": kept,  # ids the file keeps as it is on purpose ("# laborchestra: skip <id>")
        **_profile_schema(cls),
    }


def coerce_config(cls: type[Device], config: dict) -> dict:
    infos: dict = {}
    options = {o["name"]: o for o in config_options(cls, Device, infos)}
    unknown = sorted(set(config) - set(options))
    if unknown:
        raise SchemaError(f"Unknown option(s): {', '.join(unknown)} (available: {', '.join(options) or 'none'})")
    missing = [n for n, o in options.items() if o["required"] and n not in config]
    if missing:
        raise SchemaError(f"Missing required option(s): {', '.join(missing)}")
    return {
        n: coerce_typed(v, infos[n], f"Option '{n}'") if n in infos else coerce(v, options[n]["type"], f"Option '{n}'", allow_none=options[n]["default"] is None)
        for n, v in config.items()
    }


class _LogForwarder(logging.Handler):
    """Collects log records (from any thread) so that they can be sent to the server in batches."""

    def __init__(self):
        super().__init__(level=logging.INFO)
        self.loop: asyncio.AbstractEventLoop | None = None
        self.wake: asyncio.Event | None = None
        self.buffer: collections.deque = collections.deque(maxlen=1000)

    def attach(self, loop: asyncio.AbstractEventLoop, wake: asyncio.Event) -> None:
        self.loop, self.wake = loop, wake
        if self.buffer:
            wake.set()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.buffer.append(
                {
                    "time": record.created,
                    "level": record.levelname,
                    "logger": record.name,
                    "message": record.getMessage(),
                    "traceback": "".join(traceback.format_exception(*record.exc_info)) if record.exc_info else None,
                }
            )
            if self.loop is not None:
                self.loop.call_soon_threadsafe(self.wake.set)
        except RuntimeError:  # the loop is already closed
            pass
        except Exception:
            self.handleError(record)


class Worker:
    def __init__(
        self,
        target: str,
        device_id: str,
        url: str,
        token: str | None,
        config: dict,
        watch_stdin: bool,
        forwarder: _LogForwarder,
        settings: dict | None = None,
    ):
        self.target, self.device_id, self.url, self.token = target, device_id, url.rstrip("/"), token
        self.forwarder = forwarder
        self.config, self.watch_stdin = config, watch_stdin
        self.settings: dict = settings or {}
        self._saved_settings: dict = {}
        self._reconnecting = False  # a reconnect started by an action (a device without run())
        self._sent: dict = {}  # the state the server has
        self._callers: set[str] = set()
        self._callers_lock = threading.Lock()
        self.exit_code = EXIT_OK
        self._registered_gen = -1  # the connection generation we registered on; -1: never, so nothing is sent before
        self._run_thread: threading.Thread | None = None
        self._profile_problems: set[str] = set()
        self._name_problems: set[str] = set()  # what is wrong with the option channel_names (logged once each)
        self._size_problems: set[str] = set()
        self._run_task: asyncio.Task | None = None

    # ---------------------------------------------------------------------------------------
    def run(self) -> int:
        try:
            self._prepare()
        except Exception as e:
            log.error("Cannot start %s: %s", self.device_id, e, exc_info=not isinstance(e, (SchemaError, TypeError)))
            return EXIT_CONFIG
        return asyncio.run(self._main())

    def _prepare(self) -> None:
        cls = load_class(self.target)
        self.actions = action_methods(cls)
        self.schema = build_schema(self.device_id, cls, self.actions)
        config = coerce_config(cls, self.config)
        self.device = cls()
        self.device._setup(self.device_id, config, self._make_lab)
        restore_settings(self.device, self.settings)  # saved values replace the defaults of the persisted keys
        self._saved_settings = self._persisted(plain(self.device.state))
        validate_state(plain(self.device.state))

    def _make_lab(self):
        from .lab import Lab

        return Lab(self.url, self.token)

    # ---------------------------------------------------------------------------------------
    async def _main(self) -> int:
        self._conn_tasks: set = set()
        self.loop = asyncio.get_running_loop()
        self.stop = asyncio.Event()
        self.dirty = asyncio.Event()
        self._flush_lock = asyncio.Lock()
        self.log_wake = asyncio.Event()
        self.forwarder.attach(self.loop, self.log_wake)
        self._install_signal_handlers()
        if self.watch_stdin:
            threading.Thread(target=self._watch_stdin, name="stdin-watch", daemon=True).start()

        unreachable = None
        try:
            await self._hook(self.device.connect)
        except LOST as e:  # the instrument is switched off or unplugged: offline, not a broken driver
            unreachable = e
            log.warning("Cannot reach the instrument: %s", self._reason(e))
            self.device.offline(self._reason(e))  # reported when the device registers
        except Exception:
            log.exception("connect() failed")
            return EXIT_ERROR

        self.hub = Hub(f"{self.url}/hub/devices", self.token, on_connected=self._register)
        self.hub.on("call")(self._on_call)
        object.__setattr__(self.device, "_state_hook", self._on_state_changed)
        object.__setattr__(self.device, "_connection_hook", self._on_connection_changed)
        await self.hub.start()
        background = [
            asyncio.create_task(self._flush_loop()),
            asyncio.create_task(self._log_loop()),
            asyncio.create_task(self._watch_hub()),
        ]
        if unreachable is None:
            self._start_run()
        else:
            self._run_task = asyncio.create_task(self._connect_then_run())

        await self.stop.wait()
        return await self._shutdown(background)

    async def _shutdown(self, background: list) -> int:
        timer = threading.Timer(STOP_S, lambda: os._exit(EXIT_FORCED))  # last resort for stuck drivers (a close() that hangs)
        timer.daemon = True
        timer.start()
        self.device._stop.set()
        # close() only once run() has ended, so that it never pulls the instrument away from a run() that still uses it
        ended = True
        if self._run_task:
            self._run_task.cancel()
            _, pending = await asyncio.wait([self._run_task], timeout=RUN_STOP_S)
            ended = not pending
        if self._run_thread:
            await self.loop.run_in_executor(None, self._run_thread.join, RUN_STOP_S)
            ended = not self._run_thread.is_alive()
        if ended:
            try:
                await self._hook(self.device.close)
            except Exception:
                log.exception("close() failed")
        else:
            log.warning("run() did not end within %.1f s of the stop (does it check self.running and wait with self.sleep?): close() is not called "
                        "while run() may still use the instrument; the process ends, which releases its ports and handles", RUN_STOP_S)
        for task in background:
            task.cancel()
        await self._send_logs(timeout=1.0)  # the last messages (also those of close())
        await self.hub.close()
        timer.cancel()
        return self.exit_code

    def _fail(self, code: int = EXIT_ERROR) -> None:
        self.exit_code = code
        self.stop.set()

    async def _hook(self, fn) -> None:
        await self.loop.run_in_executor(None, fn)  # hooks are plain functions (async def is refused in v1)

    def _install_signal_handlers(self) -> None:
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                self.loop.add_signal_handler(sig, self.stop.set)
            except (NotImplementedError, RuntimeError):
                signal.signal(sig, lambda *_: self.loop.call_soon_threadsafe(self.stop.set))

    def _watch_stdin(self) -> None:
        """The server keeps our stdin open; end of input means: stop (also when the server dies)."""
        wait_for_end_of_stdin()
        self.loop.call_soon_threadsafe(self.stop.set)

    async def _watch_hub(self) -> None:
        while True:
            await asyncio.sleep(0.5)
            if self.hub.fatal:
                log.error("%s", self.hub.fatal)
                self._fail(EXIT_AUTH)
                return

    # run() of the device -------------------------------------------------------------------
    def _start_run(self) -> None:
        fn = type(self.device).run
        if fn is Device.run:
            return
        self._run_thread = threading.Thread(target=self._run_sync, name="device-run", daemon=True)
        self._run_thread.start()

    def _run_sync(self) -> None:
        try:
            while True:
                try:
                    self.device.run()
                    log.info("run() finished")
                    return
                except LOST as e:
                    lost = e
                if not self._reconnect_sync(lost):
                    return
        except Exception:
            log.exception("run() failed")
            self.loop.call_soon_threadsafe(self._fail)

    async def _connect_then_run(self) -> None:
        """The first connect() failed because the instrument cannot be reached: try again with backoff, then start run()."""
        if await self._reconnect(None):
            self._run_task = None
            self._start_run()

    async def _reconnect(self, e: BaseException | None) -> bool:
        return await self.loop.run_in_executor(None, self._reconnect_sync, e)

    def _lost_in_action(self, e: BaseException) -> None:
        """An action found the instrument gone. A device with run() finds out there too; one without is made offline and connects again here."""
        if type(self.device).run is not Device.run or self.device.__dict__.get("_offline_reason") is not None or self._reconnecting:
            return
        self._reconnecting = True

        async def again() -> None:
            try:
                await self._reconnect(e)
            finally:
                self._reconnecting = False

        task = asyncio.ensure_future(again())
        self._conn_tasks.add(task)
        task.add_done_callback(self._conn_tasks.discard)

    # connection loss: offline, then close/connect again with backoff ---------------------------
    @staticmethod
    def _reason(e: BaseException) -> str:
        return str(e) or type(e).__name__

    def _backoffs(self):
        delay = 1.0
        while True:
            yield delay
            delay = min(delay * 2, RECONNECT_MAX_S)

    def _reconnect_sync(self, e: BaseException) -> bool:
        """Blocks until the instrument is back (True) or the device is asked to stop (False)."""
        device = self.device
        if e is not None:
            log.warning("Connection lost: %s", self._reason(e))
            device.offline(self._reason(e))
        for delay in self._backoffs():
            if device._stop.wait(delay):
                return False
            try:
                try:
                    device.close()
                except Exception:
                    log.debug("close() after connection loss failed", exc_info=True)
                device.connect()
            except LOST as err:
                log.debug("Reconnect failed: %s", self._reason(err))
                device.offline(self._reason(err))
                continue
            except Exception:  # not the instrument being away: a broken driver, which must not stay "offline" for good without a word
                log.exception("connect() failed")
                self.loop.call_soon_threadsafe(self._fail)
                return False
            log.info("Connection restored")
            device.online()
            return True
        return False

    def _on_connection_changed(self) -> None:
        reason = self.device.__dict__.get("_offline_reason")
        try:
            self.loop.call_soon_threadsafe(self._send_connection, reason)
        except RuntimeError:
            pass  # the loop is gone: shutting down

    def _send_connection(self, reason: str | None) -> None:
        task = asyncio.ensure_future(self.hub.send("set_offline", reason) if reason is not None else self.hub.send("set_online"))
        self._conn_tasks.add(task)
        task.add_done_callback(self._conn_tasks.discard)

    def _on_state_changed(self) -> None:
        caller = _current_caller.get()
        if caller:
            with self._callers_lock:
                self._callers.add(caller)
        self.loop.call_soon_threadsafe(self.dirty.set)

    def _take_callers(self) -> str:
        with self._callers_lock:
            callers, self._callers = self._callers, set()
        return ",".join(sorted(callers)) or "device"

    # protocol --------------------------------------------------------------------------------
    def _persisted(self, state: dict) -> dict:
        return saved_settings(self.device, state)

    async def _save_settings(self, state: dict) -> None:
        values = self._persisted(state)
        if values != self._saved_settings:
            self._saved_settings = values
            await self.hub.send("save_settings", values)

    def _snapshot(self) -> dict:
        for _ in range(5):
            try:
                snapshot = plain(self.device.state)
            except RuntimeError:  # changed by another thread while copying
                continue
            # the names of the channels are the framework's, not the driver's
            problems = name_channels(snapshot, self.device.channel_names, set(self.actions))
            mark_inverted(snapshot, self.device.inverted_channels)
            for problem in problems:
                if problem not in self._name_problems:
                    log.error("Option channel_names: %s", problem)
            self._name_problems = set(problems)
            return snapshot
        raise RuntimeError("Could not take a consistent snapshot of the state")

    async def _register(self) -> None:
        generation = self.hub.connects
        snapshot = self._snapshot()
        self._check_profiles(snapshot)
        self._check_size(snapshot)
        server_version = await self.hub.invoke("register", self.schema, snapshot)  # an older server answers nothing
        warn_if_outdated(server_version if isinstance(server_version, str) else None)  # a remote worker's package is not updated with the server
        reason = self.device.__dict__.get("_offline_reason")
        if reason is not None:
            await self.hub.invoke("set_offline", reason)  # a new connection starts as ready: say again that the instrument is away
        self._sent = snapshot
        self._registered_gen = generation

    def _check_profiles(self, state: dict) -> None:
        """Warns (once per problem, until it is gone) when the state does not fit a profile of the device. The update is still sent: a
        device that is a little wrong must stay visible; the log (an error, so that ``get_problems`` shows it) says what to fix."""
        from .profiles import check_state, device_profiles

        if self.device.__dict__.get("_offline_reason") is not None:
            return  # the state of an offline device is its last values (or saved ones waiting for connect()), not a reading
        current = {f"{p.name}: {problem}" for p in device_profiles(type(self.device)) for problem in check_state(p, state)}
        if self._profile_problems and not current:
            log.info("The state fits the profile again")  # ends the errors above for get_problems
        for problem in sorted(current - self._profile_problems):
            log.error("The state does not fit the profile (%s)", problem)
        self._profile_problems = current

    def _check_size(self, state: dict) -> None:
        """Reports (an error, once per problem, until it is gone) a state that is too large to follow: every change goes to every dashboard
        and into the event log. The update is still sent; the fix is the driver's (keep series behind an action)."""
        current = set(state_size_problems(state))
        if self._size_problems and not current:
            log.info("The state is small enough again")  # ends the errors above for get_problems
        for problem in sorted(current - self._size_problems):
            log.error("The state is too large (%s): keep only current values in it, and give a history, a spectrum or a list of points out through an action", problem)
        self._size_problems = current

    async def _flush_loop(self) -> None:
        while True:
            await self.dirty.wait()
            await asyncio.sleep(0.05)  # collect further changes
            if not await self._flush():
                await asyncio.sleep(0.1)  # not registered on this connection yet

    async def _flush(self) -> bool:
        """Send what changed in the state. False if that is not possible yet (not registered on this connection)."""
        async with self._flush_lock:  # one at a time: patches must reach the server in order
            if self._registered_gen != self.hub.connects:
                return False
            self.dirty.clear()
            try:
                state = self._snapshot()
                validate_state(state)
                self._check_profiles(state)
                self._check_size(state)
                patch = diff(self._sent, state)
                by = self._take_callers()
                if patch:
                    try:
                        await self.hub.invoke("patch_state", patch, by)
                    except RemoteError as e:
                        log.warning("The server rejected a state patch (%s), sending the whole state", e)
                        await self.hub.invoke("replace_state", state)
                    self._sent = state
                await self._save_settings(state)
            except SchemaError as e:
                log.error("Rejected state update: %s", e)
            except (ServerConnectionLost, asyncio.TimeoutError):
                pass  # the full state is sent again after reconnecting
            except RemoteError as e:
                log.warning("Server rejected the state update: %s", e)
            except Exception:  # anything else must not end the loop: then no change would ever be sent again, without a word
                log.exception("Sending the state failed")
            return True

    async def _send_logs(self, timeout: float | None = None) -> None:
        while self.forwarder.buffer and self._registered_gen == self.hub.connects and self.hub.is_connected:
            batch = [self.forwarder.buffer.popleft() for _ in range(min(200, len(self.forwarder.buffer)))]
            try:
                await asyncio.wait_for(self.hub.send("log", batch), timeout or 10)
            except Exception:
                self.forwarder.buffer.extendleft(reversed(batch))  # try again later
                return

    async def _log_loop(self) -> None:
        while True:
            await self.log_wake.wait()
            await asyncio.sleep(0.2)  # collect a batch
            self.log_wake.clear()
            if self.forwarder.buffer and self._registered_gen != self.hub.connects:
                await asyncio.sleep(0.5)  # not registered on this connection yet
                self.log_wake.set()
                continue
            await self._send_logs()
            if self.forwarder.buffer:
                await asyncio.sleep(1)
                self.log_wake.set()

    def _owner(self, name: str) -> Any:
        """What an action is called on: the device, or for ``generator.set_on`` its part ``generator``."""
        mount, dot, _ = name.rpartition(".")
        return getattr(self.device, mount) if dot else self.device

    def _in_context(self, caller: str | None, fn, owner, arguments: list) -> Any:
        token = _current_caller.set(caller)  # threads of the executor do not inherit the context
        try:
            return fn(owner, *arguments)
        finally:
            _current_caller.reset(token)

    async def _on_call(self, name: str, args: list | None, caller: str | None = None) -> Any:
        fn = self.actions.get(name)
        if fn is None:
            raise LookupError(f"Device '{self.device_id}' has no action '{name}' (actions: {', '.join(self.actions)})")
        try:  # arguments that do not fit the action (count, type, a value outside a Literal): the caller's mistake, nothing ran
            arguments = coerce_arguments(fn, list(args or []))
        except (TypeError, ValueError) as e:
            self.device.log.info("Action %s refused: %s", name, e)
            raise
        try:  # actions are plain functions (async def is refused in v1), run in a thread of their own
            result = await self.loop.run_in_executor(None, self._in_context, caller, fn, self._owner(name), arguments)
        except Exception as e:
            if isinstance(e, InterruptedError):  # a stop that was asked for: the caller hears about it, the log needs no traceback
                self.device.log.info("Action %s was stopped: %s", name, e)
            elif isinstance(e, LOST):  # the instrument is away: offline (the log of the reconnect says it), no traceback
                self.device.log.info("Action %s failed, the instrument cannot be reached: %s", name, self._reason(e))
                self._lost_in_action(e)
            elif _is_refusal(e, fn):  # a value the action refuses on purpose: the caller hears why, the log needs no traceback
                self.device.log.info("Action %s refused: %s", name, e)
            else:
                self.device.log.warning("Action %s failed: %s: %s", name, type(e).__name__, e, exc_info=True)
            await self._flush()  # what the action changed before it failed
            raise
        # the caller must find the effects of the action in the state when the answer arrives: send the changes first
        await self._flush()
        return encode_arrays(plain(result))  # a numpy array goes as {"ndarray": ...}: the caller gets a numpy array


def _die_with_parent() -> None:
    """Linux: have the kernel kill this worker when the server ends, also when it is stuck in a driver call and cannot notice that its
    input ended (a worker holding the GIL). The server starts workers from a thread that lives as long as it does."""
    try:
        import ctypes

        ctypes.CDLL(None, use_errno=True).prctl(1, 9)  # PR_SET_PDEATHSIG, SIGKILL
    except Exception as e:  # not fatal: the end of input still stops a worker that is not stuck
        logging.getLogger("laborchestra").debug("Could not set PR_SET_PDEATHSIG: %s", e)


def build_parser(prog: str = "laborchestra worker") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Run one LabOrchestra device in this process, connected to a server (for a device on another computer: see the guide Remote workers).",
        epilog=f"Exit codes: {EXIT_OK} the device was stopped, {EXIT_ERROR} it failed, {EXIT_CONFIG} invalid arguments or a device that cannot be "
        f"loaded, {EXIT_FORCED} it did not stop in time and was ended, {EXIT_AUTH} the server refused the connection (the token, or another "
        "version of the protocol).",
    )
    parser.add_argument("target", nargs="?", help="path/to/device.py, a module (package.module), or entry:<name> (a device an installed package offers); the file or module has one Device class")
    parser.add_argument("--id", help="device id (snake_case; or LABORCHESTRA_DEVICE_ID)")
    parser.add_argument("--url", help="the LabOrchestra server (or LABORCHESTRA_URL; default: the one on this computer)")
    parser.add_argument("--token", help="the token made for this device under Remote workers (or LABORCHESTRA_TOKEN)")
    parser.add_argument("--config", help="options as JSON (or LABORCHESTRA_CONFIG; default: {})")
    # what only the server asks (it reads the answers): not in the help
    parser.add_argument("--describe", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--list-choices", metavar="OPTION", help=argparse.SUPPRESS)
    parser.add_argument("--list-entry-points", action="store_true", help=argparse.SUPPRESS)
    return parser


def main(argv: list[str] | None = None) -> NoReturn:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        stream=sys.stderr,
        level=os.environ.get("LABORCHESTRA_LOG_LEVEL", "INFO"),
        format="%(levelname)s %(name)s: %(message)s",
    )
    if args.list_entry_points:
        print("LABORCHESTRA-ENTRY-POINTS " + json.dumps(entry_point_info()))
        sys.exit(EXIT_OK)
    if not args.target:
        parser.error("a target is required (path/to/device.py, a module or entry:<name>)")
    if args.describe:
        try:
            cls = load_class(args.target)
            schema = build_schema("describe", cls, action_methods(cls))
        except Exception as e:
            print(f"{type(e).__name__}: {e}", file=sys.stderr)
            sys.exit(EXIT_CONFIG)
        print("LABORCHESTRA-SCHEMA " + json.dumps(schema))  # a marker: the device may print on its own while it loads
        sys.exit(EXIT_OK)
    if args.list_choices:
        try:
            result = {"choices": list_choices(load_class(args.target), args.list_choices)}
        except Exception as e:  # the lookup is the driver's: whatever it says goes to the person who is adding the device
            result = {"error": f"{type(e).__name__}: {e}"}
        print("LABORCHESTRA-CHOICES " + json.dumps(result))
        sys.exit(EXIT_OK)
    # an option, else its environment variable (the server starts its workers with these), else the server on this computer
    args.id = args.id or os.environ.get("LABORCHESTRA_DEVICE_ID")
    args.config = args.config or os.environ.get("LABORCHESTRA_CONFIG") or "{}"
    args.url, args.token = resolve(args.url, args.token)
    if os.environ.get("LABORCHESTRA_DIE_WITH_PARENT") and sys.platform == "linux":
        _die_with_parent()
    forwarder = _LogForwarder()  # collects from the start; sent once the worker is registered
    logging.getLogger().addHandler(forwarder)
    if not args.id:
        parser.error("--id (or LABORCHESTRA_DEVICE_ID) is required")
    try:
        check_name(args.id, "Device id")
        config = json.loads(args.config)
        settings = json.loads(os.environ.get("LABORCHESTRA_SETTINGS", "{}"))
        if not isinstance(config, dict) or not isinstance(settings, dict):
            raise ValueError("must be an object")
    except (SchemaError, ValueError) as e:
        log.error("Invalid argument: %s", e)
        sys.exit(EXIT_CONFIG)
    code = Worker(
        args.target, args.id, args.url, args.token, config, bool(os.environ.get("LABORCHESTRA_WATCH_STDIN")), forwarder, settings
    ).run()
    sys.exit(code)


def _is_refusal(error: BaseException, fn) -> bool:
    """A ``ValueError`` raised in the action's own code (``raise ValueError("0 to 400 K")``), not one from deeper down, which may be a bug."""
    if not isinstance(error, ValueError):
        return False
    tb = error.__traceback__
    while tb is not None and tb.tb_next is not None:
        tb = tb.tb_next
    code = getattr(inspect.unwrap(fn), "__code__", None)
    return tb is not None and code is not None and tb.tb_frame.f_code is code


if __name__ == "__main__":
    main()

