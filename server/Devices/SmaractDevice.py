from smaract import ctl
import ctypes
import math
import threading
import time
from typing import Callable, Any

state = {"channels": [], "connected": False}

argv: Any
is_running: bool
send_status_update: Callable[[], None]

if not hasattr(argv, "device"):
    raise Exception("Smaract: Missing `device`")

# serialises device access between the polling loop in main() and actions (move_to, connect, disconnect, ...)
device_lock = threading.RLock()
handle = None
num_channels = 0


def get_scale_factor(move_mode):
    if move_mode == "closed-loop":
        return 1_000_000
    elif move_mode == "scan":
        return 65535 / 100
    else:
        return 1


def _require_connection():
    if handle is None:
        raise Exception("Smaract is disconnected")


def move_to(iChannel, position, mode):
    with device_lock:
        _require_connection()
        if iChannel < 0 or iChannel >= num_channels:
            raise Exception("Invalid channel number")
        channel = state["channels"][iChannel]
        if channel["mode"] != mode:
            raise Exception("Invalid move mode")
        if mode == "open-loop":
            position -= channel["targetPosition"]
        channel["targetPosition"] = position
        ctl.Move(handle, iChannel, int(position * get_scale_factor(channel["mode"]) + 0.5))


def set_mode(iChannel, mode):
    with device_lock:
        _require_connection()
        if iChannel < 0 or iChannel >= num_channels:
            raise Exception("Invalid channel number")
        if mode not in ["closed-loop", "open-loop", "scan"]:
            raise Exception(f"Invalid move mode {mode}")
        ctl.SetProperty_i32(
            handle,
            iChannel,
            ctl.Property.MOVE_MODE,
            ctl.MoveMode.CL_ABSOLUTE if mode == "closed-loop"
            else ctl.MoveMode.STEP if mode == "open-loop"
            else ctl.MoveMode.SCAN_ABSOLUTE,
        )
        target_position = 0
        move_velocity = 0
        if mode == "closed-loop":
            target_position = ctl.GetProperty_i64(handle, iChannel, ctl.Property.TARGET_POSITION)
            move_velocity = ctl.GetProperty_i64(handle, iChannel, ctl.Property.MOVE_VELOCITY)
        elif mode == "scan":
            target_position = ctl.GetProperty_i64(handle, iChannel, ctl.Property.SCAN_POSITION)
            move_velocity = ctl.GetProperty_i64(handle, iChannel, ctl.Property.SCAN_VELOCITY)
        scale_factor = get_scale_factor(mode)
        channel = state["channels"][iChannel]
        channel["mode"] = mode
        channel["targetPosition"] = target_position / scale_factor
        channel["velocity"] = move_velocity / scale_factor


def set_velocity(iChannel, velocity, mode):
    with device_lock:
        _require_connection()
        if iChannel < 0 or iChannel >= num_channels:
            raise Exception("Invalid channel number")
        channel = state["channels"][iChannel]
        if channel["mode"] != mode:
            raise Exception("Invalid move mode")
        if mode == "closed-loop":
            ctl.SetProperty_i64(handle, iChannel, ctl.Property.MOVE_VELOCITY, int(velocity * get_scale_factor(mode) + 0.5))
        if mode == "scan":
            ctl.SetProperty_i64(handle, iChannel, ctl.Property.SCAN_VELOCITY, int(velocity * get_scale_factor(mode) + 0.5))
        channel["velocity"] = velocity


def stop():
    with device_lock:
        _require_connection()
        for i in range(num_channels):
            ctl.Stop(handle, i)


def _read_channels():
    """Reads all channels from the controller and rebuilds state["channels"]."""
    global num_channels
    channels = []
    n = ctl.GetProperty_i32(handle, 0, ctl.Property.NUMBER_OF_CHANNELS)
    for i in range(n):
        channel_type = ctl.GetProperty_i32(handle, i, ctl.Property.POS_MOVEMENT_TYPE)
        actual_position = ctl.GetProperty_i64(handle, i, ctl.Property.POSITION)
        move_mode = ctl.GetProperty_i32(handle, i, ctl.Property.MOVE_MODE)
        if channel_type not in [ctl.MovementType.LINEAR, ctl.MovementType.ROTATORY, ctl.MovementType.GONIOMETER]:
            channels.append({
                "type": "unknown",
                "targetPosition": 0,
                "actualPosition": 0,
                "mode": "unknown",
                "supportedModes": [],
            })
            continue

        if move_mode == ctl.MoveMode.CL_ABSOLUTE:
            converted_move_mode = "closed-loop"
        elif move_mode == ctl.MoveMode.STEP:
            converted_move_mode = "open-loop"
        elif move_mode == ctl.MoveMode.SCAN_ABSOLUTE:
            converted_move_mode = "scan"
        else:
            converted_move_mode = "unknown"
            print(f"Smaract channel {i}: unknown move mode {move_mode}")

        # Startwerte, damit die Variablen in jedem Fall definiert sind
        target_position = 0
        move_velocity = 0
        if converted_move_mode == "closed-loop":
            target_position = ctl.GetProperty_i64(handle, i, ctl.Property.TARGET_POSITION)
            move_velocity = ctl.GetProperty_i64(handle, i, ctl.Property.MOVE_VELOCITY)
        elif converted_move_mode == "scan":
            target_position = ctl.GetProperty_i64(handle, i, ctl.Property.SCAN_POSITION)
            move_velocity = ctl.GetProperty_i64(handle, i, ctl.Property.SCAN_VELOCITY)

        scale_factor = get_scale_factor(converted_move_mode)
        channels.append({
            "type": "linear" if channel_type == ctl.MovementType.LINEAR else "rotation",
            "targetPosition": target_position / scale_factor,
            "actualPosition": actual_position / 1_000_000,  # convert to um
            "velocity": move_velocity / scale_factor,
            "mode": converted_move_mode,
            "supportedModes": ["closed-loop", "open-loop", "scan"],  # todo: get supported modes from device
        })
    state["channels"] = channels
    num_channels = n


def _open():
    global handle
    handle = ctl.Open(argv.device)
    try:
        _read_channels()
    except Exception:
        _close()
        raise
    state["connected"] = True


def _close():
    global handle
    if handle is not None:
        try:
            ctl.Close(handle)
        except Exception as e:
            print(f"Smaract: closing connection failed ({e})")
    handle = None
    state["connected"] = False


def connect():
    """Action: opens the controller (does nothing if already connected)."""
    with device_lock:
        if handle is None:
            _open()
    send_status_update()
    print("Smaract: connected")


def disconnect():
    """Action: closes the controller, e.g. to use it from another program. Last positions stay visible."""
    with device_lock:
        _close()
    send_status_update()
    print("Smaract: disconnected")


def reconnect():
    """Action: disconnect + connect in one step."""
    with device_lock:
        _close()
        _open()
    send_status_update()
    print("Smaract: reconnected")


# If the controller is off when the server starts, the device still loads (disconnected)
# so it can be connected later from the UI.
try:
    _open()
except Exception as e:
    print(f"Smaract: could not connect at startup ({e}). Use Connect in the UI.")


# ======================================================================================
# Xbox-Controller (XInput, USB oder Bluetooth) – Hintergrund-Thread im Gerät
#
# Ein/aus über den Controller-Button im Smaract-Panel (oder Start am Controller).
#   linker Stick    links/rechts Kanal 0, hoch/runter Kanal 2        (fahren, Tempo = Geschwindigkeit)
#   rechter Stick   links/rechts Kanal 3, hoch/runter Kanal 4
#   Steuerkreuz     links/rechts Kanal 1, hoch/runter Kanal 5        (Schritte der Schrittweite, halten = wiederholen)
#   R2 / L2         Schrittweite größer / kleiner   (1-2-5-Stufen, auch im Panel setzbar)
#   R1 / L1         Geschwindigkeit größer / kleiner
#   B               sofort alles stoppen und Controller aus
# Jede Aktion gibt kurzes Rütteln als Rückmeldung.
# Abschalten des ganzen Features: RegisterDevice(..., new { device = ..., gamepad = false })
# ======================================================================================

GAMEPAD = bool(getattr(argv, "gamepad", True))

# Sticks: (Achse, Kanal, Richtung) – Richtung -1, falls eine Achse falsch herum fährt
GAMEPAD_STICKS = [
    ("sThumbLX", 0, +1),
    ("sThumbLY", 2, +1),
    ("sThumbRX", 3, +1),
    ("sThumbRY", 4, +1),
]
# Steuerkreuz: Bit -> (Kanal, Richtung)
GAMEPAD_DPAD = {
    0x0008: (1, +1),   # rechts
    0x0004: (1, -1),   # links
    0x0001: (5, +1),   # hoch
    0x0002: (5, -1),   # runter
}

GAMEPAD_STEP = 10.0           # µm, Startwert der Schrittweite
GAMEPAD_SPEED = 20.0          # µm/s bei Vollausschlag, Startwert
GAMEPAD_STEPS = [0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000]
GAMEPAD_SPEEDS = [0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000]
GAMEPAD_REPEAT_DELAY = 0.5    # s halten, bis das Steuerkreuz wiederholt
GAMEPAD_REPEAT_EVERY = 0.2    # s
GAMEPAD_LEAD = 0.3            # s: so weit fährt eine Achse höchstens nach, wenn die Verbindung hängt
GAMEPAD_AUTO_OFF = 600        # s ohne Eingabe -> Controller aus (0 = nie)
GAMEPAD_TICK = 0.05           # s

_BUTTON_START, _BUTTON_B, _BUTTON_L1, _BUTTON_R1 = 0x0010, 0x2000, 0x0100, 0x0200
_DEADZONE_LEFT, _DEADZONE_RIGHT = 7849, 8689   # XInput-Standardwerte

state["gamepad"] = {
    "available": False,   # XInput gefunden
    "enabled": False,     # im Panel eingeschaltet
    "connected": False,   # Controller angesteckt
    "stepSize": GAMEPAD_STEP,
    "speed": GAMEPAD_SPEED,
}
_gamepad = None


class _XInputGamepad(ctypes.Structure):
    _fields_ = [("wButtons", ctypes.c_ushort), ("bLeftTrigger", ctypes.c_ubyte), ("bRightTrigger", ctypes.c_ubyte),
                ("sThumbLX", ctypes.c_short), ("sThumbLY", ctypes.c_short),
                ("sThumbRX", ctypes.c_short), ("sThumbRY", ctypes.c_short)]


class _XInputState(ctypes.Structure):
    _fields_ = [("dwPacketNumber", ctypes.c_uint), ("Gamepad", _XInputGamepad)]


class _XInputVibration(ctypes.Structure):
    _fields_ = [("wLeftMotorSpeed", ctypes.c_ushort), ("wRightMotorSpeed", ctypes.c_ushort)]


def _load_xinput():
    for name in ("xinput1_4", "xinput1_3", "xinput9_1_0"):
        try:
            return ctypes.WinDLL(name)
        except (OSError, AttributeError):
            continue
    return None


def _axis(raw, deadzone):
    """Stickwert -> -1 … 1 ohne Totzone, quadratisch (feinfühlig um die Mitte)."""
    value = max(-1.0, raw / 32767)
    dz = deadzone / 32767
    if abs(value) <= dz:
        return 0.0
    scaled = min(1.0, (abs(value) - dz) / (1 - dz))
    return math.copysign(scaled * scaled, value)


def _ladder(values, current, direction):
    """nächste 1-2-5-Stufe über (direction > 0) bzw. unter dem aktuellen Wert"""
    if direction > 0:
        return next((v for v in values if v > current * 1.0001), values[-1])
    return next((v for v in reversed(values) if v < current * 0.9999), values[0])


class _Pad:
    """Erster angeschlossener Xbox-Controller; wird alle 2 s gesucht, solange keiner da ist."""

    def __init__(self, dll):
        self.dll = dll
        self.index = None
        self.next_scan = 0.0

    def read(self):
        if self.index is None:
            now = time.monotonic()
            if now < self.next_scan:
                return None
            self.next_scan = now + 2
            for i in range(4):
                current = _XInputState()
                if self.dll.XInputGetState(i, ctypes.byref(current)) == 0:
                    self.index = i
                    return current.Gamepad
            return None
        current = _XInputState()
        if self.dll.XInputGetState(self.index, ctypes.byref(current)) != 0:
            self.index = None
            return None
        return current.Gamepad

    def vibrate(self, strength):
        if self.index is not None:
            self.dll.XInputSetState(self.index, ctypes.byref(_XInputVibration(strength, strength)))


class _GamepadControl:
    def __init__(self, pad):
        self.pad = pad
        self.previous = 0
        self.triggers = {"bLeftTrigger": False, "bRightTrigger": False}
        self.jogging = set()        # Kanäle, die gerade per Stick fahren
        self.fraction = {}          # open-loop: angefangene Schritte
        self.held = {}              # Steuerkreuz-Bit -> nächster Wiederholzeitpunkt
        self.last_input = time.monotonic()
        self.rumble_lock = threading.Lock()
        self.rumble_queue = []      # [(Zeitpunkt, Stärke)]

    # --- Rückmeldung -------------------------------------------------------------------
    def rumble(self, pulses=1, strength=30000, length=0.07):
        now = time.monotonic()
        with self.rumble_lock:
            self.rumble_queue = []
            for i in range(pulses):
                self.rumble_queue += [(now + 0.2 * i, strength), (now + 0.2 * i + length, 0)]

    def _run_rumble(self):
        now = time.monotonic()
        with self.rumble_lock:
            while self.rumble_queue and self.rumble_queue[0][0] <= now:
                self.pad.vibrate(self.rumble_queue.pop(0)[1])

    # --- Bewegung ----------------------------------------------------------------------
    def _jog(self, i, deflection, dt):
        channel = state["channels"][i]
        mode = channel["mode"]
        if mode == "closed-loop":
            speed = abs(deflection) * state["gamepad"]["speed"]                 # µm/s
            actual = ctl.GetProperty_i64(handle, i, ctl.Property.POSITION)      # pm
            target = actual + math.copysign(max(speed * GAMEPAD_LEAD, 0.01) * 1_000_000, deflection)
            ctl.SetProperty_i64(handle, i, ctl.Property.MOVE_VELOCITY, max(1, int(speed * 1_000_000)))
            ctl.Move(handle, i, int(target))
            channel["targetPosition"] = target / 1_000_000
        elif mode == "open-loop":
            # Vollausschlag = eingestellte Schrittfrequenz des Kanals
            frequency = ctl.GetProperty_i32(handle, i, ctl.Property.STEP_FREQUENCY)
            steps = self.fraction.get(i, 0.0) + deflection * frequency * dt
            whole = int(steps)
            self.fraction[i] = steps - whole
            if whole:
                ctl.Move(handle, i, whole)
                channel["targetPosition"] += whole
        elif mode == "scan":
            target = min(100.0, max(0.0, channel["targetPosition"] + deflection * 20.0 * dt))  # 20 %/s
            ctl.Move(handle, i, int(target * get_scale_factor("scan") + 0.5))
            channel["targetPosition"] = target
        else:
            return
        self.jogging.add(i)

    def _stop_jog(self, i):
        self.jogging.discard(i)
        self.fraction.pop(i, None)
        if handle is None or i >= num_channels:
            return
        channel = state["channels"][i]
        if channel["mode"] == "scan":
            return  # Scan fährt absolut und steht am Ziel
        ctl.Stop(handle, i)
        if channel["mode"] == "closed-loop":
            # Geschwindigkeit aus dem Panel wiederherstellen, Ziel = aktuelle Position
            ctl.SetProperty_i64(handle, i, ctl.Property.MOVE_VELOCITY,
                                int(channel.get("velocity", 0) * 1_000_000 + 0.5))
            channel["targetPosition"] = ctl.GetProperty_i64(handle, i, ctl.Property.POSITION) / 1_000_000

    def stop_jogs(self):
        with device_lock:
            for i in list(self.jogging):
                try:
                    self._stop_jog(i)
                except Exception as e:
                    print(f"Smaract-Gamepad: Stopp Kanal {i} fehlgeschlagen ({e})")
            self.jogging.clear()

    def _step(self, i, direction):
        channel = state["channels"][i]
        size = state["gamepad"]["stepSize"]
        if channel["mode"] == "closed-loop":
            target = channel["targetPosition"] + direction * size
            ctl.Move(handle, i, int(round(target * 1_000_000)))
            channel["targetPosition"] = target
        elif channel["mode"] == "open-loop":
            steps = direction * max(1, round(size))          # open-loop: Schrittweite = Anzahl Schritte
            ctl.Move(handle, i, steps)
            channel["targetPosition"] += steps
        elif channel["mode"] == "scan":
            target = min(100.0, max(0.0, channel["targetPosition"] + direction * 0.5))  # 0,5 % pro Druck
            ctl.Move(handle, i, int(target * get_scale_factor("scan") + 0.5))
            channel["targetPosition"] = target
        else:
            return
        self.rumble(1, 18000, 0.04)

    # --- ein Durchlauf -----------------------------------------------------------------
    def tick(self, dt):
        pad = self.pad.read()
        if (pad is not None) != state["gamepad"]["connected"]:
            if pad is None:
                self.stop_jogs()
            state["gamepad"]["connected"] = pad is not None
            send_status_update()
            print("Smaract-Gamepad: Controller " + ("verbunden" if pad else "getrennt"))
        if pad is None:
            return
        self._run_rumble()

        buttons = pad.wButtons
        pressed = buttons & ~self.previous
        self.previous = buttons
        now = time.monotonic()

        if pressed & _BUTTON_B:
            with device_lock:
                if handle is not None:
                    for i in range(num_channels):
                        ctl.Stop(handle, i)
            _set_gamepad_enabled(False, "Stopp (B)")
            return
        if pressed & _BUTTON_START:
            _set_gamepad_enabled(not state["gamepad"]["enabled"])
            return
        if not state["gamepad"]["enabled"]:
            self.held.clear()
            return

        # R1/L1: Geschwindigkeit, R2/L2: Schrittweite
        if pressed & (_BUTTON_L1 | _BUTTON_R1):
            direction = 1 if pressed & _BUTTON_R1 else -1
            state["gamepad"]["speed"] = _ladder(GAMEPAD_SPEEDS, state["gamepad"]["speed"], direction)
            self.rumble(1 if direction > 0 else 2, 26000, 0.05)
            send_status_update()
        for name, direction in (("bRightTrigger", 1), ("bLeftTrigger", -1)):
            value = getattr(pad, name)
            was_pressed = self.triggers[name]
            self.triggers[name] = value > 128 or (was_pressed and value > 64)
            if self.triggers[name] and not was_pressed:
                state["gamepad"]["stepSize"] = _ladder(GAMEPAD_STEPS, state["gamepad"]["stepSize"], direction)
                self.rumble(1 if direction > 0 else 2, 26000, 0.05)
                send_status_update()

        deflections = {}
        for field, i, direction in GAMEPAD_STICKS:
            deadzone = _DEADZONE_LEFT if field in ("sThumbLX", "sThumbLY") else _DEADZONE_RIGHT
            deflections[i] = direction * _axis(getattr(pad, field), deadzone)

        if any(deflections.values()) or buttons or self.triggers["bLeftTrigger"] or self.triggers["bRightTrigger"]:
            self.last_input = now
        elif GAMEPAD_AUTO_OFF and now - self.last_input > GAMEPAD_AUTO_OFF:
            _set_gamepad_enabled(False, f"{GAMEPAD_AUTO_OFF // 60} min ohne Eingabe")
            return

        with device_lock:
            if handle is None:
                self.jogging.clear()
                return
            for i, deflection in deflections.items():
                if i >= num_channels:
                    continue
                if deflection:
                    self._jog(i, deflection, dt)
                elif i in self.jogging:
                    self._stop_jog(i)
            # Steuerkreuz: ein Schritt beim Drücken, beim Halten wiederholt
            for bit, (i, direction) in GAMEPAD_DPAD.items():
                if not buttons & bit:
                    self.held.pop(bit, None)
                    continue
                if i >= num_channels or i in self.jogging:
                    continue
                if pressed & bit:
                    self.held[bit] = now + GAMEPAD_REPEAT_DELAY
                    self._step(i, direction)
                elif now >= self.held.get(bit, float("inf")):
                    self.held[bit] = now + GAMEPAD_REPEAT_EVERY
                    self._step(i, direction)


def _set_gamepad_enabled(enabled, reason=None):
    changed = state["gamepad"]["enabled"] != enabled
    state["gamepad"]["enabled"] = enabled
    if _gamepad is not None:
        if not enabled:
            _gamepad.stop_jogs()
            _gamepad.held.clear()
        _gamepad.last_input = time.monotonic()
        if changed:
            _gamepad.rumble(1, 40000, 0.25) if enabled else _gamepad.rumble(2, 40000, 0.1)
    send_status_update()
    if changed:
        print("Smaract-Gamepad: " + ("an" if enabled else "aus") + (f" ({reason})" if reason else ""))


def _gamepad_loop():
    global _gamepad
    dll = _load_xinput()
    if dll is None:
        print("Smaract-Gamepad: XInput nicht verfügbar – Controller-Steuerung aus")
        return
    _gamepad = _GamepadControl(_Pad(dll))
    state["gamepad"]["available"] = True
    send_status_update()
    last = time.monotonic()
    last_error = None
    while is_running:
        now = time.monotonic()
        try:
            _gamepad.tick(min(now - last, 0.2))
            last_error = None
        except Exception as e:
            if str(e) != last_error:
                print(f"Smaract-Gamepad: {e}")
                last_error = str(e)
            _gamepad.stop_jogs()
        last = now
        time.sleep(GAMEPAD_TICK)
    _gamepad.stop_jogs()
    _gamepad.pad.vibrate(0)


def gamepad_on():
    """Aktion (Panel-Button): Controller-Steuerung einschalten."""
    _set_gamepad_enabled(True)


def gamepad_off():
    """Aktion (Panel-Button): Controller-Steuerung ausschalten, laufende Stick-Bewegungen stoppen."""
    _set_gamepad_enabled(False)


def gamepad_set_step(step_size):
    """Aktion (Panel): Schrittweite in µm."""
    state["gamepad"]["stepSize"] = min(10_000.0, max(0.001, float(step_size)))
    send_status_update()


def gamepad_set_speed(speed):
    """Aktion (Panel): Geschwindigkeit bei Vollausschlag in µm/s."""
    state["gamepad"]["speed"] = min(10_000.0, max(0.01, float(speed)))
    send_status_update()


def main():
    if GAMEPAD:
        threading.Thread(target=_gamepad_loop, name="smaract-gamepad", daemon=True).start()
    while is_running:
        try:
            with device_lock:
                if handle is not None:
                    for i in range(num_channels):
                        actual_position = ctl.GetProperty_i64(handle, i, ctl.Property.POSITION)
                        state["channels"][i]["actualPosition"] = actual_position / 1_000_000  # convert to um
            send_status_update()
        except Exception:
            pass
        time.sleep(0.1)
    with device_lock:
        _close()


def on_save_snapshot():
    return [channel["actualPosition"] for channel in state["channels"]]
