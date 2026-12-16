---
description: Write a device (driver) in Python: options, state, connect/run/close, actions, profiles.
---
# Write a device

A device is one Python class in `devices/<id>.py`. It runs in its own process. One instrument, one file.

```python
from laborchestra import Device, SerialPort, action


class PowerMeter(Device):
    """A laser power meter on a serial port."""

    port: SerialPort = ""     # option (a str): the dialog offers the computer's serial ports; a type and no default would make it required
    baudrate: int = 9600      # option with a default
    simulate = True           # every driver has it, and a new one starts simulated; see below

    state = {"simulated": False, "power": None, "wavelength": None, "status": "starting"}   # shown live, recorded on change

    def connect(self):                      # open the instrument; raise to say why it cannot start
        self.state["simulated"] = self.simulate
        if not self.simulate:
            if not self.port:
                raise ValueError("Set port, or simulate = true")
            import serial
            self.meter = serial.Serial(self.port, self.baudrate, timeout=1)

    def run(self):                          # the loop (plain def, in its own thread; async def is not supported)
        while self.running:
            self.state["power"] = self._read()
            self.state["status"] = "ok"
            self.sleep(1.0)                 # not time.sleep: stopping must be quick

    def close(self):                        # release the instrument
        if not self.simulate:
            self.meter.close()

    def _read(self):
        if self.simulate:
            return 0.012                    # a made-up reading
        with self.lock:                     # an RLock every device has
            self.meter.write(b"POW?\n")
            return float(self.meter.readline())

    @action
    def set_wavelength(self, nanometers: float):
        """Tells the meter which wavelength to correct for (nm)."""
        if not self.simulate:
            with self.lock:
                self.meter.write(f"WAV {nanometers}\n".encode())
        self.state["wavelength"] = nanometers
```

## Rules

- **Options** are class attributes. Type without default: required. With default: optional. Types are checked and make the form. A list option is JSON. **The comment behind an option is its help text** in the device dialog (`poll_s = 1.0  # how often the pressures are read`): write it for the person filling in the form, one short line, no TODOs. The dialog derives the label from the name (`poll_s` is "Poll" with `s` after the field), puts required options and pickers first and the rest under "More options", and with `simulate` on shows the options named `simulate_...` (name them so) and folds the connection away.
- **State** is a dict; changes (also nested) are published automatically. Keys in `snake_case`. Do not publish anything by hand.
- **What goes into `state`:** what a person or a script wants to see or follow: readings, setpoints, on/off, a `status`, `simulated`. **What does not:** bookkeeping of the driver (process ids, timestamps of the last poll, counters of internal loops, raw protocol bytes), secrets, and anything that changes at every poll without meaning (it is recorded, stored in the history and sent to every dashboard). Keep that in the object, or in the log. Fields with a unit (the profiles' fields) are offered first when someone adds a value, number or trace widget.
- **State is for current values, not for series.** Every change goes to every open dashboard, into recordings and the event log. Keep a few dozen numbers at most; a history, a spectrum or a list of points (more than about 16 elements) does not belong in `state`. Keep it in the object and give it out through an `@action` (`get_history(sensor_id)`; an action may return a numpy array, which a script receives as a numpy array, compact on the wire; at most 16 MB of data, a larger one fails with a `ValueError`: return a part), or make the current value a numeric state field: the server keeps a history of those (`get_history`, the trace widget). **Data that comes fast or in bulk** (a waveform, a spectrum or an image many times a second) is never state either: LabOrchestra carries it in **streams** (a frame per client when that client can take one, never queued), and only a C# device can offer one today (skill `laborchestra-plugin`, section Streams). A Python device gives such data on request through an action that returns the newest array (`get_spectrum()`); if the person needs it live in a widget or recorded at its full rate, say that this needs a C# plugin instead of putting it into the state. A list of more than 500 elements, or more than 20,000 values in all, is logged as an error (`The state is too large (...)`, it shows in `get_problems`; the update is still sent, the device keeps running). The history store skips list elements from index 16 on and records at most 500 numeric fields per device, with a warning.
- **Actions** are methods with `@action` and type hints; the docstring is their documentation. When an action returns, its effect is already in `state`. Actions run in parallel threads: protect instrument access with `with self.lock:`.
- **`simulate` is an option, not a fallback.** With `simulate = True` the driver makes up values and says `simulated: True` in the state. A missing port without `simulate` raises an error that says what to set. New devices start with `simulate = True`.
- **Errors:** an exception in `run` is logged, shown, and the device restarts with growing pauses; no `try/except` for survival. Catch only what you can handle. Put the reason into `status` and `None` into the value.
- **Stopping:** use short timeouts on reads; check `self.running` often. A blocking driver is killed after a grace period.
- **Limits of the instrument** (poll rates, timeouts, retries) belong in the driver, written in the docstring.
- **Other devices:** `self.lab["pressure"].state[...]` (pushed, no round trip); `self.lab["stage"].qwp.set_position(10)` (an action of the channel named qwp) blocks until done; `.wait_ready()`, `.wait_for(lambda s: ...)`.
- **Remember values over a restart:** `persist = ["wavelength"]`: the key must already be in the initial `state` (as `None` if need be), or the device does not start. A field of every channel: `persist = ["channels.*.target_position"]` (`<list>.*.<field>`, the list must be in the initial `state`; saved by position in the list). Saved values are put into `state` **before `connect()`**, so `connect()` can send them to the instrument; a list that is still empty then (channels made in `connect()`) gets one dict per saved channel holding only the saved fields: read them before building the list. Never keep a `saved_*` key of your own for this: every dashboard and recording would show it. Never persist anything that switches an output on.
- **One `Device` class per file** (a second one is refused: the file is what the "Add device" list, the environment and `# title:` go by). Code two drivers share goes into a module whose name starts with `_` (`devices/_common.py`, imported as `from _common import ...`; not listed as a driver); a base class there is fine.
- **Logging:** `self.log.info(...)`, not `print`.
- **Dependencies** go into a PEP 723 header at the top of the file (`# /// script` ... `dependencies = ["pyserial"]` ... `# ///`). **A vendor library that is not on PyPI** (it comes with the vendor's installer): put its wheel or source archive into the workspace's `vendor/` folder and name it in the header as usual (`dependencies = ["thorlabs_tsi_sdk"]`); every environment and `laborchestra check` look there first. A vendor package that only wraps a C library (SmarAct's `smaract.ctl` around `SmarActCTL`) is better replaced by calling the library with `ctypes` (standard library) for the few functions the driver needs, with `argtypes` from the vendor's C header: then nothing has to go into `vendor/` and simulation works without it (the shipped SmarAct driver does this). A source folder becomes a wheel with `uv build --wheel --out-dir <workspace>/vendor <folder>`. Never write an absolute `file:///` path into the header. A device file may have the name of the library it imports (`elliptec.py` with `import elliptec`): the library wins, not the file.
- **Profiles** (skill `laborchestra-profiles` has the state and actions of each): if the instrument is a pressure gauge, stage, generator, pump or polarimeter, set `profiles = [PressureSensor]` (from `laborchestra.profiles`). The state then has the profile's shape and the dashboard offers the matching widgets. The shape is a typed dict in the installed package: `python -c "import laborchestra.profiles.standard as s; print(s.__file__)"`, or the profiles reference of the documentation. For a pressure gauge: `state = {"channels": [{"pressure": 1e-7, "status": "ok"}]}` (mbar; `None` plus a `status` such as `"error"` when there is no reading). A state that does not fit is logged as an error (it shows in `get_problems`), the device keeps running. Extra fields and actions are fine. A multi-channel device has a `channels` list of dicts; each channel's `label` and `name` are added by the server, never by the driver: the person labels the channels (`"channel_names": ["Chamber", "Fore vacuum"]` under `config` in `devices.json`, or the device dialog), the name scripts use is made from the label every time (`chamber`, `fore_vacuum`; without labels `channel_0`, `channel_1`); suggest labels, do not put them into the driver. An action of one channel has `channel` as its first parameter (only there: `channel` anywhere else is an error; an action may not be called like what a script already has on its owner: `restart`, `status`, `logs`, `state`, `call`, ... on a device, `state`, `channels`, `call`, `wait_for` on a part, and for a channel's action also `name`, `label`, `index`: the schema refuses it with the list; the schema's `of_channel` says which actions the framework understood as channel actions, and `laborchestra check` lists them); callers name the channel apart (`lab.gauge.chamber.zero()`, `lab.gauge[1].zero()`), the server puts its index in front. Where there is one channel a caller may leave it out, with exactly the required arguments (`lab.rf.set_frequency(1e6)`), so put what most calls need into required parameters. **Several profiles:** `profiles = [A, B]` is fine when their channels, if they have any, are the same channels (each channel fits both). A profile of other channels (a laser's AOM driver, a DAQ device's outputs next to its inputs) goes into a part, and the device keeps its main profile: `class Aom(Part)` with its own `profiles`, `state` and `@action`s, assigned as a class attribute of the device (`aom = Aom()`); the attribute's name is the part's name. The part's state is `state["aom"]` (`self.state` inside the part), its actions are `aom.set_on` on the wire and `lab.laser.aom.set_on(True)` in scripts, and `channel` in its actions counts in its own `channels`. A part may have its own `persist` list (keys of its state). A part has no `connect`/`run`/`close`: the device does those and reaches the part's state as `self.aom.state`; the part reaches the device as `self.device` (its connection), `self.lock` is the device's. Never give an option the name of a part, and declare options on the device, never on a part (an annotated attribute of a part is an error; read the device's as `self.device.<option>`). Two outputs of the same kind are one part with two channels, not two parts with the same profile (the dashboard shows a profile once per device). `laborchestra check` warns about an action with `channel` whose class has no `channels` and about a profile declared twice, and notes a first parameter called `ch` or `chan` (only `channel` makes an action a channel's).

## Options picked from a list

The list is part of the option's type (all from `laborchestra`; the driver gets a plain `str`):

- `port: SerialPort = ""`: the dialog for adding the device offers the serial ports of the server's computer in a drop-down with a Refresh button, and a text field when there are none (a simulated device needs no port).
- `host: IpAddress = ""` (from `laborchestra`): an instrument on the network; the dialog offers the instruments that LabOrchestra's DHCP server gives an address to, by name, and "Other (type it)…" for any address. The driver gets the text.
- `camera: DeviceRef[Camera] = ""` (a profile class from `laborchestra.profiles`; `DeviceRef` alone: any device): the ids of the lab's devices with that profile.
- A fixed list: `connection: Literal["usb", "rs232", "tcp"] = "usb"` (or an `Enum`). Offered as a list, any other value is refused before the driver sees it. The values are shown as they are.
- A list only code can find (a vendor library's units, Thorlabs serial numbers, VISA resources): `serial: Annotated[str, Choices("find_units")] = ""` with `@staticmethod` above `def find_units(): return [("83812345", "KDC101 · 83812345")]` (strings, `(value, label)` pairs, or dicts with `value` and `label`). It runs in the device's own environment before the device exists, so it can import the vendor's library and must not need an instance; an error in it is shown to the person adding the device, and the option stays a text field.

The older table `option_choices = {"port": "serial_ports"}` on the class is still read; do not write it in new files. A file that says neither is not changed: the dialog offers "pick a serial port" beside a text option called `port`, `serial_port` or `com_port`.

## Names you must not use

`id`, `lock` and the names the framework keeps with an underscore (`_stop`, `_lab`) belong to LabOrchestra: assigning one raises an error that names it (and do not replace `self.log`). Give your own attributes a word of your driver (`_serial_port`, `_stop_flags`, `_move_done`).

## Patterns

- **Stop a move:** actions run in parallel threads, so `stop` can run while `set_position` moves. Keep a `threading.Event` per channel, move in small steps, check the event between them and raise `InterruptedError("move stopped")` in the move that was stopped (the caller sees it; the log needs no traceback). Set the channel's target to where it stopped.
- **Jog (Positioner, optional):** `jog(channel, speed)` moves while a button is held (speed -1 to 1 of the velocity, 0 stops) and must stop by itself 0.25 s after the last call. Use `laborchestra.jog.Jogs` for that: `self._jogs = Jogs(self, start=..., halt=...)` in `connect`, `self._jogs.jog(channel, speed)` in the action, `self._jogs.forget(channel)` in `stop`. `start` begins a continuous move (or a move to the far end at that speed), `halt` stops it and sets the target to where the stage is. The positioner widget uses it when the driver has it, else it repeats `move_by`.
- **Remember the wanted position, do not move at restart:** `persist = ["channels.*.target_position"]`; in `connect()` keep the restored `target_position` of each channel, and do not send any move. `actual_position` stays `None` until the instrument has been read.
- **A lost connection makes the device offline, not each value invalid.** Raise `ConnectionError`, `TimeoutError` or `OSError` in `run`, in an action **or in `connect`** (an instrument that is off when the device starts is offline, not an error; any other exception in `connect` is a startup error) (`laborchestra.transport` raises `ConnectionLost` / `TransportTimeout`, which are those; pyserial's errors are `OSError`s): the framework shows the status `offline` with the reason, keeps the last values, refuses actions with it, and calls `close()`, `connect()` and `run()` again with backoff (1 s up to 30 s). `self.offline(reason)` / `self.online()` do it by hand. Profile values stay non-null (a generator has no `None` frequency); a per-channel `status` is only for one channel that fails while the instrument answers.
- **Sockets, serial, VISA:** `from laborchestra.transport import Tcp, Serial, Visa, Scpi`. `Scpi(Tcp(host, 5025)).open()`, then `idn()`, `query_float("FREQ?")`, `write("FREQ 1e9")`, `check_errors()` (raises `ValueError` with the instrument's error queue). One message is in flight at a time; use `with self.lock:` around a write plus `check_errors`. Also `query_int`, `query_bool` (`1`/`ON`, `0`/`OFF`), `query_list(cmd, convert=float)`, `query_block(cmd, dtype="<f4")` (a trace in the IEEE 488.2 binary block format `#...`: bytes, or a numpy array with `dtype`), `read_bytes(n)`, `flush_input()`, and `scpi.write(cmd, wait=True)` (sends `cmd;*OPC?`, returns when done). A reply that arrives after its query timed out is discarded before the next command (never taken for the next answer). Keyword arguments of every transport: `timeout` (s, default 2), `termination` (default `"\n"`; many instruments want `"\r\n"`), `read_termination` (defaults to `termination`; a tuple of several, `("\r\n", "\r", "\n")`, for an inconsistent instrument), `skip_empty`, `echo` (the instrument sends each command back first), `min_interval` (s, the shortest pause between accesses: use it instead of `sleep` calls for an instrument that stops answering when asked too fast), `encoding`. `Serial` also takes `bytesize`, `parity` (`"N"`, `"E"`, `"O"`), `stopbits`, `xonxoff`, `rtscts`, `dsrdtr`, `dtr_rts=False` (an Arduino does not reset on open); `open_transport(...)` passes them to a serial port only. `t.read()` takes the next line of an instrument that sends by itself (a partial line is kept), `t.write_raw(b"\x05")` sends bytes with no ending. A link that is none of the three (raw USB, a vendor DLL): subclass `Transport` and implement `_open`, `_close`, `_send(data)`, `_recv_some(timeout)` (bytes that arrived, `b""` if none); the rest comes from the base class. A protocol that is not SCPI (ACK/ENQ, checksummed telegrams) is built on the same calls: see the shipped `pfeiffer_tpg` and `pfeiffer_turbo_pump`.
- **Simulate over a real socket:** `laborchestra.testing.FakeScpiServer(handler, idn=..., termination=...)` is a fake instrument on a free loopback port (`.host`, `.port`). It answers `*IDN?`, `*OPC?`, `*CLS`, `SYST:ERR?` itself and passes every other command (without its termination) to `handler`, which returns the reply or `None` for a command without one. Give it the instrument's termination, so the driver uses one setting for both. `drop()` (lost link), `refuse_for(s)`, `silent_for(s)`, `push_error(code, text)`, `stop()`. Keep the fake on the class if its values should survive a restart of the device (a fresh one starts from its defaults):

  ```python
  from laborchestra import Device
  from laborchestra.testing import FakeScpiServer
  from laborchestra.transport import Scpi, Tcp

  class Heater(Device):
      host: str = ""
      port: int = 7777
      simulate: bool = True
      _fake = None  # shared by restarts of the device in the same worker

      def _sim(self, command: str):
          if command == "SETP? 1":
              return "+20.000"
          return None  # set commands have no reply

      def connect(self):
          host, port = self.host, self.port
          if self.simulate:
              if Heater._fake is None:
                  Heater._fake = FakeScpiServer(self._sim, idn="LSCI,MODEL336,0,1.0", termination="\r\n")
              host, port = Heater._fake.host, Heater._fake.port
          elif not host:
              raise ValueError("Set host (or simulate) in devices.json")
          self._scpi = Scpi(Tcp(host, port, termination="\r\n")).open()
          self.log.info("Connected to %s", self._scpi.idn())

      def close(self):
          self._scpi.close()
  ```
- **A timeout right after you changed the file is usually a wrong command, not a lost instrument:** many instruments (and the fake) ignore a query they do not know, so a typo like `HTRR?` times out and the device goes `offline` naming the command. Check the command against the manual before the cable.
- **Numbering:** channels (the `channels` list) are zero-based, like the state. For other numbered things of an instrument (outputs, loops), take the number on the instrument's front panel and say so in the action's docstring (`output: 1 or 2, as on the front panel`).
- **More than the profile has:** add your own state fields and actions next to the profile's (a camera driver's `gain` and `set_gain`, a stage's `closed_loop`); the profile's widgets ignore them, and a widget of the workspace (skill `laborchestra-widget`) can show them beside the profile's. Do not change the profile's fields for it.
- **Units of fields that no profile names:** `units = {"channels.*.temperature": "K", "heater_power": "W"}` on the class (paths of the state, `*` for every list element). The dashboard and `describe_device` show them. Names carry no unit (`temperature`, not `temperature_k`); the unit of an action's argument goes into its docstring.
- **Your own `status` field and `offline`:** the framework shows `offline` with the reason; a driver need not set its own fields for it (they keep their last values). A per-channel `status` is for a channel that fails while the instrument answers.
- **A channel that cannot be read:** `actual_position = None` and `status = "error: <why>"`, once per change in the log; the device itself keeps running (`get_problems` lists the channel).
- **Restart after editing the file:** call `restart_device` (MCP; it returns when the device is ready, offline or failed, with its status) or press Restart on the Devices page; a change of an option in `devices.json` restarts it by itself. Check values after that, not before: until then `get_state` shows the old worker's values.

## Register and try

Add to `devices.json` under `devices` (create the file `{"devices": {}}` first if the workspace has none): `"power_meter": {"file": "devices/power_meter.py", "config": {"simulate": true}}` (the server notices the change). Then `get_problems`, `get_logs`, `describe_device power_meter`.

Very high data rates (oscilloscopes) are written as C# plugins instead; ask the person.
