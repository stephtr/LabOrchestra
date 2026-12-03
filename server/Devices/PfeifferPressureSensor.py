import time
from collections import deque

import serial

argv: any
is_running: bool
get_device_state: callable
send_status_update: callable

# summary: fertiger Text für "bot status druck" – die Slack-Fernsteuerung im Turboskript postet ihn
#          (get_device_state("pressure")["summary"]); dieses Skript lauscht selbst nicht auf Slack.
state = {"channels": [], "timestamp": None, "summary": ""}

ser: serial.Serial = None
# Pfeiffer-Statuscodes 0–6. Vorher nur 0–3: ein ausgeschalteter Sensor (4) gab IndexError und beendete main().
sensorStates = ["ok", "underrange", "overrange", "error", "sensor off", "no sensor", "identification error"]

# Optionaler Geräteparameter channel_names, z. B. "Vorvakuum,Kammer" (sonst "Kanal 0, 1, …")
_history = deque(maxlen=150)  # (t, channels) etwa 1/min – für den Vergleich "vor 1 h"


def send(command):
    ser.reset_input_buffer()
    ser.write((command + "\r\n").encode())
    result = ser.readline().strip().decode()
    if result != "\x06":
        if result == "\x15":
            error = request(None)
            raise Exception(f"Unexpected response: {error}")
        else:
            raise Exception(f"Unexpected response: {result}")
    time.sleep(0.05)


def request(command) -> str:
    if command is not None:
        send(command)
    ser.write(b"\x05")
    return ser.readline().strip().decode()


def parse_line(line: str):
    """'0,3.0000E-08,0,1.2000E-03' → Kanalliste; None bei leerer/unvollständiger Zeile."""
    data = line.strip().split(",")
    if len(data) < 2 or len(data) % 2:
        return None
    channels = []
    try:
        for s, p in zip(data[::2], data[1::2]):
            status = int(s)
            channels.append({
                "pressure": float(p) if status == 0 else 0,
                "status": sensorStates[status] if 0 <= status < len(sensorStates) else f"unknown ({status})",
            })
    except ValueError:
        return None
    return channels


def _fmt(channel) -> str:
    if channel["status"] == "ok":
        return f"{channel['pressure']:.1e}".replace("e-0", "e-").replace("e+0", "e") + " mbar"
    return "unter Messbereich" if channel["status"] == "underrange" else channel["status"]


def _channel_names(n):
    names = [s.strip() for s in str(getattr(argv, "channel_names", "")).split(",") if s.strip()]
    return [names[i] if i < len(names) else f"Kanal {i}" for i in range(n)]


def summary_text(channels, now) -> str:
    # Vergleichswert: jüngster Punkt, der ≥ 1 h alt ist; sonst der älteste, wenn ≥ 30 min alt
    ref = next((h for h in reversed(_history) if now - h[0] >= 3600), None)
    if ref is None and _history and now - _history[0][0] >= 1800:
        ref = _history[0]
    lines = ["*Druck*"]
    for i, (name, ch) in enumerate(zip(_channel_names(len(channels)), channels)):
        line = f"{name}: {_fmt(ch)}"
        if ref and i < len(ref[1]) and ch["status"] == "ok" and ref[1][i]["status"] == "ok":
            line += f"  (vor {(now - ref[0]) / 60:.0f} min: {_fmt(ref[1][i])})"
        lines.append(line)
    return "\n".join(lines)


if not hasattr(argv, "port"):
    raise Exception("Missing 'port' in pressure sensor device parameters")
ser = serial.Serial(
    argv.port, 9600, 8, serial.PARITY_NONE, serial.STOPBITS_ONE, timeout=5
)

# Sometimes, the sensor is already sending data when trying to connect.
# With some bad luck, the reset response is then delayed.
# In this case, just try again.
for i in range(3):
    try:
        request("RES")
        pressureUnit = int(request("UNI"))
        if pressureUnit != 0 and pressureUnit != 4:  # mbar & hPa
            raise Exception("Unsupported pressure unit")
        send("COM,1")
        break
    except:
        continue
else:
    raise Exception("Couldn't initialize the pressure sensor.")


def main():
    while is_running:
        line = ser.readline().decode(errors="replace")
        channels = parse_line(line)
        if channels is None:
            continue  # Timeout oder halbe Zeile (z. B. direkt nach dem Verbinden) – nicht abstürzen
        now = time.time()
        if not _history or now - _history[-1][0] >= 60:
            _history.append((now, channels))
        state["channels"] = channels
        state["timestamp"] = now  # Laborratte und Turbo-Fernsteuerung erkennen daran hängende Daten
        state["summary"] = summary_text(channels, now)
        send_status_update()


def on_save_snapshot():
    return [channel["pressure"] if channel["status"] == "ok" else "-" for channel in state["channels"]]
