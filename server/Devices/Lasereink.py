"""
Laser-Status auf dem E-Ink-Display an der Tuer (Feather RP2040 ThinkInk am USB dieses Rechners).

Liest den Stand, den LaserStatus.py jeden Takt in ZUSTAND_DATEI schreibt, und schickt ihn als eine JSON-Zeile
ueber den USB-Datenport ans Board. Das Board zeichnet nur neu, wenn sich ein Zustand aendert.
LaserStatus.py bleibt unveraendert. Faellt dieses Skript oder das Board aus, laufen Slack und Webseite weiter.

  Stand in ZUSTAND_DATEI aelter als VERALTET_S          -> Display: "LASERSTATUS NOT UPDATING"
  Board bekommt KEINE_DATEN_S (code.py) lang nichts     -> Display: "NO DATA FROM LAB PC"

Port: EINK_COM = None sucht das Board selbst (Adafruit-USB, antwortet auf "?" mit "LASEREINK").
      Die Konsole des Boards (REPL) wird nur gefragt, wenn es keinen eigenen Datenport gibt (boot.py fehlt).

Einbau:    wie LaserStatus als Geraet im Laborserver (server\\Devices\\LaserEink.py), startet und stoppt mit ihm.
           Im Server-Ordner gilt dasselbe relative ZUSTAND_DATEI wie bei LaserStatus.
Von Hand:  python LaserEink.py              Schleife bis Strg+C
           python LaserEink.py --ports      zeigt die seriellen Ports (welcher ist das Board?)
           python LaserEink.py --einmal     zeigt nur, was gesendet wuerde
           python LaserEink.py --test       schickt einmal einen Beispielstand mit allen Zustaenden (ohne LaserStatus)
           Von Hand gestartet: ZUSTAND_DATEI als absoluten Pfad eintragen, wenn das Skript woanders liegt.
Pakete:    pyserial (im Python, das dieses Skript ausfuehrt)
"""
import argparse
import json
import os
import time
import unicodedata
from datetime import datetime
from pathlib import Path

# Vom Laborserver gesetzt (wie bei particleName); von Hand gestartet gibt es sie nicht.
argv: any
is_running: bool

state = {"port": None, "gesendet": ""}    # sichtbar ueber experiment["laserEink"].get_state()


def get_settings():
    return state


def load_settings(settings):
    pass                                  # nichts zu laden

# ---------------- Einstellungen ----------------
ZUSTAND_DATEI = "laser_status.json"       # dieselbe Datei wie ZUSTAND_DATEI in LaserStatus.py
EINK_COM = None                           # z.B. "COM14"; None = Board selbst suchen
BAUD = 115200                             # bei USB egal
TAKT_S = 1                                # so oft pruefen, ob LaserStatus die Datei neu geschrieben hat (nur Zeitstempel)
NEU_VERBINDEN_S = 10                      # Board nicht gefunden: so oft neu suchen
SENDEN_SPAETESTENS_S = 60                 # ohne Aenderung so oft trotzdem senden (Lebenszeichen fuers Board)
VERALTET_S = 3 * 60                       # Stand in der Datei aelter: LaserStatus laeuft vermutlich nicht mehr
ADAFRUIT_VID = 0x239A
KENNUNG = "LASEREINK"
ANTWORT_TIMEOUT_S = 3


def log(text):
    print(f"{datetime.now():%H:%M:%S} {text}")


def _laeuft():
    return globals().get("is_running", True)   # von Hand gestartet: bis Strg+C


# ---------------- Stand lesen ----------------
def _mtime():
    try:
        return os.stat(ZUSTAND_DATEI).st_mtime_ns
    except OSError:
        return None


def zustand_laden():
    """Inhalt von ZUSTAND_DATEI, {} wenn es sie nicht gibt, None wenn sie gerade nicht lesbar ist."""
    pfad = Path(ZUSTAND_DATEI)
    if not pfad.exists():
        return {}
    try:
        return json.loads(pfad.read_text(encoding="utf-8"))
    except (OSError, ValueError):         # LaserStatus ersetzt die Datei gerade: naechster Takt
        return None


def ascii_text(text):
    """Die Schrift auf dem Board kann nur ASCII: Umlaute ohne Punkte, Rest weg."""
    text = str(text).replace("µ", "u").replace("μ", "u")      # µ -> u (uW, um)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return " ".join(text.split())


def nachricht_bauen(zustand, jetzt=None):
    jetzt = jetzt or datetime.now()
    laser = [{"name": ascii_text(x.get("name", "")).strip(),
              "zustand": str(x.get("zustand", "unbekannt")),
              "grund": ascii_text(x.get("grund", ""))} for x in zustand.get("laser") or []]
    stand = str(zustand.get("stand", ""))
    try:
        alter = (jetzt - datetime.strptime(stand, "%Y-%m-%d %H:%M:%S")).total_seconds()
    except ValueError:
        alter = None
    return {"laser": laser, "stand": stand, "veraltet": alter is None or alter > VERALTET_S,
            "jetzt": jetzt.strftime("%Y-%m-%d %H:%M:%S")}


def beispiel():
    """Ein Stand mit allen Zustaenden, fuer --test."""
    jetzt = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return {"stand": jetzt, "laser": [
        {"name": "NKTn: 1550 nm D LB4", "zustand": "an", "grund": "per LIAD.py"},
        {"name": "NKTo: 1550 nm D LB4", "zustand": "aus", "grund": "emission read"},
        {"name": "InnoLas: 532 nm + 1064 nm D LB3 R LB6", "zustand": "unbekannt", "grund": "SpitlightGUI.exe not running"},
        {"name": "InnoLas 2: 532 nm + 1064 nm D LB3 R LB6", "zustand": "weg", "grund": "no ping reply, 192.168.12.223"},
        {"name": "Verdi: 532 nm D LB6", "zustand": "fehler", "grund": "0.00 W, shutter closed"},
    ]}


# ---------------- Board finden und verbinden ----------------
def _schnittstelle(p):
    """USB-Interface-Nummer aus location ("1-2:x.2" -> 2), sonst None."""
    loc = p.location or ""
    if ":" in loc:
        ende = loc.rsplit(".", 1)[-1]
        if ende.isdigit():
            return int(ende)
    return None


def _ist_daten(p):
    return "data" in (getattr(p, "interface", None) or "").lower() or (_schnittstelle(p) or 0) > 0


def _ist_konsole(p):
    return not _ist_daten(p) and _schnittstelle(p) == 0


def ports_zeigen():
    from serial.tools import list_ports
    for p in sorted(list_ports.comports(), key=lambda p: p.device):
        art = ""
        if p.vid == ADAFRUIT_VID:
            art = "  <- Adafruit, " + ("Datenport" if _ist_daten(p) else "Konsole" if _ist_konsole(p) else "?")
        print(f"{p.device:8} {p.vid or 0:04X}:{p.pid or 0:04X}  {p.location or '-':14} {p.description}{art}")


def _antwortet(com):
    import serial
    try:
        with serial.serial_for_url(com, BAUD, timeout=0.2, write_timeout=1) as s:
            s.reset_input_buffer()
            s.write(b"?\n")
            ende = time.time() + ANTWORT_TIMEOUT_S
            while time.time() < ende:
                if s.readline().decode("ascii", "replace").strip().startswith(KENNUNG):
                    return True
    except (serial.SerialException, OSError):
        pass
    return False


def board_finden():
    """COM-Port des Boards oder None."""
    if EINK_COM:
        return EINK_COM
    from serial.tools import list_ports
    adafruit = [p for p in list_ports.comports() if p.vid == ADAFRUIT_VID]
    kandidaten = [p for p in adafruit if not _ist_konsole(p)]
    if not kandidaten:
        # Nur die Konsole: boot.py fehlt. Fragen ist dann noetig, kann ein abgestuerztes code.py aber in die REPL holen.
        kandidaten = adafruit
    kandidaten.sort(key=lambda p: not _ist_daten(p))
    for p in kandidaten:
        if _antwortet(p.device):
            return p.device
    return None


def verbinden():
    import serial
    com = board_finden()
    if com is None:
        raise RuntimeError("E-ink board not found (USB plugged in? code.py running? see --ports)")
    s = serial.serial_for_url(com, BAUD, timeout=0.2, write_timeout=5)
    state["port"] = com
    log(f"LaserEink: board on {com}")
    return s


def senden(s, n):
    s.write((json.dumps(n, separators=(",", ":")) + "\n").encode("ascii"))
    s.reset_input_buffer()                # "OK" vom Board wird nicht gebraucht
    state["gesendet"] = n["jetzt"]


# ---------------- Schleife ----------------
def main():
    """Einstieg des Laborservers, von Hand ueber cli()."""
    try:
        import serial  # noqa: F401
    except ImportError:
        log("LaserEink: pyserial missing (pip install pyserial)")
        return
    log(f"LaserEink: running, watches {Path(ZUSTAND_DATEI).resolve()} every {TAKT_S} s")
    verbindung, zuletzt_inhalt, zuletzt_t, letzter_fehler = None, None, 0.0, None
    zuletzt_mtime, versuch_t = None, 0.0
    try:
        while _laeuft():
            try:
                if verbindung is None and time.time() - versuch_t >= NEU_VERBINDEN_S:
                    versuch_t = time.time()
                    verbindung = verbinden()
                    zuletzt_inhalt, zuletzt_mtime = None, None   # neues Board oder Neustart: sofort alles schicken
                mtime = _mtime()
                faellig = mtime != zuletzt_mtime or time.time() - zuletzt_t >= SENDEN_SPAETESTENS_S
                zustand = zustand_laden() if verbindung is not None and faellig else None
                if zustand is not None:
                    zuletzt_mtime = mtime
                    n = nachricht_bauen(zustand)
                    inhalt = json.dumps([n["laser"], n["veraltet"]])
                    if inhalt != zuletzt_inhalt or time.time() - zuletzt_t >= SENDEN_SPAETESTENS_S:
                        senden(verbindung, n)
                        if inhalt != zuletzt_inhalt:
                            log("LaserEink: " + "; ".join(f"{x['name']}: {x['zustand']}" for x in n["laser"])
                                + (" (stale)" if n["veraltet"] else ""))
                        zuletzt_inhalt, zuletzt_t = inhalt, time.time()
                letzter_fehler = None
            except Exception as e:                # Board ab, Port weg ...: in NEU_VERBINDEN_S neu suchen
                if verbindung is not None:
                    try:
                        verbindung.close()
                    except Exception:
                        pass
                    verbindung, state["port"] = None, None
                if repr(e) != letzter_fehler:     # gleichen Fehler nur einmal ausgeben
                    log(f"LaserEink: {e!r}")
                    letzter_fehler = repr(e)
            ende = time.time() + TAKT_S
            while time.time() < ende:             # Stopp des Servers innerhalb von 0.2 s
                if not _laeuft():
                    return
                time.sleep(0.2)
    finally:
        if verbindung is not None:
            verbindung.close()


def cli():
    ap = argparse.ArgumentParser(description="Laser-Status aufs E-Ink-Display an der Tuer (per USB)")
    ap.add_argument("--ports", action="store_true", help="serielle Ports anzeigen")
    ap.add_argument("--einmal", action="store_true", help="nur anzeigen, was gesendet wuerde")
    ap.add_argument("--test", action="store_true", help="einmal einen Beispielstand mit allen Zustaenden senden")
    args = ap.parse_args()
    if args.ports:
        ports_zeigen()
    elif args.einmal:
        zustand = zustand_laden()
        print(json.dumps(nachricht_bauen(zustand or {}), indent=1, ensure_ascii=False))
    elif args.test:
        s = verbinden()
        try:
            senden(s, nachricht_bauen(beispiel()))
            log("LaserEink: test status sent; the display redraws as soon as it may (MIN_ABSTAND_S in code.py)")
        finally:
            s.close()
    else:
        try:
            main()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__" and "is_running" not in globals():
    cli()
