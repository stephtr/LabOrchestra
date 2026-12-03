"""
Baumer-Kamera (neoAPI) als Server-Geraet.

Streamt nur, solange im Panel ein Viewer offen ist (start_stream / stop_stream).
ROI per Maus im Browser (set_roi mit relativen Koordinaten, roi_reset = ganzes Bild),
Framerate einstellbar (set_fps), Video-Aufnahme als MJPG-AVI (start_video / stop_video),
Score-Schwelle fuer den gruenen Marker einstellbar (set_threshold).

Ruhiges Livebild:
  - Helligkeit/Kontrast aus robusten Groessen (Median, MAD) statt Perzentilen und zeitlich
    geglaettet (Zeitkonstante LEVEL_TAU_S, unabhaengig von der Framerate). Einzelne helle
    Pixel oder ein auftauchender Punkt veraendern die Skala nicht mehr.
  - Optional feste Grenzen (set_levels) und gleitender Mittelwert ueber Frames (set_average).
  - Gruener Marker erst, wenn die Schwelle in MARK_CONSEC Frames hintereinander an derselben
    Stelle ueberschritten wird (einzelne Rausch-Spikes springen nicht mehr durchs Bild);
    Punktsuche wie im Scan-Skript (lokaler Mittelwert, Rand ausgeschlossen).
  - Feste Bildtaktung; ROI-Wechsel ohne Race mit der Hauptschleife.

Actions: connect, disconnect, reconnect, start_stream, stop_stream,
         set_exposure(us), set_fps(fps), set_threshold(score),
         set_roi(x0,y0,x1,y1 relativ), roi_reset,
         set_average(n), set_levels(lo,hi), auto_levels,
         start_video, stop_video, save_png
"""
import base64
import math
import os
import threading
import time
from datetime import datetime
from typing import Callable

import cv2
import numpy as np
import neoapi

is_running: bool
send_status_update: Callable[[], None]

# argv wird vom Host nur injiziert, wenn beim RegisterDevice Argumente uebergeben wurden
argv = globals().get("argv", None)
CAM_SERIAL = getattr(argv, "serial", "") if argv is not None else ""   # "" = erste Kamera

PIXEL_FORMATS = ("Mono12", "Mono10", "Mono8")
VIEW_MAX_W = 900                  # Anzeige-Breite (Pixel) im Browser
JPEG_QUALITY = 75
AUTO_OFF_S = 300                  # Stream aus, wenn 5 min niemand schaut
BG_BOX, SPOT_BOX = 15, 3          # wie scan_baumer.py
OUTDIR = "camera_snapshots"
VIDEO_DIR = "camera_videos"
MIN_ROI_PX = 16
LEVEL_TAU_S = 2.0                 # Zeitkonstante der Auto-Helligkeit [s]
LEVEL_LO_SIG, LEVEL_HI_SIG = 3.0, 12.0   # Auto: schwarz = Median - 3 sigma, weiss >= Median + 12 sigma
MARK_CONSEC = 2                   # Marker erst nach so vielen Treffern in Folge ...
MARK_JITTER_PX = 3                # ... an (fast) derselben Stelle

state = {
    "connected": False,
    "streaming": False,
    "exposureUs": 10000,
    "saturation": 4095,
    "maxCount": 0,          # hellstes Rohpixel des letzten Frames
    "score": 0.0,           # Teilchen-Score des letzten Frames
    "scoreThreshold": 8.0,  # ab diesem Score (in Rausch-sigma) wird der gruene Kreis gezeichnet
    "fps": 0.0,             # gemessen
    "fpsLimit": 8,          # eingestellt
    "average": 1,           # gleitender Mittelwert ueber so viele Frames (1 = aus)
    "autoLevels": True,
    "levels": [0, 0],       # aktuelle Anzeige-Grenzen [schwarz, weiss] in Counts
    "roi": None,            # [y0, y1, x0, x1] in Sensor-Pixeln oder None
    "sensor": [0, 0],       # (Hoehe, Breite) des vollen Bilds
    "recording": False,
    "videoSeconds": 0.0,
    "videoFile": "",
    "frameId": 0,
    "frame": None,          # base64-JPEG oder None
    "model": "",
}

device_lock = threading.RLock()
video_lock = threading.RLock()
_cam = None
_timeout_ms = 2000
_last_viewer = 0.0
_writer = None
_writer_size = None
_video_t0 = 0.0

# Anzeige-Zustand: nur die Hauptschleife schreibt ihn; Actions setzen _reset_view
_reset_view = True
_avg = None               # gemittelter Frame (float32)
_lv = None                # geglaettete Grenzen [lo, hi]
_hits = 0                 # Treffer in Folge fuer den Marker
_hit_yx = None


# ---------------- Kamera ----------------
def _try(fn):
    try:
        fn()
    except Exception:
        pass


def _open():
    global _cam, _timeout_ms, _reset_view
    cam = neoapi.Cam()
    cam.Connect(CAM_SERIAL) if CAM_SERIAL else cam.Connect()
    if not cam.IsConnected():
        raise Exception("Baumer-Kamera nicht gefunden (Camera Explorer offen?)")
    f = cam.f
    for pf in PIXEL_FORMATS:
        try:
            f.PixelFormat.SetString(pf)
            break
        except Exception:
            continue
    _try(lambda: f.ExposureAuto.SetString("Off"))
    _try(lambda: f.GainAuto.SetString("Off"))
    _try(lambda: f.BalanceWhiteAuto.SetString("Off"))
    _try(lambda: f.Gain.Set(f.Gain.GetMin()))
    _try(lambda: f.Gamma.Set(1.0))
    _try(lambda: f.ExposureMode.SetString("Timed"))
    f.ExposureTime.Set(state["exposureUs"])
    _try(lambda: f.TriggerSelector.SetString("FrameStart"))
    f.TriggerMode.SetString("On")
    f.TriggerSource.SetString("Software")

    pf = f.PixelFormat.GetString()
    state["saturation"] = {"Mono12": 4095, "Mono10": 1023, "Mono8": 255}.get(pf, 4095)
    state["exposureUs"] = f.ExposureTime.Get()
    state["model"] = f.DeviceModelName.GetString() + " " + f.DeviceSerialNumber.GetString()
    _timeout_ms = int(state["exposureUs"] / 1000) + 2000
    _cam = cam
    _reset_view = True
    state["connected"] = True
    print(f"Baumer: {state['model']} {pf}")


def _close():
    global _cam
    _stop_writer()
    if _cam is not None:
        cam = _cam
        _try(lambda: cam.f.TriggerMode.SetString("Off"))
        _try(lambda: cam.Disconnect())
    _cam = None
    state["connected"] = False
    state["streaming"] = False
    state["frame"] = None


def _grab_full():
    _cam.f.TriggerSoftware.Execute()
    img = _cam.GetImage(_timeout_ms)
    if img.IsEmpty():
        raise Exception(f"Kein Bild innerhalb von {_timeout_ms} ms")
    a = np.asarray(img.GetNPArray())
    if a.ndim == 3:
        a = a[:, :, 0] if a.shape[2] == 1 else a[:, :, 1]
    state["sensor"] = [int(a.shape[0]), int(a.shape[1])]
    return a.astype(np.float32)


def _grab():
    img = _grab_full()
    roi = state["roi"]
    if roi is not None:
        y0, y1, x0, x1 = roi
        img = img[y0:y1, x0:x1]
    return img


# ---------------- Verarbeitung ----------------
def _robust(sample):
    med = float(np.median(sample))
    sigma = 1.4826 * float(np.median(np.abs(sample - med)))
    return med, max(sigma, 1e-3)


def _spot_score(img):
    """Wie scan_baumer.py: Bild minus lokaler Mittelwert, 3x3-Summe, Rand ausgeschlossen.
    -> (score in Rausch-sigma, (y, x))"""
    local = img - cv2.boxFilter(img, -1, (BG_BOX, BG_BOX), borderType=cv2.BORDER_REFLECT)
    s = cv2.boxFilter(local, -1, (SPOT_BOX, SPOT_BOX), normalize=False, borderType=cv2.BORDER_REFLECT)
    m = BG_BOX // 2 + SPOT_BOX
    if s.shape[0] > 2 * m + 8 and s.shape[1] > 2 * m + 8:
        inner, off = s[m:-m, m:-m], m
    else:
        inner, off = s, 0
    sample = inner[::4, ::4] if inner.size > 1_000_000 else inner
    med, sigma = _robust(sample)
    y, x = np.unravel_index(int(np.argmax(inner)), inner.shape)
    return (float(inner[y, x]) - med) / sigma, (int(y) + off, int(x) + off)


def _target_levels(img):
    """Robuste Anzeige-Grenzen: Untergrund ueber Median/MAD, Weiss mindestens Median + 12 sigma,
    hoeher nur wenn wirklich viel helles im Bild ist (Strahl o.ae.)."""
    sample = img[::2, ::2] if img.size > 250_000 else img
    med, sigma = _robust(sample)
    lo = med - LEVEL_LO_SIG * sigma
    hi = max(med + LEVEL_HI_SIG * sigma, float(np.percentile(sample, 99.9)))
    return lo, hi


def _update_levels(img, dt):
    global _lv
    if not state["autoLevels"]:
        _lv = [float(state["levels"][0]), float(state["levels"][1])]
        return
    lo, hi = _target_levels(img)
    if _lv is None:
        _lv = [lo, hi]
    else:
        a = 1.0 - math.exp(-max(dt, 0.0) / LEVEL_TAU_S)
        _lv = [_lv[0] + a * (lo - _lv[0]), _lv[1] + a * (hi - _lv[1])]
    state["levels"] = [int(round(_lv[0])), int(round(_lv[1]))]


def _render(img, raw_max_mask, mark=None):
    """-> BGR-Anzeigebild (fuer JPEG und Video)"""
    lo, hi = _lv
    v = np.sqrt(np.clip((img - lo) / max(hi - lo, 1e-6), 0, 1))
    out = cv2.cvtColor((255 * v).astype(np.uint8), cv2.COLOR_GRAY2BGR)
    out[raw_max_mask] = (0, 0, 255)                     # gesaettigte Pixel rot
    scale = min(1.0, VIEW_MAX_W / out.shape[1])
    if scale < 1.0:
        out = cv2.resize(out, (int(out.shape[1] * scale), int(out.shape[0] * scale)),
                         interpolation=cv2.INTER_AREA)
    if mark is not None:
        y, x = mark
        cv2.circle(out, (int(x * scale), int(y * scale)), 10, (0, 255, 0), 2)
    return out


def _encode(bgr):
    ok, buf = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
    if not ok:
        raise Exception("JPEG-Encoding fehlgeschlagen")
    return base64.b64encode(buf.tobytes()).decode("ascii")


# ---------------- Video ----------------
def _write_video(bgr):
    global _writer, _writer_size, _video_t0
    with video_lock:
        if not state["recording"]:
            return
        size = (bgr.shape[1], bgr.shape[0])
        if _writer is None or _writer_size != size:
            _stop_writer(keep_recording=True)
            os.makedirs(VIDEO_DIR, exist_ok=True)
            path = os.path.join(VIDEO_DIR, "baumer_{}.avi".format(datetime.now().strftime("%Y%m%d_%H%M%S")))
            _writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"MJPG"),
                                      float(state["fpsLimit"]), size)
            if not _writer.isOpened():
                _writer = None
                state["recording"] = False
                print("Baumer: VideoWriter konnte nicht geoeffnet werden")
                return
            _writer_size = size
            _video_t0 = time.monotonic()
            state["videoFile"] = path
            print(f"Baumer: Video -> {path}")
        _writer.write(bgr)
        state["videoSeconds"] = round(time.monotonic() - _video_t0, 1)


def _stop_writer(keep_recording=False):
    global _writer, _writer_size
    with video_lock:
        if _writer is not None:
            _writer.release()
            print(f"Baumer: Video gespeichert ({state['videoSeconds']:.1f} s): {state['videoFile']}")
        _writer = None
        _writer_size = None
        if not keep_recording:
            state["recording"] = False


def _request_reset():
    """Anzeige-Zustand (Mittelung, Grenzen, Marker) in der Hauptschleife neu starten."""
    global _reset_view
    _reset_view = True


# ---------------- Actions (vom Frontend aufrufbar) ----------------
def connect():
    with device_lock:
        if _cam is None:
            _open()
    send_status_update()


def disconnect():
    with device_lock:
        _close()
    send_status_update()


def reconnect():
    with device_lock:
        _close()
        _open()
    send_status_update()


def start_stream():
    """Panel geoeffnet: Stream an. Mehrfachaufruf = Keepalive."""
    global _last_viewer
    _last_viewer = time.monotonic()
    with device_lock:
        if _cam is None:
            _open()
    if not state["streaming"]:
        print(f"Baumer: Stream an ({datetime.now():%H:%M:%S})")
        _request_reset()
        state["streaming"] = True
        send_status_update()


def stop_stream():
    if state["streaming"]:
        # Steht das im Server-Log alle paar Sekunden, stoppt das Panel den Stream selbst
        print(f"Baumer: Stream aus ({datetime.now():%H:%M:%S})")
    _stop_writer()                 # Video endet mit dem Stream
    state["streaming"] = False
    state["frame"] = None
    send_status_update()


def set_exposure(exposure_us):
    global _timeout_ms
    with device_lock:
        if _cam is None:
            raise Exception("Kamera nicht verbunden")
        f = _cam.f
        exposure_us = min(max(float(exposure_us), f.ExposureTime.GetMin()), f.ExposureTime.GetMax())
        f.ExposureTime.Set(exposure_us)
        state["exposureUs"] = f.ExposureTime.Get()
        _timeout_ms = int(state["exposureUs"] / 1000) + 2000
    _request_reset()
    send_status_update()


def set_fps(fps):
    state["fpsLimit"] = min(25, max(1, int(round(float(fps)))))
    send_status_update()


def set_threshold(value):
    """Score-Schwelle fuer den gruenen Kreis (Rausch-sigma, leeres Bild ~4-5)."""
    state["scoreThreshold"] = max(0.0, float(value))
    send_status_update()


def set_average(n):
    """Gleitender Mittelwert ueber n Frames (1 = aus). Rauschen sinkt ~ 1/sqrt(n)."""
    state["average"] = min(32, max(1, int(round(float(n)))))
    _request_reset()
    send_status_update()


def set_levels(lo, hi):
    """Feste Anzeige-Grenzen in Counts (schwarz, weiss)."""
    lo, hi = float(lo), float(hi)
    if hi <= lo:
        raise Exception("weiss muss groesser als schwarz sein")
    state["levels"] = [int(round(lo)), int(round(hi))]
    state["autoLevels"] = False
    send_status_update()


def auto_levels():
    state["autoLevels"] = True
    _request_reset()
    send_status_update()


def set_roi(x0, y0, x1, y1):
    """Relative Koordinaten (0..1) bezogen auf das AKTUELL angezeigte Bild.
    So kann man auch innerhalb eines ROI weiter hineinzoomen."""
    h, w = state["sensor"]
    if h == 0:
        raise Exception("Noch kein Bild - ROI nicht moeglich")
    x0, y0, x1, y1 = float(x0), float(y0), float(x1), float(y1)
    cur = state["roi"] or [0, h, 0, w]
    cy0, cy1, cx0, cx1 = cur
    ch, cw = cy1 - cy0, cx1 - cx0
    nx0 = cx0 + int(min(x0, x1) * cw)
    nx1 = cx0 + int(max(x0, x1) * cw)
    ny0 = cy0 + int(min(y0, y1) * ch)
    ny1 = cy0 + int(max(y0, y1) * ch)
    if nx1 - nx0 < MIN_ROI_PX or ny1 - ny0 < MIN_ROI_PX:
        raise Exception(f"ROI zu klein (min. {MIN_ROI_PX} px)")
    _stop_writer()                 # Bildgroesse aendert sich -> Video beenden
    state["roi"] = [ny0, ny1, nx0, nx1]
    _request_reset()
    send_status_update()
    print(f"Baumer: ROI {state['roi']}")


def roi_reset():
    _stop_writer()
    state["roi"] = None
    _request_reset()
    send_status_update()


def start_video():
    if not state["streaming"]:
        raise Exception("Erst Stream starten (Panel oeffnen)")
    state["videoSeconds"] = 0.0
    state["recording"] = True
    send_status_update()


def stop_video():
    _stop_writer()
    send_status_update()


def save_png():
    """aktuelles Rohbild (ROI, 16 bit) als PNG speichern"""
    with device_lock:
        if _cam is None:
            raise Exception("Kamera nicht verbunden")
        img = _grab()
    os.makedirs(OUTDIR, exist_ok=True)
    path = os.path.join(OUTDIR, "baumer_{}.png".format(datetime.now().strftime("%Y%m%d_%H%M%S")))
    cv2.imwrite(path, np.clip(np.rint(img), 0, 65535).astype(np.uint16))
    print(f"Baumer: gespeichert {path}")


# ---------------- Hauptschleife ----------------
def _process(img, dt):
    """Ein Frame: Mittelung, Grenzen, Score, Marker -> BGR-Bild"""
    global _avg, _lv, _hits, _hit_yx, _reset_view
    if _reset_view or _avg is None or _avg.shape != img.shape:
        _reset_view = False
        _avg, _lv, _hits, _hit_yx = None, None, 0, None
    n = state["average"]
    _avg = img if (_avg is None or n <= 1) else _avg + (img - _avg) / n
    _update_levels(_avg, dt)
    score, yx = _spot_score(_avg)
    if score > state["scoreThreshold"]:
        same = _hit_yx is not None and max(abs(yx[0] - _hit_yx[0]), abs(yx[1] - _hit_yx[1])) <= MARK_JITTER_PX
        _hits = _hits + 1 if same else 1
        _hit_yx = yx
    else:
        _hits, _hit_yx = 0, None
    bgr = _render(_avg, img >= state["saturation"], mark=yx if _hits >= MARK_CONSEC else None)
    state["score"] = round(score, 1)
    state["maxCount"] = int(img.max())
    return bgr


def main():
    last_error = None
    t_last = time.monotonic()
    t_next = t_last
    while is_running:
        if not state["streaming"] or _cam is None:
            time.sleep(0.2)
            t_next = time.monotonic()
            continue
        if AUTO_OFF_S and time.monotonic() - _last_viewer > AUTO_OFF_S:
            print("Baumer: Stream auto-off (kein Viewer)")
            stop_stream()
            continue
        try:
            with device_lock:
                if _cam is None:
                    continue
                img = _grab()
            now = time.monotonic()
            bgr = _process(img, now - t_last)
            _write_video(bgr)
            state["frame"] = _encode(bgr)
            state["frameId"] += 1
            state["fps"] = round(1.0 / max(now - t_last, 1e-3), 1)
            t_last = now
            send_status_update()
            last_error = None
            # feste Taktung: naechster Frame relativ zum Plan, nicht zum Ende dieses Frames
            t_next = max(t_next + 1.0 / state["fpsLimit"], time.monotonic())
            time.sleep(max(0.0, t_next - time.monotonic()))
        except Exception as e:
            if str(e) != last_error:
                print(f"Baumer: {e}")
                last_error = str(e)
            time.sleep(1)
            t_next = time.monotonic()
    with device_lock:
        _close()


# Beim Serverstart verbinden (Fehler nicht fatal, Connect spaeter ueber das Panel)
try:
    _open()
except Exception as e:
    print(f"Baumer: nicht verbunden beim Start ({e})")
