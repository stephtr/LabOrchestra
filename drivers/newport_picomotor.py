# /// script
# requires-python = ">=3.11"
# dependencies = ["pyusb>=1.2", "libusb-package"]  # for USB only: raw USB through libusb (Ethernet needs neither)
# ///
# title: Newport Picomotor 8742 controller
# maker: Newport
# category: motion
"""Four open-loop axes, positions as counted steps; USB or Ethernet.

Picomotor actuators on a New Focus 8742 controller (four axes), over USB or Ethernet.

A Picomotor has no sensor: its position is the controller's count of steps (`TP?`), counted from where the controller was switched on, reset,
or told that this is zero (`set_zero`). A step is usually below 30 nm and not exactly the same each time, so the count is not a measurement
(the Positioner profile's step mode: unit "steps"). The count is lost when the controller is switched off; the actuators keep their place.

* `set_position` moves to a count, `move_by` by a number of steps; both return when the motor has stopped. `stop` ends a move in progress
  (the interrupted call fails with "stopped"). `jog` moves while a button is held (the controller's `MV`, at a fraction of the velocity). `set_velocity` in steps per second (at most 2000; 1750 for a "Tiny" Picomotor).
* `check_motors` lets the controller find out which motors are connected: it moves every axis one step back and forth.
* The controller is read every `poll_s`. If it cannot be reached, the device goes offline and reconnects by itself.
* `simulate = True` runs a fake controller on a real socket inside the driver: the same code path as to the hardware.

**Connection:** with `host` set, Ethernet (the controller's socket interface, `tcp_port` 23, commands end with CR). Without it, USB: the
controller is not a COM port but a raw USB device (vendor 0x104D, product 0x4000, 64-byte bulk endpoints), opened through libusb
(`pyusb`, `libusb-package`). On Windows that needs the USB driver that Newport's free Picomotor application installs (install it once);
on Linux a udev rule that lets the user open the device. Several controllers on USB are told apart by `usb_index` (0, 1, ... in the order
the system lists them). Several controllers chained over RS-485 are not supported. Written from the 8742 user manual and the USB handling
of pylablib and newfocus8742; untested on hardware."""

import re
import threading
import time

from laborchestra import Device, IpAddress, action
from laborchestra.jog import Jogs
from laborchestra.profiles import Positioner
from laborchestra.testing import FakeScpiServer
from laborchestra.transport import ConnectionLost, Tcp, Transport, TransportTimeout

AXES = 4
MOTOR_TYPES = {0: None, 1: "unknown", 2: "tiny", 3: "standard"}  # QM?
MAX_VELOCITY = {"tiny": 1750, "standard": 2000, "unknown": 2000}
VENDOR, PRODUCT, OUT, IN, PACKET = 0x104D, 0x4000, 0x02, 0x81, 64  # the 8742 on USB


class _Usb(Transport):
    """The 8742 over USB: commands go to the bulk endpoint OUT, replies come in packets of at most 64 bytes from IN and are put together up
    to their line end (a reply may be split across packets). Over USB a command ends with LF (manual 5.3.1); like pylablib, which was tried
    on a controller, a CR follows it."""

    def __init__(self, index: int = 0, **kw):
        super().__init__(termination="\n\r", read_termination="\n", **kw)
        self.index = index
        self._dev = None
        self._timeouts: tuple = (TimeoutError,)

    def _find(self):
        """All 8742s on USB, through the libusb that libusb-package brings (so nothing has to be installed beside the Python packages)."""
        try:
            import libusb_package
            import usb.core
        except ImportError as e:
            raise RuntimeError(f"USB needs the packages pyusb and libusb-package in the device's environment ({e})") from e
        self._timeouts = (TimeoutError, usb.core.USBTimeoutError)
        try:
            return list(libusb_package.find(find_all=True, idVendor=VENDOR, idProduct=PRODUCT))
        except usb.core.NoBackendError as e:
            raise RuntimeError(f"libusb could not be loaded ({e})") from e

    def _open(self) -> None:
        found = self._find()
        if self.index >= len(found):
            raise ConnectionLost(f"No 8742 controller with usb_index {self.index} on USB ({len(found)} found). Is it connected and switched on, and on Windows is "
                                 "the USB driver of Newport's Picomotor application installed? For Ethernet set 'host'.")
        self._dev, self._buf = found[self.index], b""
        try:  # stale bytes of an earlier session would end up in front of the first reply
            for _ in range(100):
                self._dev.read(IN, PACKET, 20)
        except Exception as e:
            if not isinstance(e, self._timeouts):
                self._close()
                raise ConnectionLost(f"Cannot open the 8742 on USB: {e} (on Linux: does a udev rule let this user open it?)") from e

    def _close(self) -> None:
        dev, self._dev = self._dev, None
        if dev is not None:
            try:
                import usb.util

                usb.util.dispose_resources(dev)
            except Exception:
                pass

    def _send(self, data: bytes) -> None:
        self._dev.write(OUT, data, int(self.timeout * 1000))

    def _recv_some(self, timeout: float) -> bytes:
        """One packet (the transport puts the reply together up to its line end); nothing within the time is ``b""``."""
        try:
            return bytes(self._dev.read(IN, PACKET, max(1, int(timeout * 1000))))
        except Exception as e:
            if isinstance(e, self._timeouts):
                return b""
            raise


class _FakeController:
    """A simulated 8742: motors move at their velocity, the step count and the errors behave as the manual says."""

    def __init__(self, connected):
        self.velocity = [2000] * AXES
        self.home = [0] * AXES
        self.motor = [3 if i < connected else 0 for i in range(AXES)]
        self._move = [(0.0, 0.0, 0.0, 1.0)] * AXES  # (start time, from, to, velocity): a velocity set later is for the next move
        self.errors = []
        # the controller starts every connection with a telnet negotiation
        self.server = FakeScpiServer(self.handle, idn="New_Focus 8742 v2.2 08/01/13 SN00000 (simulated)", termination="\r\n",
                                     greeting=b"\xff\xfd\x03\xff\xfb\x03\xff\xfb\x01")

    def _where(self, i):
        t0, a, b, velocity = self._move[i]
        travelled = (time.monotonic() - t0) * velocity
        return b if travelled >= abs(b - a) else a + travelled * (1 if b > a else -1)

    def _moving(self, i):
        return self._where(i) != self._move[i][2]

    def _error(self, code):
        self.errors.append(code)

    def handle(self, command):
        m = re.fullmatch(r"\s*(\d*)\s*([A-Za-z]{2})\s*(\?|[+-]?\d*)\s*", command)
        if not m:
            return self._error(6)
        axis, name, arg = m.group(1), m.group(2).upper(), m.group(3)
        if name == "TB" and arg == "?":
            code = self.errors.pop(0) if self.errors else 0
            return f"{code}, {MESSAGES.get(code % 100 if code >= 100 else code, 'ERROR')}"
        if name == "TE" and arg == "?":
            return str(self.errors.pop(0) if self.errors else 0)
        if name == "ST" and not axis:
            for i in range(AXES):
                self._stop(i)
            return None
        if name == "MC":
            return None
        if not axis:
            return self._error(37)
        i = int(axis) - 1
        if not 0 <= i < AXES:
            return self._error(9)
        here = round(self._where(i))
        if arg == "?":
            return str({"TP": here - self.home[i], "PA": round(self._move[i][2]) - self.home[i], "PR": round(self._move[i][2]) - self.home[i],
                        "MD": 0 if self._moving(i) else 1, "VA": self.velocity[i], "QM": self.motor[i], "DH": 0}.get(name, ""))
        if name in ("PA", "PR"):
            if self._moving(i):
                return self._error(100 * (i + 1) + 14)
            if not self.motor[i]:
                return self._error(100 * (i + 1) + 8)
            target = int(arg) + (self.home[i] if name == "PA" else here)
            self._move[i] = (time.monotonic(), here, target, self.velocity[i])
        elif name == "MV":  # move until stopped
            if self._moving(i):
                return self._error(100 * (i + 1) + 14)
            if not self.motor[i] or arg not in ("+", "-"):
                return self._error(100 * (i + 1) + 8 if not self.motor[i] else 6)
            self._move[i] = (time.monotonic(), here, here + (10**9 if arg == "+" else -10**9), self.velocity[i])
        elif name == "VA":
            if not 1 <= int(arg or 0) <= 2000:
                return self._error(100 * (i + 1) + 1)
            self.velocity[i] = int(arg)
        elif name == "DH":
            self.home[i] = here - int(arg or 0)
        elif name in ("ST", "AB"):
            self._stop(i)
        else:
            self._error(6)
        return None

    def _stop(self, i):
        here = round(self._where(i))
        self._move[i] = (time.monotonic(), here, here, 1.0)


MESSAGES = {0: "NO ERROR DETECTED", 1: "PARAMETER OUT OF RANGE", 6: "COMMAND DOES NOT EXIST", 8: "MOTOR NOT CONNECTED", 9: "AXIS NUMBER OUT OF RANGE",
            14: "MOTION IN PROGRESS", 37: "AXIS NUMBER MISSING"}


def _clean(reply: str) -> str:
    """Without the telnet negotiation the controller sends when a connection starts (bytes the text decoding cannot read, and control characters)."""
    return "".join(ch for ch in reply if ch.isprintable() and ch != "�").strip()


class NewportPicomotor(Device):
    """Up to four Picomotors on a New Focus 8742. Positions are steps, counted by the controller."""

    profiles = [Positioner]

    host: IpAddress = ""  # address of the controller on the network; empty: USB
    tcp_port: int = 23
    usb_index: int = 0  # with USB: which controller (0, 1, ... with several)
    axes = ["linear", "linear", "linear", "linear"]  # what each axis (1 to 4) moves: "linear" (an actuator) or "rotation" (the tilt of a mount)
    simulate = False  # no hardware: a fake controller with motors on the axes listed in `axes`
    poll_s = 0.5  # how often positions are read
    timeout_s = 2.0
    move_timeout_s = 600.0  # a move that lasts longer is stopped and fails (2000 steps per second: 1.2 million steps)

    state = {"simulated": False, "identity": None, "channels": []}

    def connect(self):
        if not 1 <= len(self.axes) <= AXES or any(t not in ("linear", "rotation") for t in self.axes):
            raise ValueError(f"'axes' lists one to four axes, each \"linear\" or \"rotation\": {self.axes}")
        self.state["simulated"] = self.simulate
        host, port = self.host, self.tcp_port
        if self.simulate:
            if getattr(self, "_fake", None) is None:
                self._fake = _FakeController(len(self.axes))
            host, port = self._fake.server.host, self._fake.server.port
        if host:
            self._link = Tcp(host, port, timeout=self.timeout_s, termination="\r", read_termination="\r\n")
        else:
            self._link = _Usb(self.usb_index, timeout=self.timeout_s)
        self._link.open()
        self._stopped = [threading.Event() for _ in self.axes]
        self._jogs = Jogs(self, start=self._start_jog, halt=self._halt_jog)
        with self.lock:
            self.state["identity"] = self._query("*IDN?")
            self._errors()  # whatever an earlier connection left in the controller's error list
            channels = []
            for i, kind in enumerate(self.axes):
                motor = MOTOR_TYPES.get(int(self._query(f"{i + 1}QM?")))
                target = float(self._query(f"{i + 1}PA?"))  # the controller's, so a restart of the device keeps it
                channels.append({"type": kind, "unit": "steps", "mode": "step", "modes": ["step"], "target_position": target, "actual_position": target,
                                 "velocity": float(self._query(f"{i + 1}VA?")), "is_moving": False, "motor": motor,
                                 "status": "ok" if motor else "no motor connected"})
            self.state["channels"] = channels
            self._read()

    # --- talking to the controller ----------------------------------------------------------------
    def _query(self, command):
        return _clean(self._link.query(command))

    def _command(self, command, what):
        """Send a command, then ask the controller whether it refused it (its errors are in a list, read with TB?)."""
        self._link.write(command)
        problems = self._errors()
        if problems:
            raise ValueError(f"{what}: the controller says {'; '.join(problems)}")

    def _errors(self):
        problems = []
        for _ in range(10):  # the list holds at most ten
            code, _, message = self._query("TB?").partition(",")
            if code.strip() in ("", "0"):
                break
            problems.append(f"{code.strip()} {message.strip()}")
        return problems

    def _read(self, only=None):
        for i, channel in enumerate(self.state["channels"]):
            if only is not None and i != only:
                continue
            channel["actual_position"] = float(self._query(f"{i + 1}TP?"))
            channel["is_moving"] = self._query(f"{i + 1}MD?") == "0"
        return self.state["channels"][only]["is_moving"] if only is not None else None

    def _channel(self, channel):
        if not isinstance(channel, int) or isinstance(channel, bool) or not 0 <= channel < len(self.state["channels"]):
            raise ValueError(f"There is no channel {channel!r} (0 to {len(self.state['channels']) - 1})")
        return self.state["channels"][channel]

    # --- actions ---------------------------------------------------------------------------------
    @action
    def set_position(self, channel: int, position: float):
        """Moves to a step count (counted from where the controller started or `set_zero` was called) and returns when the motor has stopped."""
        state = self._channel(channel)
        if position != int(position):
            raise ValueError(f"A Picomotor moves in whole steps, not {position}")
        self._move(channel, state, f"{channel + 1}PA{int(position)}", float(int(position)))

    @action
    def move_by(self, channel: int, distance: float):
        """Moves by a number of steps (negative: backwards) from the target and returns when the motor has stopped."""
        state = self._channel(channel)
        if distance != int(distance):
            raise ValueError(f"A Picomotor moves in whole steps, not {distance}")
        target = state["target_position"] + int(distance)
        self._move(channel, state, f"{channel + 1}PA{int(target)}", target)  # to a count, so the target never drifts when a step is retried

    def _move(self, channel, state, command, target):
        self._stopped[channel].clear()
        with self.lock:
            self._command(command, f"Moving channel {channel}")
        state["target_position"] = target
        end, arrived = time.monotonic() + self.move_timeout_s, False
        try:
            while True:
                with self.lock:
                    moving = self._read(channel)
                if self._stopped[channel].is_set():
                    raise InterruptedError(f"The move of channel {channel} was stopped")
                if not moving:
                    arrived = True
                    return
                if time.monotonic() > end:
                    with self.lock:
                        self._link.write(f"{channel + 1}ST")
                    raise TimeoutError(f"Channel {channel} did not arrive within {self.move_timeout_s:g} s; stopped")
                if not self.running:
                    raise RuntimeError("The device is shutting down")
                self.sleep(0.02)
        finally:
            with self.lock:
                if not arrived:  # stopped on the way: the controller decelerates, so the motor may still move for a moment
                    self._halt_motor(channel)
                self._read(channel)
            if not arrived:  # the next move_by counts from where it is
                state["target_position"] = state["actual_position"]

    @action
    def jog(self, channel: int, speed: float):
        """Moves while a button is held: speed -1 to 1 of the velocity (the sign is the direction), 0 stops; it stops by itself 0.25 s after
        the last call (call it every 0.1 s). The count is read when it stops."""
        self._channel(channel)
        self._jogs.jog(channel, speed)

    def _start_jog(self, channel, speed):
        state = self.state["channels"][channel]
        self._stopped[channel].set()  # a move waiting for its end fails with "stopped"
        with self.lock:
            self._halt_motor(channel)  # the controller takes no new move while one is in progress, nor a new velocity
            self._command(f"{channel + 1}VA{max(1, round(abs(speed) * state['velocity']))}", f"Jogging channel {channel}")
            self._command(f"{channel + 1}MV{'+' if speed > 0 else '-'}", f"Jogging channel {channel}")
            state["is_moving"] = True

    def _halt_jog(self, channel):
        state = self.state["channels"][channel]
        with self.lock:
            self._halt_motor(channel)
            self._command(f"{channel + 1}VA{int(state['velocity'])}", f"Setting the velocity of channel {channel} back")
            self._read(channel)
            state["target_position"] = state["actual_position"]

    def _halt_motor(self, channel):
        """Stops the motor and waits until it stands (the controller decelerates)."""
        if self._query(f"{channel + 1}MD?") == "1":
            return
        self._link.write(f"{channel + 1}ST")
        end = time.monotonic() + 2
        while self._query(f"{channel + 1}MD?") == "0" and time.monotonic() < end:
            time.sleep(0.01)

    @action
    def stop(self, channel: int | None = None):
        """Stops one channel, or all of them (with the deceleration the controller has); a move in progress there fails with 'stopped'."""
        for i in [channel] if channel is not None else range(len(self.state["channels"])):
            self._channel(i)
            if self._jogs.is_jogging(i):
                self._jogs.forget(i)
                self._halt_jog(i)
                continue
            self._stopped[i].set()
            with self.lock:
                self._link.write(f"{i + 1}ST")

    @action
    def set_velocity(self, channel: int, velocity: float):
        """Steps per second: 1 to 2000 (1750 for a "Tiny" Picomotor). Applies to the next move."""
        state = self._channel(channel)
        highest = MAX_VELOCITY.get(state.get("motor") or "unknown", 2000)
        if velocity != int(velocity) or not 1 <= velocity <= highest:
            raise ValueError(f"The velocity is a whole number of steps per second, 1 to {highest}")
        with self.lock:
            self._command(f"{channel + 1}VA{int(velocity)}", f"Setting the velocity of channel {channel}")
            state["velocity"] = float(self._query(f"{channel + 1}VA?"))

    @action
    def set_zero(self, channel: int):
        """From now on the count of this channel is 0 where the motor is (the controller's home position; nothing moves)."""
        state = self._channel(channel)
        with self.lock:
            self._command(f"{channel + 1}DH0", f"Setting the zero of channel {channel}")
            state["target_position"] = 0.0
            self._read(channel)

    @action
    def check_motors(self):
        """Lets the controller find out which motors are connected (each axis moves one step back and forth)."""
        with self.lock:
            self._command("MC", "Checking the motors")
            for _ in range(100):  # one step back and forth on each axis, one after the other
                if all(self._query(f"{i + 1}MD?") == "1" for i in range(len(self.state["channels"]))):
                    break
                time.sleep(0.1)
            for i, channel in enumerate(self.state["channels"]):
                channel["motor"] = MOTOR_TYPES.get(int(self._query(f"{i + 1}QM?")))
                channel["status"] = "ok" if channel["motor"] else "no motor connected"

    @action
    def simulate_connection_loss(self, seconds: float = 3.0):
        """Only when simulating: the fake controller drops the connection and refuses new ones for a while (to see how the dashboard copes)."""
        if not self.simulate:
            raise ValueError("Only available with simulate = True")
        self._fake.server.refuse_for(seconds)
        self._fake.server.drop()

    # --- background ------------------------------------------------------------------------------
    def run(self):
        while self.running:
            if self.sleep(self.poll_s):
                break
            with self.lock:
                self._read()  # a lost connection raises here: the device goes offline and comes back by itself

    def close(self):
        link = getattr(self, "_link", None)
        if link:
            link.close()
        fake = getattr(self, "_fake", None)
        if fake and not self.running:
            fake.server.stop()
            self._fake = None
