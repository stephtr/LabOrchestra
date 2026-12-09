---
description: Write a device (driver) in Python: options, state, connect/run/close, actions, profiles.
---
# Write a device

A device is one Python class in `devices/<id>.py`. It runs in its own process. One instrument, one file.

```python
from laborchestra import Device, action


class PowerMeter(Device):
    """A laser power meter on a serial port."""

    port: str = ""            # option: a type and no default would make it required
    baudrate: int = 9600      # option with a default
    simulate = True           # every driver has it, and a new one starts simulated; see below

    state = {"simulated": False, "power": None, "status": "starting"}   # shown live, recorded on change

    def connect(self):                      # open the instrument; raise to say why it cannot start
        self.state["simulated"] = self.simulate
        if not self.simulate:
            import serial
            self.meter = serial.Serial(self.port, self.baudrate, timeout=1)

    def run(self):                          # the loop; plain or `async def`
        while self.running:
            self.state["power"] = self._read()
            self.state["status"] = "ok"
            self.sleep(1.0)                 # not time.sleep: stopping must be quick

    def close(self):                        # release the instrument
        if not self.simulate:
            self.meter.close()

    @action
    def set_wavelength(self, nanometers: float):
        """Tells the meter which wavelength to correct for (nm)."""
        with self.lock:                     # an RLock every device has
            self.meter.write(f"WAV {nanometers}\n".encode())
```

## Rules

- **Options** are class attributes. Type without default: required. With default: optional. Types are checked and make the form. A list option is JSON.
- **State** is a dict; changes (also nested) are published automatically. Keys in `snake_case`. Do not publish anything by hand.
- **What goes into `state`:** what a person or a script wants to see or follow: readings, setpoints, on/off, a `status`, `simulated`. **What does not:** bookkeeping of the driver (process ids, timestamps of the last poll, counters of internal loops, raw protocol bytes), secrets, and anything that changes at every poll without meaning (it is recorded, stored in the history and sent to every dashboard). Keep that in the object, or in the log. Fields with a unit (the profiles' fields) are offered first when someone adds a value, number or trace widget.
- **State is for current values, not for series.** Every change goes to every open dashboard, into recordings and the event log. Keep a few dozen numbers at most; a history, a spectrum or a list of points (more than about 16 elements) does not belong in `state`. Keep it in the object and give it out through an `@action` (`get_history(sensor_id)`), or make the current value a numeric state field: the server keeps a history of those (`get_history`, the trace widget). A list of more than 500 elements, or more than 20,000 values in all, is logged as an error (`The state is too large (...)`, it shows in `get_problems`; the update is still sent, the device keeps running). The history store skips list elements from index 16 on and records at most 500 numeric fields per device, with a warning.
- **Actions** are methods with `@action` and type hints; the docstring is their documentation. When an action returns, its effect is already in `state`. Actions run in parallel threads: protect instrument access with `with self.lock:`.
- **`simulate` is an option, not a fallback.** With `simulate = True` the driver makes up values and says `simulated: True` in the state. A missing port without `simulate` raises an error that says what to set. New devices start with `simulate = True`.
- **Errors:** an exception in `run` is logged, shown, and the device restarts with growing pauses; no `try/except` for survival. Catch only what you can handle. Put the reason into `status` and `None` into the value.
- **Stopping:** use short timeouts on reads; check `self.running` often. A blocking driver is killed after a grace period.
- **Limits of the instrument** (poll rates, timeouts, retries) belong in the driver, written in the docstring.
- **Other devices:** `self.lab["pressure"].state[...]` (pushed, no round trip); `self.lab["stage"].set_position(0, 10)` blocks until done; `.wait_ready()`, `.wait_for(lambda s: ...)`.
- **Remember values over a restart:** `persist = ["wavelength"]`: the key must already be in the initial `state` (as `None` if need be), or the device does not start. Never persist anything that switches an output on.
- **Logging:** `self.log.info(...)`, not `print`.
- **Dependencies** go into a PEP 723 header at the top of the file (`# /// script` ... `dependencies = ["pyserial"]` ... `# ///`).
- **Profiles** (skill `laborchestra-profiles` has the state and actions of each): if the instrument is a pressure gauge, stage, generator, pump or polarimeter, set `profiles = [PressureSensor]` (from `laborchestra.profiles`). The state then has the profile's shape and the dashboard offers the matching widgets. The shape is a typed dict in the installed package: `python -c "import laborchestra.profiles.standard as s; print(s.__file__)"`, or the profiles reference of the documentation. For a pressure gauge: `state = {"channels": [{"pressure": 1e-7, "status": "ok"}]}` (mbar; `None` plus a `status` such as `"error"` when there is no reading). A state that does not fit is logged as an error (it shows in `get_problems`), the device keeps running. Extra fields and actions are fine. A multi-channel device has a `channels` list of dicts; channel names are added by the server, never by the driver (they show as `Channel 0`, `Channel 1` until the person names them with `"channel_names": ["Chamber", "Fore vacuum"]` under `config` in `devices.json`; suggest it, do not put names into the driver).

## Serial port option

For an option that names a serial port, add `option_choices = {"port": "serial_ports"}` to the class (a name of `RESERVED`, not an option). The dialog for adding the device then offers the serial ports of the server's computer in a drop-down with a Refresh button, and a text field when there are none (a simulated device needs no port). Keep `port: str = ""` as the option itself. Besides `serial_ports`, a value can be the name of a `@staticmethod` or `@classmethod` of the class that returns the choices, for instruments that a vendor's library finds (Thorlabs serial numbers, VISA resources): `option_choices = {"serial": "find_units"}` with `def find_units(): return [("83812345", "KDC101 · 83812345")]` (strings, `(value, label)` pairs, or dicts with `value` and `label`). It runs in the device's own environment before the device exists, so it can import the vendor's library and must not need an instance; an error in it is shown to the person adding the device, and the option stays a text field. An older file without `option_choices` is not changed: the dialog offers "pick a serial port" beside a text option called `port`, `serial_port` or `com_port`.

## Names you must not use

`id`, `lock` and the names the framework keeps with an underscore (`_stop`, `_lab`) belong to LabOrchestra: assigning one raises an error that names it (and do not replace `self.log`). Give your own attributes a word of your driver (`_serial_port`, `_stop_flags`, `_move_done`).

## Patterns

- **Stop a move:** actions run in parallel threads, so `stop` can run while `set_position` moves. Keep a `threading.Event` per channel, move in small steps, check the event between them and raise `InterruptedError("move stopped")` in the move that was stopped (the caller sees it; the log needs no traceback). Set the channel's target to where it stopped.
- **Remember the wanted position, do not move at restart:** `persist = ["saved_targets"]` keeps a key of your own; in `connect()` copy it into the channels' `target_position`, and do not send any move. `actual_position` stays `None` until the instrument has been read.
- **A lost connection makes the device offline, not each value invalid.** Raise `ConnectionError` or `TimeoutError` in `run` **or in `connect`** (an instrument that is off when the device starts is offline, not an error; any other exception in `connect` is a startup error) (`laborchestra.transport` raises `ConnectionLost` / `TransportTimeout`, which are those): the framework shows the status `offline` with the reason, keeps the last values, refuses actions with it, and calls `close()`, `connect()` and `run()` again with backoff (1 s up to 30 s). `self.offline(reason)` / `self.online()` do it by hand. Profile values stay non-null (a generator has no `None` frequency); a per-channel `status` is only for one channel that fails while the instrument answers.
- **Sockets, serial, VISA:** `from laborchestra.transport import Tcp, Serial, Visa, Scpi`. `Scpi(Tcp(host, 5025)).open()`, then `idn()`, `query_float("FREQ?")`, `write("FREQ 1e9")`, `check_errors()` (raises `ValueError` with the instrument's error queue). One message is in flight at a time; use `with self.lock:` around a write plus `check_errors`. For `simulate`, `laborchestra.testing.FakeScpiServer(handler)` is a fake instrument on a real socket (see `drivers/scpi_frequency_generator.py`). Channel numbers are zero-based.
- **A channel that cannot be read:** `actual_position = None` and `status = "error: <why>"`, once per change in the log; the device itself keeps running (`get_problems` lists the channel).
- **Restart after editing the file:** call `restart_device` (MCP) or press Restart on the Devices page; a change of an option in `devices.json` restarts it by itself.

## Register and try

Add to `devices.json` under `devices` (create the file `{"devices": {}}` first if the workspace has none): `"power_meter": {"file": "devices/power_meter.py", "config": {"simulate": true}}` (the server notices the change). Then `get_problems`, `get_logs`, `describe_device power_meter`.

Very high data rates (oscilloscopes) are written as C# plugins instead; ask the person.
