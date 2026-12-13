# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
# title: Light Conversion PHAROS femtosecond laser
# maker: Light Conversion
# category: optics
"""PHAROS femtosecond lasers over the network, through the PHAROS Supervisor REST API (HTTP, port 20022); no vendor library needed.

One channel (the laser's output). The driver talks to the REST server of Light Conversion's PHAROS software (the "PHAROS Supervisor",
on the laser's control computer or controller), so it runs on any operating system and needs nothing installed. The server "only
accepts commands that correspond to the PHAROS User App logic": what the app would refuse (the laser not operational, an interlock),
it refuses too (HTTP 403), and the driver passes that on as a ValueError with the laser's state as the reason.

**State.** `is_on` is "output enabled" (control passed to the user, `/Basic/IsOutputEnabled`), `is_shutter_open` whether the output
is actually open (`IsOutputOpen`: the shutter key, the trigger and the interlocks decide), `target_power` the attenuator in percent
(`power_unit` "%", 0 to 100; Light Conversion: values of about 15 % and below are accepted but not necessarily applied), `actual_power`
the output power in W that the laser *computes* from its amplifier power, divider and attenuator (not a measurement), `pulses`: the
repetition rate after the pulse picker (Hz), the pulse picker divider, the pulse energy the laser computes (J), the mode and the burst
size. Besides the channel: `laser_state` (the state machine: `operational`, `standing_by`, `failure`, ...), `general_status` (the
app's text; Light Conversion says it may change or be localised, so nothing depends on it), `errors` and `warnings` (codes and texts,
`E0601 RA humidity is too high.`), `amplifier_rate` (the regenerative amplifier's rate before the divider, Hz), `actual_attenuator`
(%), `preset` (the selected preset's index) and `harmonic`. The channel's `status` is "ok", or the first active error, or why the
laser does not emit (not operational, remote interlock, output enabled but closed).

**Pulse modes.** `continuous`: the pulse picker passes every `divider`-th pulse. `burst`: a counted number of pulses on command, the
same as in the author's earlier driver (not Light Conversion's "BiBurst", packets of closely spaced pulses, which this driver leaves
alone): the laser's target pulse count (`/Advanced/TargetPulseCount`, "0 means that the pulse picker lets through all pulses after
opened") is the burst size, the pulse picker is disabled, and `fire_burst` enables it, waits for the burst (size x divider / amplifier
rate, at least 10 ms) and disables it again. `external`: the pulse picker is triggered by its trigger input (`PpTriggerSource`,
`ExternalActiveHigh` or `ExternalActiveLow` from the option `external_trigger`); Light Conversion allows changing the trigger source
only while the laser is standing by, so leaving or entering `external` is refused otherwise. A mode the laser's server does not offer
(no `/Advanced/TargetPulseCount`, no `/ExternalControl`) is left out of `modes`. `set_on(True)` in continuous mode also enables
the pulse picker if it is disabled (so that pulses leave); switching to burst disables it.

**Nothing changes at a (re)start:** connecting only reads (GET requests); the output, divider, attenuator and pulse settings stay as
the laser has them. Extras: `start_laser` (`TurnOn`, with the selected preset; takes a minute or two from standby), `go_to_standby`,
`reset_interlock` (the remote interlock).

**Connection:** `host` is the address of the computer running the PHAROS software (or the controller), `port` the REST server's port
(20022, as Light Conversion's documentation and `lightcon` package give; newer systems show theirs on the app's "REST API" page; the
Windows firewall may need it opened). The API version (`v1`, older software `v0`) is found by itself unless `api_version` is set. Every
`poll_seconds` the laser is read (`/Basic` in one request, errors, warnings, pulse count, pulse picker, interlock, trigger source).
Reads are tried 3 times; commands once. No answer (or a refused connection) makes the device offline, and it connects again by itself.
Proxies of the environment are not used.

`simulate = True` runs a fake PHAROS Supervisor on a loopback HTTP port (the same requests and answers, its state machine, the 403
refusals), so the driver's own HTTP code runs; `simulate_connection_loss` makes it drop every request for a while.

Sources: Light Conversion's "PHAROS Supervisor REST API documentation" (version v0: endpoints, units kHz / W / uJ / %, the states, the
403 refusals, the burst and external-control endpoints) and Light Conversion's `lightcon` package (MIT; read again in version 1.7.0,
class `Pharos` of `laser_clients`: port 20022, `/v1/`, `/Basic`, `/Basic/ActualOutputFrequency` in kHz, `/Basic/ActualPpDivider`,
`/Basic/TargetPpDivider` (PUT, the number as JSON text), `/Basic/EnableOutput`, `/Basic/CloseOutput` (POST)). Burst size and
`fire_burst` follow the author's earlier C# driver (low-level `PHAROS_API.dll`: sync register 55 = burst size, 0 = continuous, register
54 its divider, `Sync_Set_PP_Enable` on, off again after 10 ms).

Checked against the vendor SDK the author has (`PHAROS_APID.dll` + `LC_ifD.dll`, x64 debug builds, with `PHAROS_API_test.exe`; read
statically, never loaded): it is **not** a client of the REST server but the low-level USB API of the laser's controllers (WinUSB, CAN
messages to the boards: Sync, Sync2, Synchronizer, RA, Osc, HV, HG, Motor, Shutter, Supervisor, Chiller, Mains; no HTTP, no sockets, no
JSON, no REST paths in it). So it confirms none of the REST names above. It does confirm the calls the old driver used and their types:
`PHAROS_API_Sync_Set_Internal_Register(idx, unsigned char address, unsigned long value, unsigned char persist)`,
`PHAROS_API_Sync_Get_Internal_Register(idx, unsigned char address, unsigned long *value)`, `PHAROS_API_Sync_Set_PP_Enable(idx,
unsigned char)`, `PHAROS_API_Sync_Set_PP_Mode`, `PHAROS_API_Sync_Set_Internal_Frequency(idx, unsigned char low_freq_mode, double Hz)`,
`PHAROS_API_HG_Set_OutputHarmonic(idx, unsigned char)`, `PHAROS_API_Shutter_Set_Register(idx, unsigned short, unsigned int)`; register
numbers (55, 54, the shutter's 4096) are not named anywhere in it.

Guesses (neither the SDK nor `lightcon` says): that `/Advanced/TargetPulseCount` is what register 55 was, so that a positive count makes
one opening of the pulse picker release that many pulses and it must be disabled again before the next burst; the `/Advanced` and
`/ExternalControl` paths, `IsPpEnabled`, `EnablePp`/`DisablePp`, `IsRemoteInterlockActive` (true = the interlock keeps the laser off),
`ResetRemoteInterlock`, `/Basic/Errors`, `/Basic/Warnings`, `TurnOn`, `GoToStandby` and the fields of `/Basic` other than those above
are from the REST documentation only; the JSON form of a string PUT (`"Internal"`); that the GET of `PpTriggerSource` may say
`ExternalLow`/`ExternalHigh` (the documentation names both spellings); that `TargetAttenuatorPercentage` takes the plain number
(`lightcon`'s client of another product, CRONUS-3P, sends `{"AttenuatorPercentage": x}` to its endpoint of that name: if a PHAROS
answers HTTP 400 there, that is why). Older PHAROS units without the REST server (only the USB `PHAROS_API.dll`, the SDK above) are not
supported. **Untested on hardware.**"""

import http.client
import json
import re
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from laborchestra import Device, action
from laborchestra.profiles import Laser
from laborchestra.transport import ConnectionLost

PORT = 20022
TRIGGERS = {"active_high": "ExternalActiveHigh", "active_low": "ExternalActiveLow"}
_INF = re.compile(r"(?<![\w.])[-+]?INF\b")  # the server may send INF, which is not JSON


class Refused(ValueError):
    """The laser's server answered 403: its state forbids the command, or the value is out of bounds."""


class NotSupported(ValueError):
    """The laser's server does not know the endpoint (404): this laser or software version does not have it."""


def snake(name: str) -> str:
    """`StateStandingBy` -> `standing_by`."""
    name = name[5:] if name.startswith("State") else name
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def flag(value) -> bool | None:
    """The server's booleans: true, "true", "Open"; false, "false", "Closed"."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        word = value.strip().strip('"').lower()
        if word in ("true", "open", "opened", "1", "yes"):
            return True
        if word in ("false", "closed", "0", "no"):
            return False
    return None


def num(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def decode(body: bytes):
    """A response: JSON (a number, true, "text", an object, a list), or the plain text where it is not JSON; None when empty."""
    text = body.decode("utf-8", "replace").strip()
    if not text:
        return None
    try:
        return json.loads(_INF.sub("null", text))
    except ValueError:
        return text


class _Rest:
    """HTTP to the PHAROS Supervisor. GET and PUT are tried `attempts` times when the connection fails (both are safe to repeat), POST
    once. 403 is `Refused`, 404 `NotSupported`, no answer `ConnectionLost`."""

    def __init__(self, host: str, port: int, timeout: float, attempts: int = 3):
        self.root, self.timeout, self.attempts = f"http://{host}:{port}", timeout, attempts
        self.version = "v1"
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # a lab address never goes through a proxy

    def request(self, method: str, path: str, value=None):
        url = f"{self.root}/{self.version}/{path.lstrip('/')}"
        data = None if method == "GET" else (b"" if value is None else json.dumps(value).encode())
        tries = 1 if method == "POST" else self.attempts
        for attempt in range(tries):
            request = urllib.request.Request(url, data=data, method=method)
            if data is not None:
                request.add_header("Content-Type", "application/json")
            try:
                with self._opener.open(request, timeout=self.timeout) as response:
                    return decode(response.read())
            except urllib.error.HTTPError as e:
                body = decode(e.read() or b"")
                detail = body if isinstance(body, str) else ""
                if e.code == 403:
                    raise Refused(detail) from None
                if e.code == 404:
                    raise NotSupported(f"{method} /{path} is not offered by this PHAROS software ({self.version})") from None
                raise RuntimeError(f"PHAROS answered {method} /{path} with HTTP {e.code} {e.reason}{': ' + detail if detail else ''}") from None
            except (urllib.error.URLError, OSError, http.client.HTTPException) as e:  # refused, timed out, closed without an answer
                reason = getattr(e, "reason", None) or e
                if attempt + 1 < tries:
                    time.sleep(0.1)
                    continue
                raise ConnectionLost(f"No answer from the PHAROS software at {self.root} ({reason}): is the computer on, the PHAROS app "
                                     "running with its REST server, and the port open in its firewall?") from e

    def get(self, path):
        return self.request("GET", path)

    def put(self, path, value):
        return self.request("PUT", path, value)

    def post(self, path):
        return self.request("POST", path)


class LightConversionPharos(Device):
    """A Light Conversion PHAROS through its REST API: output, attenuator, pulse picker divider and counted bursts."""

    profiles = [Laser]
    units = {"amplifier_rate": "Hz", "actual_attenuator": "%"}

    host: str = ""  # address of the computer running the PHAROS software (or of the controller)
    port: int = PORT  # the REST server's port (shown on the PHAROS app's "REST API" page)
    api_version: str = ""  # "v1" or "v0"; empty: found by itself
    timeout_s: float = 3.0  # how long to wait for an answer
    poll_seconds: float = 1.0  # how often the laser is read
    external_trigger: str = "active_high"  # the trigger edge of the external mode: "active_high" or "active_low"
    simulate = False  # no laser: a fake PHAROS Supervisor on a loopback port

    state = {"simulated": False, "laser_state": None, "general_status": None, "errors": [], "warnings": [], "amplifier_rate": None,
             "actual_attenuator": None, "preset": None, "harmonic": None, "channels": []}

    _fake = None  # kept by restarts of the device in the same worker

    def connect(self):
        if self.external_trigger not in TRIGGERS:
            raise ValueError(f"'external_trigger' is 'active_high' or 'active_low', not {self.external_trigger!r}")
        if self.api_version not in ("", "v0", "v1"):
            raise ValueError(f"'api_version' is 'v1', 'v0' or empty (found by itself), not {self.api_version!r}")
        host, port = self.host, self.port
        if self.simulate:
            if LightConversionPharos._fake is None:
                LightConversionPharos._fake = FakePharos()
            host, port = "127.0.0.1", LightConversionPharos._fake.port
        elif not host:
            raise ValueError("Set 'host' to the address of the computer running the PHAROS software (or simulate = true)")
        self._rest = rest = _Rest(host, port, self.timeout_s)
        basic = None
        for version in [self.api_version] if self.api_version else ["v1", "v0"]:
            rest.version = version
            try:
                basic = rest.get("Basic")
                break
            except NotSupported:
                continue
        if not isinstance(basic, dict):
            raise RuntimeError(f"{rest.root} does not answer like a PHAROS Supervisor (GET /{rest.version}/Basic gave {basic!r}): check host and port")
        # what this laser's server offers (reading only)
        self._has = {}
        for key, path in (("count", "Advanced/TargetPulseCount"), ("trigger", "ExternalControl/PpTriggerSource"), ("pp", "Advanced/IsPpEnabled"),
                          ("interlock", "Advanced/IsRemoteInterlockActive"), ("errors", "Basic/Errors"), ("warnings", "Basic/Warnings")):
            try:
                rest.get(path)
                self._has[key] = True
            except NotSupported:
                self._has[key] = False
            except Refused:
                self._has[key] = True  # there, but not readable in this state
        self._burst_size = 1
        self._raw = {}
        modes = ["continuous"] + (["burst"] if self._has["count"] else []) + (["external"] if self._has["trigger"] else [])
        channel = {"is_on": False, "target_power": 0.0, "power_unit": "%", "power_min": 0.0, "power_max": 100.0, "status": "starting",
                   "pulses": {"repetition_rate": None, "mode": "continuous", "modes": modes, "divider": 1, "pulse_energy": None}}
        if self._has["count"]:
            channel["pulses"]["burst"] = {"size": 1}
        self.state["simulated"] = self.simulate
        self.state["channels"] = [channel]
        self._read(basic)
        self.log.info("Connected to the PHAROS software at %s (API %s), laser %s", rest.root, rest.version, self.state["laser_state"])

    def close(self):
        self._rest = None

    # --- reading ---------------------------------------------------------------------------------------------------------------
    def _optional(self, key, path):
        if not self._has.get(key):
            return None
        try:
            return self._rest.get(path)
        except Refused:
            return None

    def _read(self, basic=None):
        """Everything the state shows, from the laser."""
        rest = self._rest
        basic = rest.get("Basic") if basic is None else basic
        if not isinstance(basic, dict):
            raise RuntimeError(f"GET /Basic gave {basic!r}, not the laser's properties")
        raw = {"basic": basic, "count": self._optional("count", "Advanced/TargetPulseCount"), "pp": flag(self._optional("pp", "Advanced/IsPpEnabled")),
               "interlock": flag(self._optional("interlock", "Advanced/IsRemoteInterlockActive")),
               "trigger": self._optional("trigger", "ExternalControl/PpTriggerSource"),
               "errors": self._optional("errors", "Basic/Errors") or [], "warnings": self._optional("warnings", "Basic/Warnings") or []}
        self._raw = raw
        s, channel = self.state, self.state["channels"][0]
        pulses = channel["pulses"]
        state_name = basic.get("ActualStateName2") or basic.get("ActualStateName")
        s["laser_state"] = snake(state_name) if isinstance(state_name, str) else None
        s["general_status"] = basic.get("GeneralStatus") if isinstance(basic.get("GeneralStatus"), str) else None
        s["errors"] = [self._entry(e) for e in raw["errors"]] if isinstance(raw["errors"], list) else []
        s["warnings"] = [self._entry(e) for e in raw["warnings"]] if isinstance(raw["warnings"], list) else []
        ra = num(basic.get("ActualRaFrequency"))
        s["amplifier_rate"] = ra * 1e3 if ra else None
        s["actual_attenuator"] = num(basic.get("ActualAttenuatorPercentage"))
        s["preset"] = basic.get("SelectedPresetIndex")
        s["harmonic"] = basic.get("ActualHarmonic")

        channel["is_on"] = bool(flag(basic.get("IsOutputEnabled")))
        target = num(basic.get("TargetAttenuatorPercentage"))
        if target is not None:
            channel["target_power"] = target
        power = num(basic.get("ActualOutputPower"))
        channel["actual_power"] = power if power is not None and power >= 0 else None
        is_open = flag(basic.get("IsOutputOpen"))
        if is_open is None:
            channel.pop("is_shutter_open", None)
        else:
            channel["is_shutter_open"] = is_open
        if raw["interlock"] is None:
            channel.pop("is_interlock_ok", None)
        else:
            channel["is_interlock_ok"] = not raw["interlock"]

        divider = basic.get("ActualPpDivider", basic.get("TargetPpDivider"))
        if isinstance(divider, (int, float)) and divider >= 1:
            pulses["divider"] = int(divider)
        rate = num(basic.get("ActualOutputFrequency"))
        pulses["repetition_rate"] = rate * 1e3 if rate and rate > 0 else (s["amplifier_rate"] / pulses["divider"] if s["amplifier_rate"] else None)
        energy = num(basic.get("ActualOutputEnergy"))
        pulses["pulse_energy"] = energy * 1e-6 if energy is not None and energy >= 0 else None  # uJ
        count = raw["count"]
        if isinstance(count, (int, float)) and count > 0:
            self._burst_size = int(count)
        if "burst" in pulses:
            pulses["burst"]["size"] = self._burst_size
        trigger = raw["trigger"]
        if isinstance(trigger, str) and trigger.strip('"').lower() != "internal":
            pulses["mode"] = "external"
        elif isinstance(count, (int, float)) and count > 0:
            pulses["mode"] = "burst"
        else:
            pulses["mode"] = "continuous"
        channel["status"] = self._status()

    @staticmethod
    def _entry(entry) -> str:
        if isinstance(entry, dict):
            return f"{entry.get('Code', '')} {entry.get('Description', '')}".strip()
        return str(entry)

    def _status(self) -> str:
        s, channel = self.state, self.state["channels"][0]
        if s["errors"]:
            more = f" (+{len(s['errors']) - 1} more)" if len(s["errors"]) > 1 else ""
            return f"error: {s['errors'][0]}{more}"
        if s["laser_state"] != "operational":
            return f"not operational: {s['general_status'] or s['laser_state'] or 'unknown state'}"
        if channel.get("is_interlock_ok") is False:
            return "remote interlock active"
        if channel["is_on"] and channel.get("is_shutter_open") is False:
            return "output enabled but closed (shutter key, trigger or interlock)"
        return "ok"

    def _why(self) -> str:
        """The laser's state as the reason for a refusal."""
        try:
            self._read()
        except (ConnectionError, RuntimeError):
            pass
        reason = self.state["channels"][0]["status"]
        return "the laser's state forbids it" if reason == "ok" else reason

    def _do(self, what: str, method: str, path: str, value=None):
        try:
            return self._rest.request(method, path, value)
        except Refused as e:
            raise ValueError(f"PHAROS refused to {what}: {str(e) or self._why()}") from None
        except NotSupported as e:
            raise ValueError(f"This PHAROS cannot {what}: {e}") from None

    # --- actions -----------------------------------------------------------------------------------------------------------------
    @staticmethod
    def _check_channel(channel):
        if channel != 0 or isinstance(channel, bool):
            raise ValueError(f"A PHAROS has one channel, 0; there is no channel {channel!r}")

    def _mode(self):
        return self.state["channels"][0]["pulses"]["mode"]

    @action
    def set_on(self, channel: int, is_on: bool):
        """Enables the output (control passed to the user; whether light leaves also depends on the shutter key, the trigger and the
        interlocks: see `is_shutter_open`) or closes it. In continuous mode the pulse picker is enabled too if it is disabled."""
        self._check_channel(channel)
        with self.lock:
            if is_on:
                self._do("enable the output", "POST", "Basic/EnableOutput")
                self._read()
                if self._mode() == "continuous" and self._raw.get("pp") is False:
                    self._do("enable the pulse picker", "POST", "Advanced/EnablePp")
            else:
                try:
                    self._rest.post("Basic/CloseOutput")
                except Refused:
                    self._read()  # refused only where the laser is not running anyway
                    if self.state["channels"][0]["is_on"]:
                        raise ValueError(f"PHAROS refused to close the output: {self._why()}") from None
            self._read()

    @action
    def set_power(self, channel: int, power: float):
        """The attenuator in percent of the full output (0 to 100). Light Conversion: about 15 % and below are accepted but not
        necessarily reached."""
        self._check_channel(channel)
        power = float(power)
        if not 0 <= power <= 100:
            raise ValueError(f"The attenuator is set in percent from 0 to 100, not {power:g}")
        with self.lock:
            self._do(f"set the attenuator to {power:g} %", "PUT", "Basic/TargetAttenuatorPercentage", power)
            self._read()

    @action
    def set_divider(self, channel: int, divider: int):
        """The pulse picker passes every n-th pulse of the amplifier (1: all). Returns once the laser reports the new divider (2 s at most)."""
        self._check_channel(channel)
        if isinstance(divider, bool) or int(divider) != divider or divider < 1:
            raise ValueError(f"The divider is a whole number of at least 1, not {divider!r}")
        divider = int(divider)
        with self.lock:
            self._do(f"set the divider to {divider}", "PUT", "Basic/TargetPpDivider", divider)
            deadline = time.monotonic() + 2.0
            while True:
                self._read()
                if self.state["channels"][0]["pulses"]["divider"] == divider or time.monotonic() > deadline:
                    break
                time.sleep(0.1)

    @action
    def set_burst_size(self, channel: int, size: int):
        """The pulses one fire_burst releases (1: a single pulse). In burst mode the laser is told at once, otherwise when burst mode is chosen."""
        self._check_channel(channel)
        if not self._has.get("count"):
            raise ValueError("This PHAROS software has no pulse count (/Advanced/TargetPulseCount), so no bursts")
        if isinstance(size, bool) or int(size) != size or size < 1:
            raise ValueError(f"The burst size is a whole number of at least 1 pulse, not {size!r}")
        with self.lock:
            if self._mode() == "burst":
                self._do(f"set the pulse count to {int(size)}", "PUT", "Advanced/TargetPulseCount", int(size))
            self._burst_size = int(size)
            self._read()

    @action
    def set_pulse_mode(self, channel: int, mode: str):
        """continuous (every divider-th pulse), burst (burst.size pulses at each fire_burst) or external (the pulse picker's trigger input;
        the laser takes a change of the trigger source only while standing by)."""
        self._check_channel(channel)
        modes = self.state["channels"][0]["pulses"]["modes"]
        if mode not in modes:
            raise ValueError(f"The pulse mode is one of {', '.join(modes)}, not {mode!r}")
        with self.lock:
            current = self._mode()
            if mode == "external":
                if current != "external":
                    self._do("switch the pulse picker to its external trigger (taken only while the laser is standing by)", "PUT", "ExternalControl/PpTriggerSource", TRIGGERS[self.external_trigger])
            else:
                if current == "external":
                    self._do("switch the pulse picker to its internal trigger (taken only while the laser is standing by)", "PUT", "ExternalControl/PpTriggerSource", "Internal")
                if mode == "burst":
                    if self._raw.get("pp") is not False:
                        self._do("disable the pulse picker", "POST", "Advanced/DisablePp")
                    self._do(f"set the pulse count to {self._burst_size}", "PUT", "Advanced/TargetPulseCount", self._burst_size)
                else:
                    if self._has.get("count"):
                        self._do("set the pulse count to 0 (continuous)", "PUT", "Advanced/TargetPulseCount", 0)
                    self._read()
                    if self.state["channels"][0]["is_on"] and self._raw.get("pp") is False:
                        self._do("enable the pulse picker", "POST", "Advanced/EnablePp")
            self._read()

    @action
    def fire_burst(self, channel: int):
        """Releases burst.size pulses (burst mode, output enabled) and returns when they have left."""
        self._check_channel(channel)
        with self.lock:
            self._read()
            channel_state = self.state["channels"][0]
            if channel_state["pulses"]["mode"] != "burst":
                raise ValueError(f"fire_burst needs the pulse mode burst, the laser is in {channel_state['pulses']['mode']} mode")
            if not channel_state["is_on"]:
                raise ValueError("The output is not enabled: set_on first")
            rate = self.state["amplifier_rate"]
            duration = self._burst_size * channel_state["pulses"]["divider"] / rate if rate else 0.0
            self._do("enable the pulse picker", "POST", "Advanced/EnablePp")
            time.sleep(max(0.01, duration + 0.005))
            self._do("disable the pulse picker after the burst", "POST", "Advanced/DisablePp")
            self._read()

    @action
    def start_laser(self):
        """Starts the laser with the selected preset (from standby this takes a minute or two); the output stays closed."""
        with self.lock:
            self._do("start", "POST", "Basic/TurnOn")
            self._read()

    @action
    def go_to_standby(self):
        """Sends the laser to standby (up to a minute; it takes no commands meanwhile)."""
        with self.lock:
            self._do("go to standby", "POST", "Basic/GoToStandby")
            self._read()

    @action
    def reset_interlock(self):
        """Resets the remote interlock (once its cause is gone)."""
        with self.lock:
            self._do("reset the remote interlock", "POST", "Advanced/ResetRemoteInterlock")
            self._read()

    @action
    def simulate_connection_loss(self, seconds: float = 3.0):
        """Only when simulating: the fake laser drops every request for a while (to see the device go offline and come back)."""
        if not self.simulate:
            raise ValueError("Only available with simulate = true")
        LightConversionPharos._fake.lose_for(seconds)

    # --- background --------------------------------------------------------------------------------------------------------------
    def run(self):
        while self.running:
            if self.sleep(self.poll_seconds):
                break
            with self.lock:
                self._read()


class FakePharos:
    """A PHAROS Supervisor REST server on a loopback port, for `simulate` and tests: the endpoints the driver uses, answered as Light
    Conversion's documentation shows them (numbers and booleans as JSON, strings as JSON strings, 403 with an empty body where the state
    forbids a command, 404 for an unknown path). The laser is operational at 200 kHz and 6 W with the output closed. `lost` (or
    `lose_for`) closes every connection without an answer; `calls` records (method, path, value)."""

    def __init__(self, version="v1"):
        self.version = version
        self.laser = "Operational"
        self.output_enabled = False
        self.pp_enabled = True
        self.divider = 1
        self.attenuator = 100.0
        self.pulse_count = 0
        self.trigger = "Internal"
        self.interlock = False
        self.errors, self.warnings = [], []
        self.ra_khz, self.ra_watts = 200.0, 6.0
        self.preset = 0
        self.bursts, self.lost, self.calls = [], False, []
        self.has_burst = True
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *args):
                pass

            def _handle(self, method):
                if fake.lost:
                    self.close_connection = True
                    return
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                value = decode(body)
                prefix = f"/{fake.version}/"
                path = self.path[len(prefix):] if self.path.startswith(prefix) else None
                fake.calls.append((method, path, value))
                code, answer = fake.answer(method, path, value) if path is not None else (404, None)
                payload = b"" if answer is None else json.dumps(answer).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):
                self._handle("GET")

            def do_PUT(self):
                self._handle("PUT")

            def do_POST(self):
                self._handle("POST")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True, name="fake-pharos").start()

    def lose_for(self, seconds: float):
        self.lost = True
        threading.Timer(seconds, lambda: setattr(self, "lost", False)).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def basic(self) -> dict:
        operational = self.laser == "Operational"
        out_khz = self.ra_khz / self.divider if operational else 0.0
        energy_uj = self.ra_watts / (self.ra_khz * 1e3) * self.attenuator / 100 * 1e6
        return {"ActualAttenuatorPercentage": self.attenuator, "ActualHarmonic": 1, "ActualOutputEnergy": round(energy_uj, 3),
                "ActualOutputFrequency": out_khz, "ActualOutputPower": round(self.ra_watts / self.divider * self.attenuator / 100, 4) if operational else 0.0,
                "ActualPpDivider": self.divider, "ActualRaFrequency": self.ra_khz, "ActualRaPower": self.ra_watts,
                "ActualStateName": "State" + self.laser, "ActualStateName2": "State" + self.laser,
                "GeneralStatus": {"Operational": "Running", "StandingBy": "Standing by"}.get(self.laser, self.laser),
                "IsOutputEnabled": self.output_enabled, "IsOutputOpen": self.output_enabled and not self.interlock,
                "IsEmissionWarningActive": self.output_enabled, "SelectedPresetIndex": self.preset,
                "TargetAttenuatorPercentage": self.attenuator, "TargetPpDivider": self.divider}

    def answer(self, method, path, value):
        operational = self.laser == "Operational"
        basic = self.basic()
        if method == "GET":
            if path == "Basic":
                return 200, basic
            if path.startswith("Basic/") and path[6:] in basic:
                return 200, basic[path[6:]]
            gets = {"Basic/Errors": self.errors, "Basic/Warnings": self.warnings, "Advanced/IsPpEnabled": "true" if self.pp_enabled else "false",
                    "Advanced/IsRemoteInterlockActive": self.interlock, "ExternalControl/PpTriggerSource": self.trigger}
            if self.has_burst:
                gets.update({"Advanced/TargetPulseCount": self.pulse_count, "Advanced/ActualPulseCount": self.pulse_count})
            return (200, gets[path]) if path in gets else (404, None)
        if method == "PUT":
            if path == "Basic/TargetPpDivider":
                if not isinstance(value, int) or value < 1 or self.laser not in ("Operational", "StandingBy"):
                    return 403, None
                self.divider = value
            elif path == "Basic/TargetAttenuatorPercentage":
                if not isinstance(value, (int, float)) or not 0 <= value <= 100 or self.laser not in ("Operational", "StandingBy"):
                    return 403, None
                self.attenuator = float(value)
            elif path == "Advanced/TargetPulseCount" and self.has_burst:
                if not operational or not isinstance(value, int) or value < 0:
                    return 403, None
                self.pulse_count = value
            elif path == "ExternalControl/PpTriggerSource":
                if self.laser != "StandingBy" or value not in ("Internal", "ExternalActiveLow", "ExternalActiveHigh"):
                    return 403, None
                self.trigger = value
            else:
                return 404, None
            return 200, None
        if method == "POST":
            if path == "Basic/EnableOutput":
                if not operational or self.interlock or self.errors:
                    return 403, None
                self.output_enabled = True
            elif path == "Basic/CloseOutput":
                if not operational:
                    return 403, None
                self.output_enabled = False
            elif path in ("Advanced/EnablePp", "Advanced/DisablePp"):
                if not operational:
                    return 403, None
                self.pp_enabled = path == "Advanced/EnablePp"
                if self.pp_enabled and self.pulse_count > 0 and self.output_enabled and self.trigger == "Internal":
                    self.bursts.append(self.pulse_count)
            elif path == "Basic/TurnOn":
                if self.laser != "StandingBy":
                    return 403, None
                self.laser = "Operational"
            elif path == "Basic/GoToStandby":
                if not operational:
                    return 403, None
                self.laser, self.output_enabled = "StandingBy", False
            elif path == "Advanced/ResetRemoteInterlock":
                self.interlock = False
            else:
                return 404, None
            return 200, None
        return 404, None
