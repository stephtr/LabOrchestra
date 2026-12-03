"""
LeCroy-Oszilloskop (VICP, TCP 1861) als Server-Geraet: Traces speichern wie im alten Cavity-Control
(OscilloscopeControl): <Ordner>/<Nr> <Name>.npz (C1..C4 + t, float32) + .yaml (Metadaten) + .png.

Registrierung (DeviceManager.cs):
  RegisterDevice("lecroy", new PythonDevice("Devices/LeCroy.py", new { ip = "192.168.0.xx" }));
  (IP stand im alten Programm unter Settings -> Oscilloscope -> LeCroy)

Ordner darf {year} und {date} enthalten (Datum = jetzt - 4 h, damit Messungen nach Mitternacht
noch zum Vortag zaehlen). Dateiname "12 Cavity scan" -> naechster "13 Cavity scan"; ohne Nummer
wird "0 <Name>" gespeichert und auf "1 <Name>" weitergezaehlt.

Actions: connect, disconnect, reconnect, download, set_auto_download(bool),
         set_trigger_mode("single"|"normal"|"auto"|"stop"),
         set_save_path(text), set_filename(text), set_notes(text),
         set_channel(i, bool), set_description(i, text), set_save_as_npz(bool), set_fsr(GHz)
"""
import json
import os
import re
import socket
import struct
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Callable

import numpy as np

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


IP = str(_arg("ip", ""))
PORT = int(_arg("port", 1861))
LABJACK_ID = str(_arg("labjack", "labjack"))          # fuer Tweezer-Leistung in den Metadaten
PRESSURE_ID = str(_arg("pressure", "pressure"))       # fuer den Druck in den Metadaten (falls vorhanden)
SETTINGS_FILE = os.path.join(os.getcwd(), "lecroy_settings.json")
CHANNELS = ("C1", "C2", "C3", "C4")
POLL_S = 0.2                                           # INR?-Abfrage im Auto-Download

state = {
    "connected": False,
    "ip": IP,
    "model": "",
    "error": None,
    "busy": False,
    "step": "",
    "message": "",
    "messageError": False,
    "triggerMode": "",
    "autoDownload": False,
    "savePath": "",
    "filename": "",
    "notes": "",
    "saveAsNpz": True,
    "fsr": 0.0,
    "channels": [{"name": c, "enabled": True, "description": ""} for c in CHANNELS],
    "lastFile": "",
    "lastSaved": None,          # unix ms
    "downloads": 0,
}

_io = threading.RLock()        # ein Befehl nach dem anderen ueber die Socket-Verbindung
_dl = threading.Lock()         # ein Download nach dem anderen
_sock = None
_enabled = True


# ---------------- Einstellungen ----------------
_SETTINGS = ("savePath", "filename", "notes", "saveAsNpz", "fsr", "channels")


def _load_settings():
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            s = json.load(f)
        for k in _SETTINGS:
            if k in s:
                state[k] = s[k]
    except Exception:
        pass


def _save_settings():
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump({k: state[k] for k in _SETTINGS}, f, indent=2, ensure_ascii=False)
    except Exception as e:
        print(f"LeCroy: Einstellungen nicht gespeichert ({e})")


def _message(text, error=False):
    state["message"] = text
    state["messageError"] = error
    if error:
        print(f"LeCroy: {text}")


# ---------------- VICP ----------------
_OP_DATA, _OP_EOI = 0x80, 0x01


def _recv_exact(n):
    buf = bytearray()
    while len(buf) < n:
        chunk = _sock.recv(min(n - len(buf), 1 << 20))
        if not chunk:
            raise Exception("Verbindung vom Oszilloskop getrennt")
        buf += chunk
    return bytes(buf)


def _send(cmd):
    if _sock is None:
        raise Exception("Oszilloskop nicht verbunden")
    if not cmd.endswith("\n"):
        cmd += "\n"
    data = cmd.encode("ascii")
    _sock.sendall(struct.pack(">BBBBI", _OP_DATA | _OP_EOI, 1, 1, 0, len(data)) + data)


def _receive():
    out = bytearray()
    while True:
        op, version, _seq, _res, size = struct.unpack(">BBBBI", _recv_exact(8))
        if version != 1:
            raise Exception("Ungueltiger VICP-Header")
        out += _recv_exact(size)
        if op & _OP_EOI:
            return bytes(out)


def _ask(cmd):
    with _io:
        _send(cmd)
        return _receive().decode("ascii", "replace").strip()


def _open():
    global _sock
    if not IP:
        raise Exception("Keine IP-Adresse – beim RegisterDevice new { ip = \"...\" } angeben")
    s = socket.create_connection((IP, PORT), timeout=5)
    s.settimeout(15)
    _sock = s
    try:
        _send("COMM_HEADER OFF; COMM_FORMAT DEF9,WORD,BIN; COMM_ORDER LO")
        try:
            state["model"] = ",".join(_ask("*IDN?").split(",")[:2])
        except Exception:
            state["model"] = ""
        state["triggerMode"] = _trigger_mode()
    except Exception:
        _close()
        raise
    state["connected"] = True
    state["error"] = None
    print(f"LeCroy: verbunden mit {IP} {state['model']}")


def _close():
    global _sock
    if _sock is not None:
        try:
            _sock.close()
        except Exception:
            pass
    _sock = None
    state["connected"] = False


def _trigger_mode():
    m = _ask("TRIG_MODE?").upper()
    return {"NORM": "normal", "NORMAL": "normal", "AUTO": "auto",
            "SINGLE": "single", "STOP": "stop"}.get(m, m.lower())


# ---------------- Waveform (WAVEDESC, Template LECROY_2_3) ----------------
def _waveform(channel):
    """-> dict(data float32, t0, dt, vmin, vmax, trigger) oder None (Kanal leer/aus)"""
    with _io:
        _send(f"{channel}:WF? ALL")
        raw = _receive()
    k = raw.find(b"#", 0, 32)
    if k < 0:
        raise Exception(f"{channel}: unerwartete Antwort")
    ndig = int(raw[k + 1:k + 2])
    start = k + 2 + ndig
    block = int(raw[k + 2:start]) if ndig else len(raw) - start
    d = raw[start:start + block]
    if len(d) < 346 or d[:8] != b"WAVEDESC":
        raise Exception(f"{channel}: kein WAVEDESC in der Antwort")
    order = "<" if struct.unpack_from("<h", d, 34)[0] == 1 else ">"
    comm_type = struct.unpack_from(order + "h", d, 32)[0]          # 0 = BYTE, 1 = WORD
    wave_desc, user_text, res_desc1, trigtime, ristime, res1, arr1 = struct.unpack_from(order + "7l", d, 36)
    count = struct.unpack_from(order + "l", d, 116)[0]
    gain, offset, vmax_raw, vmin_raw = struct.unpack_from(order + "4f", d, 156)
    dt = struct.unpack_from(order + "f", d, 176)[0]
    t0 = struct.unpack_from(order + "d", d, 180)[0]
    sec, minute, hour, day, month, year = struct.unpack_from(order + "dBBBBh", d, 296)
    if count <= 0 or arr1 <= 0:
        return None
    pos = wave_desc + user_text + trigtime + ristime + res1
    dtype = np.dtype(order + ("i2" if comm_type == 1 else "i1"))
    n = min(count, arr1 // dtype.itemsize)
    data = np.frombuffer(d, dtype=dtype, count=n, offset=pos).astype(np.float32) * np.float32(gain) - np.float32(offset)
    try:
        trig = datetime(year, month, day, hour, minute, int(sec), int(round((sec % 1) * 1e6)) % 1_000_000)
    except Exception:
        trig = None
    return {
        "data": data, "t0": float(t0), "dt": float(dt),
        "vmin": float(vmin_raw * gain - offset), "vmax": float(vmax_raw * gain - offset),
        "trigger": trig,
    }


# ---------------- Andere Geraete (Metadaten, best effort) ----------------
def _device_state(device_id):
    fn = globals().get("get_device_state")
    if fn is None:
        return None
    try:
        s = fn(device_id)
    except Exception:
        return None
    if isinstance(s, str):
        try:
            return json.loads(s)
        except Exception:
            return None
    return s


def _dig(obj, *path):
    for p in path:
        if obj is None:
            return None
        try:
            obj = obj[p]
        except Exception:
            obj = getattr(obj, str(p), None)
    return obj


def _number(x):
    try:
        v = float(x)
        return v if np.isfinite(v) else None
    except Exception:
        return None


def _pressure():
    s = _device_state(PRESSURE_ID)
    for path in (("pressures", 1), ("channels", 1, "pressure"), ("channels", 1, "value"), ("pressure",)):
        v = _number(_dig(s, *path))
        if v is not None:
            return v
    return None


# ---------------- Speichern ----------------
def _fmt(x):
    return repr(float(x))


def _fmt32(x):
    """Werte aus float32-Feldern ohne Rundungsrauschen (2e-09 statt 1.999999943e-09)"""
    return str(np.float32(x))


def _target_path():
    date = datetime.now() - timedelta(hours=4)          # nach Mitternacht noch Vortag
    return (state["savePath"].strip()
            .replace("{year}", date.strftime("%Y"))
            .replace("{date}", date.strftime("%Y-%m-%d")))


def _next_names():
    name = state["filename"]
    m = re.match(r"^(\d+) ", name)
    if m:
        num = m.group(1)
        return name, str(int(num) + 1) + name[len(num):]
    return "0 " + name, "1 " + name


def _yaml_text(text):
    return " ".join(str(text).replace("\r", " ").replace("\n", " ").replace("\t", " ").split())


def _metadata(traces):
    lines = ["experiment:"]
    p = _pressure()
    if p is not None:
        lines.append(f"  pressure (mbar): {_fmt(p)}")
    lj = _device_state(LABJACK_ID)
    tweezer_v = _number(_dig(lj, "values", "tweezer"))
    cal = _number(_dig(lj, "tweezerCalibration")) or 0.0
    if tweezer_v is not None:
        lines.append(f"  tweezer power (V): {_fmt(tweezer_v)}")
        if cal > 0:
            lines.append(f"  tweezer power calibration factor (W/V): {_fmt(cal)}")
            lines.append(f"  tweezer power (W): {_fmt(tweezer_v * cal)}")
    if float(state["fsr"] or 0) > 0:
        lines.append(f"  FSR (GHz): {_fmt(state['fsr'])}")
    lines.append("  traces:")
    for name, desc, wf in traces:
        n = len(wf["data"])
        trig = wf["trigger"].strftime("%m/%d/%Y %H:%M:%S") if wf["trigger"] else ""
        lines += [
            f"    - name: {name}",
            f"      description: {_yaml_text(desc)}",
            f"      t_min (s): {_fmt(wf['t0'])}",
            f"      t_max (s): {_fmt(wf['t0'] + (n - 1) * wf['dt'])}",
            f"      dt (s): {_fmt32(wf['dt'])}",
            f"      V_min (V): {_fmt32(wf['vmin'])}",
            f"      V_max (V): {_fmt32(wf['vmax'])}",
            f"      trigger time: {trig}",
        ]
    notes = state["notes"].strip()
    if notes:
        esc = notes.replace("\\", "\\\\").replace("\"", "\\\"").replace("\r", "").replace("\n", "\\n")
        lines.append(f"  notes: \"{esc}\"")
    return "\n".join(lines) + "\n"


_COLORS = {"C1": "tab:orange", "C2": "m", "C3": "c", "C4": "g"}


def _scale(span, units):
    for limit, factor, unit in units:
        if span < limit:
            return factor, unit
    return 1.0, units[-1][2]


def _plot(base, traces):
    """PNG wie plot-osci.py (eine y-Achse pro Kanal)"""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:
        return
    try:
        fig, ax = plt.subplots(figsize=(8, 4))
        axes = [ax] + [ax.twinx() for _ in traces[1:]]
        if len(traces) == 4:
            axes[0].spines["left"].set_position(("axes", -0.2))
            axes[3].spines["right"].set_position(("axes", 1.2))
            axes[1].yaxis.tick_left()
            axes[1].yaxis.set_label_position("left")
        elif len(traces) == 3:
            axes[2].spines["right"].set_position(("axes", 1.2))
        t_ext = max(max(abs(wf["t0"]), abs(wf["t0"] + (len(wf["data"]) - 1) * wf["dt"])) for _, _, wf in traces)
        tf, tu = _scale(t_ext, [(1e-6, 1e9, "ns"), (1e-3, 1e6, "µs"), (1, 1e3, "ms"), (np.inf, 1, "s")])
        for axis, (name, desc, wf) in zip(axes, traces):
            x = wf["data"]
            t = wf["t0"] + np.arange(len(x)) * wf["dt"]
            vmin, vmax = wf["vmin"], wf["vmax"]
            if vmin == 0 and vmax == 0:
                vmin, vmax = float(np.min(x)), float(np.max(x))
            vf, vu = _scale(max(abs(vmin), abs(vmax)), [(1e-6, 1e9, "nV"), (1e-3, 1e6, "µV"), (1, 1e3, "mV"), (np.inf, 1, "V")])
            color = _COLORS.get(name)
            step = max(1, len(x) // 200_000)                    # PNG braucht nicht jeden Punkt
            axis.plot(t[::step] * tf, x[::step] * vf, color=color, linewidth=0.5)
            axis.set_ylim(vmin * vf, vmax * vf)
            axis.set_ylabel(f"{_yaml_text(desc) or name} ({vu})", color=color)
            axis.tick_params(axis="y", colors=color)
        axes[0].set_xlabel(f"Time ({tu})")
        plt.title(os.path.basename(base))
        fig.tight_layout()
        fig.savefig(base + ".png", dpi=150, facecolor="w")
        plt.close(fig)
    except Exception as e:
        print(f"LeCroy: PNG nicht erstellt ({e})")


def _download():
    """Traces holen und speichern. -> Dateipfad (ohne Endung)"""
    path = _target_path()
    if not path:
        raise Exception("Erst einen Speicherordner angeben")
    os.makedirs(path, exist_ok=True)
    current, nxt = _next_names()
    base = os.path.join(path, current.strip())
    if os.path.exists(base + ".yaml"):
        raise Exception(f"Datei existiert schon: {base}.yaml")

    traces = []
    for ch in state["channels"]:
        if not ch.get("enabled"):
            continue
        state["step"] = f"Lade {ch['name']} …"
        send_status_update()
        wf = _waveform(ch["name"])
        if wf is not None:
            traces.append((ch["name"], ch.get("description", ""), wf))
    if not traces:
        raise Exception("Keine Daten (Kanaele aus oder leer)")

    state["step"] = "Speichere …"
    send_status_update()
    if state["saveAsNpz"]:
        first = traces[0][2]
        arrays = {name: wf["data"] for name, _, wf in traces}
        arrays["t"] = (first["t0"] + np.arange(len(first["data"])) * first["dt"]).astype(np.float32)
        with open(base + ".npz", "xb") as f:
            np.savez(f, **arrays)
    else:
        for name, _, wf in traces:
            t = wf["t0"] + np.arange(len(wf["data"])) * wf["dt"]
            with open(f"{base} {name}.dat", "x", encoding="ascii") as f:
                np.savetxt(f, np.column_stack([t, wf["data"]]), delimiter="\t", fmt="%.9g")
    with open(base + ".yaml", "w", encoding="utf-8") as f:
        f.write(_metadata(traces))

    state["filename"] = nxt
    _save_settings()
    threading.Thread(target=_plot, args=(base, traces), daemon=True).start()
    return base


def _run_download():
    if not _dl.acquire(blocking=False):
        raise Exception("Download laeuft schon")
    try:
        state["busy"] = True
        state["step"] = "Lade …"
        send_status_update()
        base = _download()
        state["lastFile"] = base
        state["lastSaved"] = int(time.time() * 1000)
        state["downloads"] += 1
        _message(f"Gespeichert: {os.path.basename(base)}")
        print(f"LeCroy: gespeichert {base}")
        return base
    finally:
        state["busy"] = False
        state["step"] = ""
        _dl.release()
        send_status_update()


# ---------------- Actions ----------------
def _as_bool(v):
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on", "ja")
    return bool(v)


def connect():
    global _enabled
    _enabled = True
    with _io:
        if _sock is None:
            _open()
    send_status_update()


def disconnect():
    global _enabled
    _enabled = False
    state["autoDownload"] = False
    with _io:
        _close()
    send_status_update()


def reconnect():
    with _io:
        _close()
    connect()


def download():
    try:
        _run_download()
    except Exception as e:                 # Meldung erscheint im Panel
        _message(str(e), error=True)
        send_status_update()


def set_auto_download(on):
    state["autoDownload"] = _as_bool(on)
    _message("Auto-Download an – speichert bei jedem neuen Trigger (nicht im Trigger-Modus Auto)"
             if state["autoDownload"] else "")
    send_status_update()


def set_trigger_mode(mode):
    m = str(mode).strip().upper()
    if m not in ("SINGLE", "NORMAL", "AUTO", "STOP"):
        raise Exception(f"Unbekannter Trigger-Modus {mode}")
    with _io:
        _send(f"TRIG_MODE {m}")
        state["triggerMode"] = _trigger_mode()
    send_status_update()


def set_save_path(path):
    state["savePath"] = str(path).strip()
    _save_settings()
    send_status_update()


def set_filename(name):
    state["filename"] = str(name)
    _save_settings()
    send_status_update()


def set_notes(text):
    state["notes"] = str(text)
    _save_settings()
    send_status_update()


def set_channel(index, enabled):
    state["channels"][int(index)]["enabled"] = _as_bool(enabled)
    _save_settings()
    send_status_update()


def set_description(index, text):
    state["channels"][int(index)]["description"] = str(text)
    _save_settings()
    send_status_update()


def set_save_as_npz(on):
    state["saveAsNpz"] = _as_bool(on)
    _save_settings()
    send_status_update()


def set_fsr(ghz):
    state["fsr"] = max(0.0, float(str(ghz).replace(",", ".")))
    _save_settings()
    send_status_update()


# ---------------- Hauptschleife ----------------
def main():
    last_error = None
    next_status = 0.0
    while is_running:
        if not _enabled:
            time.sleep(0.5)
            continue
        try:
            with _io:
                if _sock is None:
                    _open()
                    send_status_update()
            now = time.monotonic()
            if state["autoDownload"] and not state["busy"]:
                inr = int(float(_ask("INR?") or 0))          # Lesen loescht das Register
                if inr & 1:                                  # neues Signal
                    mode = _trigger_mode()
                    state["triggerMode"] = mode
                    if mode != "auto":
                        try:
                            _run_download()
                        except Exception as e:
                            state["autoDownload"] = False    # wie im alten Programm: bei Fehler aus
                            _message(f"Auto-Download gestoppt: {e}", error=True)
                            send_status_update()
                time.sleep(POLL_S)
            else:
                if now >= next_status:                       # Trigger-Modus ab und zu aktualisieren
                    next_status = now + 2.0
                    mode = _trigger_mode()
                    if mode != state["triggerMode"]:
                        state["triggerMode"] = mode
                        send_status_update()
                time.sleep(0.25)
            last_error = None
        except Exception as e:
            msg = str(e)
            if msg != last_error:
                print(f"LeCroy: {msg}")
                last_error = msg
            with _io:
                _close()
            state["error"] = msg
            send_status_update()
            time.sleep(5.0)
    with _io:
        _close()


_load_settings()
