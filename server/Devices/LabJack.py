"""
LabJack U6 (+ Mux80) als Server-Geraet – die "Signals"-Drehregler aus dem alten Cavity-Control.

Liest ueber den LabJack-UD-Treiber (LabJackUD.dll, war fuer Cavity-Control schon installiert)
dieselben Kanaele wie Cavity-Control (ADCExtensions.cs) mit ~20 Hz:
  49 Backscattering (fuer "Teilchen gefangen"),
  50/51 X+/X-, 52/53 Y+/Y-, 54/55 Z+/Z-, 56/57 phi+/phi-   (Split detection)
  58/59 Cav V-/V+, 60/61 Cav H-/H+                           (Het Cavity)
  62/63 Back V-/V+, 64/65 Back H-/H+                         (Het Back)

Registrierung (DeviceManager.cs):
  RegisterDevice("labjack", new PythonDevice("Devices/LabJack.py"));
  optional: new { address = "0", rate = 20, dll = @"C:\\...\\LabJackUD.dll" }

Actions: connect, disconnect, reconnect,
         set_sensitivity(0|1|2)          0: 10 V, 1: 1 V, 2: 0.1 V Vollausschlag (wie der Slider im alten Programm)
Einstellungen bleiben in labjack_settings.json (Server-Ordner) erhalten.
"""
import ctypes
import json
import os
import threading
import time
from collections import deque
from typing import Any, Callable

argv: Any
is_running: bool
send_status_update: Callable[[], None]


def _arg(name, default):
    try:
        source = argv
    except NameError:
        return default
    if source is None:
        return default
    if isinstance(source, dict):
        return source.get(name, default) or default
    return getattr(source, name, None) or default


ADDRESS = str(_arg("address", "0"))          # wie Cavity-Control: erstes gefundenes U6
RATE_HZ = float(_arg("rate", 20.0))
DLL_PATH = str(_arg("dll", ""))
SETTINGS_FILE = os.path.join(os.getcwd(), "labjack_settings.json")

# Kanalbelegung aus Cavity-Control/ADCExtensions.cs
SIGNALS = {
    "backscattering": 49,
    "xPlus": 50, "xMinus": 51, "yPlus": 52, "yMinus": 53,
    "zPlus": 54, "zMinus": 55, "phiPlus": 56, "phiMinus": 57,
    "cavVMinus": 58, "cavVPlus": 59, "cavHMinus": 60, "cavHPlus": 61,
    "backVMinus": 62, "backVPlus": 63, "backHMinus": 64, "backHPlus": 65,
}
TRAPPED_SAMPLES = 100          # Cavity-Control: max(Backscattering der letzten 100 Werte) > 0.1 V
TRAPPED_THRESHOLD_V = 0.1

# LabJackUD.h
LJ_dtU6 = 6
LJ_ctUSB = 1
LJ_ioGET_AIN = 10

state = {
    "connected": False,
    "error": None,
    "address": ADDRESS,
    "rate": 0.0,                      # gemessene Updaterate [Hz]
    "values": {k: None for k in SIGNALS},   # Volt
    "channels": dict(SIGNALS),
    "sensitivity": 0,                 # 0: 10 V, 1: 1 V, 2: 0.1 V
    "particleTrapped": None,          # None = noch zu wenig Werte
}

_lock = threading.RLock()
_ud = None
_handle = None
_enabled = True
_backscatter = deque(maxlen=TRAPPED_SAMPLES)


# ---------------- Einstellungen ----------------
def _load_settings():
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            s = json.load(f)
        state["sensitivity"] = int(s.get("sensitivity", 0)) % 3
    except Exception:
        pass


def _save_settings():
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump({"sensitivity": state["sensitivity"]}, f, indent=2)
    except Exception as e:
        print(f"LabJack: Einstellungen nicht gespeichert ({e})")


# ---------------- UD-Treiber ----------------
def _load_ud():
    global _ud
    if _ud is not None:
        return _ud
    candidates = [DLL_PATH] if DLL_PATH else []
    candidates += ["LabJackUD", "labjackud"]
    last = None
    for name in candidates:
        try:
            lib = ctypes.WinDLL(name)
            break
        except Exception as e:      # OSError, oder AttributeError ausserhalb von Windows
            last = e
    else:
        raise Exception(f"LabJackUD.dll nicht gefunden – UD-Treiber installiert? ({last})")
    lib.OpenLabJack.argtypes = [ctypes.c_long, ctypes.c_long, ctypes.c_char_p, ctypes.c_long,
                                ctypes.POINTER(ctypes.c_long)]
    lib.OpenLabJack.restype = ctypes.c_long
    lib.AddRequest.argtypes = [ctypes.c_long, ctypes.c_long, ctypes.c_long, ctypes.c_double,
                               ctypes.c_long, ctypes.c_double]
    lib.AddRequest.restype = ctypes.c_long
    lib.GoOne.argtypes = [ctypes.c_long]
    lib.GoOne.restype = ctypes.c_long
    lib.GetResult.argtypes = [ctypes.c_long, ctypes.c_long, ctypes.c_long, ctypes.POINTER(ctypes.c_double)]
    lib.GetResult.restype = ctypes.c_long
    lib.ErrorToString.argtypes = [ctypes.c_long, ctypes.c_char_p]
    lib.ErrorToString.restype = None
    _ud = lib
    return lib


def _err(code):
    buf = ctypes.create_string_buffer(256)
    try:
        _ud.ErrorToString(code, buf)
        text = buf.value.decode("ascii", "replace").strip()
    except Exception:
        text = ""
    return f"LabJack-Fehler {code}" + (f": {text}" if text else "")


def _open():
    global _handle
    lib = _load_ud()
    h = ctypes.c_long(0)
    code = lib.OpenLabJack(LJ_dtU6, LJ_ctUSB, ADDRESS.encode("ascii"), 1, ctypes.byref(h))
    if code > 0:
        raise Exception(_err(code))
    _handle = h.value
    _backscatter.clear()
    state["connected"] = True
    state["error"] = None
    print(f"LabJack: U6 verbunden (Handle {_handle})")


def _close():
    global _handle
    # UD hat kein Close pro Handle; das Geraet bleibt im Treiber offen und wird beim
    # naechsten OpenLabJack wiederverwendet.
    _handle = None
    state["connected"] = False
    state["values"] = {k: None for k in SIGNALS}
    state["particleTrapped"] = None


def _read_all():
    """Alle Signal-Kanaele in einem Durchgang (AddRequest... GoOne, wie Cavity-Control)."""
    lib, h = _ud, _handle
    for ch in SIGNALS.values():
        code = lib.AddRequest(h, LJ_ioGET_AIN, ch, 0.0, 0, 0.0)
        if code > 0:
            raise Exception(_err(code))
    code = lib.GoOne(h)
    if code > 0 and code >= 1000:          # >= 1000: Gruppenfehler (Verbindung weg o.ae.)
        raise Exception(_err(code))
    values = {}
    v = ctypes.c_double(0.0)
    for name, ch in SIGNALS.items():
        code = lib.GetResult(h, LJ_ioGET_AIN, ch, ctypes.byref(v))
        values[name] = float(v.value) if code <= 0 else None
    return values


def _update(values):
    state["values"] = values
    bs = values.get("backscattering")
    if bs is not None:
        _backscatter.append(bs)
    state["particleTrapped"] = (max(_backscatter) > TRAPPED_THRESHOLD_V
                                if len(_backscatter) >= TRAPPED_SAMPLES else None)


# ---------------- Actions ----------------
def connect():
    global _enabled
    _enabled = True
    with _lock:
        if _handle is None:
            _open()
    send_status_update()


def disconnect():
    global _enabled
    _enabled = False
    with _lock:
        _close()
    send_status_update()


def reconnect():
    with _lock:
        _close()
    connect()


def set_sensitivity(mode):
    state["sensitivity"] = int(round(float(mode))) % 3
    _save_settings()
    send_status_update()


def on_save_snapshot():
    """landet im Snapshot/Recording des Hauptgeraets"""
    out = {k: v for k, v in state["values"].items()}
    out["particleTrapped"] = state["particleTrapped"]
    return out


# ---------------- Hauptschleife ----------------
def main():
    period = 1.0 / max(RATE_HZ, 1.0)
    t_next = time.monotonic()
    t_last = None
    last_error = None
    while is_running:
        if not _enabled:
            time.sleep(0.2)
            t_next = time.monotonic()
            continue
        try:
            with _lock:
                if _handle is None:
                    _open()
                values = _read_all()
            _update(values)
            now = time.monotonic()
            if t_last is not None:
                state["rate"] = round(1.0 / max(now - t_last, 1e-3), 1)
            t_last = now
            last_error = None
            send_status_update()
            t_next = max(t_next + period, time.monotonic())
            time.sleep(max(0.0, t_next - time.monotonic()))
        except Exception as e:
            msg = str(e)
            if msg != last_error:
                print(f"LabJack: {msg}")
                last_error = msg
            with _lock:
                _close()
            state["error"] = msg
            send_status_update()
            time.sleep(2.0)                  # dann neuer Verbindungsversuch
            t_next = time.monotonic()


_load_settings()
