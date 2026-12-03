"""LabOrchestra device `sense`: polls the Sense server (Cloudflare worker) and provides the
sensor values + 24 h history for the Sense page. The API key stays on the lab server.

Configuration via environment or .env / .env.local in the server folder:
  SENSE_URL     e.g. https://univie-sense.<account>.workers.dev
  SENSE_API_KEY bearer token
  SENSE_NAMEN   optional, "id-or-server-name:Display name,..." – these sensors are shown as
                big cards (in this order), all others in the small row below
"""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Callable, Any

try:
    import httpx                                   # same client as Laborratte (gets through the Cloudflare worker)
except ImportError:
    httpx = None

argv: Any
is_running: bool
send_status_update: Callable[[], None]

POLL_SECONDS = 60          # the sensors upload once per minute
HISTORY_SECONDS = 24 * 3600
HTTP_TIMEOUT = 20

state = {"ok": False, "error": None, "lastPoll": None, "sensors": []}

_poll_lock = threading.Lock()
_history = {}              # id -> list of [ms, value], oldest first
_meta = {}                 # id -> {"name": ..., "unit": ...}
_last_ts = None            # newest timestamp (s) seen, for incremental requests


def _load_env():
    """.env.local > .env (server folder) > environment variables – same order as the PowerShell test."""
    values = {}
    for folder in (os.getcwd(), os.path.dirname(os.getcwd())):
        for filename in (".env", ".env.local"):
            path = os.path.join(folder, filename)
            if not os.path.isfile(path):
                continue
            with open(path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, value = line.split("=", 1)
                    values[key.strip()] = value.strip().strip('"').strip("'")
        if values:
            break
    for key in ("SENSE_URL", "SENSE_API_KEY", "SENSE_NAMEN"):
        if not values.get(key) and os.environ.get(key):
            values[key] = os.environ[key]
    return values


def _clean_url(raw):
    """Like Laborratte: tolerates comments, quotes, <…|…>/[…](…) links and a trailing /api path."""
    raw = (raw or "").split(" #")[0].strip()
    m = re.search(r"https?://[^\s<>()\[\]|\"']+", raw)
    url = m.group(0) if m else (f"https://{raw.strip(chr(34) + chr(39) + '<>[]() ')}" if raw else "")
    return re.split(r"/api(?:/|$)", url)[0].rstrip("/")


_env = _load_env()
SENSE_URL = _clean_url(_env.get("SENSE_URL", ""))
SENSE_API_KEY = _env.get("SENSE_API_KEY", "")
if not SENSE_URL or not SENSE_API_KEY:
    raise Exception("Sense: SENSE_URL or SENSE_API_KEY missing (.env / .env.local in the server folder)")


def _parse_names(text):
    """'28ff…:Labordach, vacuum chamber:Kammerdruck' -> [('28ff…', 'Labordach'), ('vacuum chamber', 'Kammerdruck')]"""
    result = []
    for entry in (text or "").split(","):
        if ":" in entry:
            key, name = entry.split(":", 1)
            if key.strip() and name.strip():
                result.append((key.strip(), name.strip()))
    return result


NAMES = _parse_names(_env.get("SENSE_NAMEN", ""))


def _match(key, sensor_id, server_name):
    key_l = key.lower()
    if key_l in (sensor_id.lower(), (server_name or "").lower()):
        return True
    for ellipsis in ("…", "..."):
        if key.endswith(ellipsis):
            prefix = key[: -len(ellipsis)].lower()
            return sensor_id.lower().startswith(prefix)
    return False


def _classify(unit):
    """-> (kind, log scale)"""
    u = (unit or "").strip()
    if u in ("°C", "C", "degC", "K"):
        return "temperature", False
    if u == "mbar":
        return "pressure", True          # vacuum: log scale
    if u in ("hPa", "Pa", "bar"):
        return "pressure", False         # ambient pressure: linear
    if u == "%":
        return "humidity", False
    if u in ("Hz", "rpm"):
        return "frequency", False
    return "other", False


class SenseHttpError(Exception):
    def __init__(self, code, body):
        super().__init__(f"HTTP {code}")
        self.code, self.body = code, (body or "")[:300]


def _http_get(path):
    headers = {"Authorization": f"Bearer {SENSE_API_KEY}", "Accept": "application/json"}
    if httpx is not None:
        r = httpx.get(SENSE_URL + path, headers=headers, timeout=HTTP_TIMEOUT, follow_redirects=False)
        if r.status_code != 200:
            raise SenseHttpError(r.status_code, r.text)
        return r.json()
    # Cloudflare answers the default "Python-urllib/x.y" user agent with 403 (error 1010)
    req = urllib.request.Request(SENSE_URL + path, headers={**headers, "User-Agent": "LabOrchestra-Sense/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise SenseHttpError(e.code, e.read().decode("utf-8", "replace"))


def _http_error_text(e):
    body = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", e.body)).strip()
    if e.code in (401, 403) and re.search(r"1010|browser|cloudflare", body, re.I):
        return f"Sense-Server: Cloudflare blockt den Abruf (HTTP {e.code}: {body[:80]})"
    if e.code in (401, 403):
        return f"Sense-Server lehnt den API-Key ab (HTTP {e.code}) – SENSE_API_KEY prüfen"
    if 300 <= e.code < 400:
        return f"Sense-Server leitet weiter (HTTP {e.code}) – SENSE_URL zeigt vermutlich auf die Login-Seite"
    return f"Sense-Server: HTTP {e.code}" + (f" – {body[:120]}" if body else "")


def _build_sensors():
    """Builds the state list: SENSE_NAMEN sensors first (big cards), then the rest."""
    entries = []
    for sensor_id, meta in _meta.items():
        display_name, order = meta["name"], None
        for i, (key, name) in enumerate(NAMES):
            if _match(key, sensor_id, meta["name"]):
                display_name, order = name, i
                break
        kind, log = _classify(meta["unit"])
        history = _history.get(sensor_id, [])
        last = history[-1] if history else None
        entries.append((
            order if order is not None else len(NAMES) + len(entries),
            {
                "id": sensor_id,
                "name": display_name,
                "unit": meta["unit"],
                "kind": kind,
                "log": log,
                "primary": order is not None or not NAMES,
                "value": last[1] if last else None,
                "timestamp": last[0] if last else None,
                "history": history,
            },
        ))
    entries.sort(key=lambda e: e[0])
    return [e[1] for e in entries]


def poll():
    """Action (also called every minute): fetch new data from the Sense server."""
    global _last_ts
    if not _poll_lock.acquire(blocking=False):
        return  # a poll is already running
    try:
        requested_from = _last_ts + 1 if _last_ts else None
        data = _http_get(f"/api/data?from={requested_from}" if requested_from else "/api/data")
        # if the server ignored ?from=, it sent the full default range -> replace instead of append
        incremental = requested_from is not None and abs(int(data.get("from", 0)) - requested_from) <= 5
        cutoff_ms = (time.time() - HISTORY_SECONDS) * 1000

        for sensor in data.get("sensors", []):
            sensor_id = str(sensor.get("id"))
            _meta[sensor_id] = {"name": sensor.get("name") or sensor_id, "unit": sensor.get("unit") or ""}
            points = [
                [int(p[0] * 1000), float(p[1])]
                for p in sensor.get("points", [])
                if p is not None and len(p) >= 2 and p[1] is not None
            ]
            if incremental:
                history = _history.get(sensor_id, [])
                last_ms = history[-1][0] if history else -1
                history = history + [p for p in points if p[0] > last_ms]
            else:
                history = sorted(points)
            _history[sensor_id] = [p for p in history if p[0] >= cutoff_ms]
            if points:
                newest = max(p[0] for p in points) // 1000
                _last_ts = max(_last_ts or 0, newest)

        for sensor_id in list(_history):  # also trim sensors that got no new points
            _history[sensor_id] = [p for p in _history[sensor_id] if p[0] >= cutoff_ms]

        state["sensors"] = _build_sensors()
        state["ok"] = True
        state["error"] = None
    except SenseHttpError as e:
        state["ok"], state["error"] = False, _http_error_text(e)
    except Exception as e:
        state["ok"], state["error"] = False, f"Sense-Server nicht erreichbar ({e})"
    finally:
        state["lastPoll"] = int(time.time() * 1000)
        _poll_lock.release()
    send_status_update()


def on_save_snapshot():
    # snapshots only get the current values (not the 24 h history): lab conditions at measurement time
    return {s["name"]: {"value": s["value"], "unit": s["unit"]} for s in state["sensors"]}


def main():
    while is_running:
        poll()
        for _ in range(POLL_SECONDS * 2):
            if not is_running:
                break
            time.sleep(0.5)
