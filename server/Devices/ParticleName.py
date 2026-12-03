import json
import os
import random
import re
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

from anthropic import Anthropic
from slack_sdk import WebClient

argv: any
is_running: bool
get_device_state: callable
send_status_update: callable

state = {"name": ""}

SETTINGS_PATH = Path("settings.json")       # gleiches CWD wie der C#-Server
NAMES_PATH = Path("particle_names.json")    # Namensregister
MODEL = getattr(argv, "model", "claude-sonnet-5-5")
# Ein neuer Name nur, wenn das Spektrum, das LIAD nach "Particle trapped" postet, ein Teilchen zeigt
LIAD_FANG = re.compile(r"^Particle trapped", re.I)
LIAD_WEITER = re.compile(r"^Continuing LIAD", re.I)    # Teilchen verworfen: nichts mehr pruefen
LIAD_ABFRAGE_S = 5                          # so oft den Kanal lesen
PLOT_FENSTER_S = 180                        # so lange nach "Particle trapped" gilt ein Bild im Kanal als das LIAD-Spektrum
PLOT_FRIST_S = 30                           # kommt kein Bild (z. B. fehlende Slack-Rechte), trotzdem pruefen
PRUEF_DAUER_S = 60                          # nur wenn das Oszi nicht lesbar oder die Pruefung unklar ist: so lange wiederholen
PRUEF_ABSTAND_S = 10
OSZI_TIMEOUT_S = 30
OSZI_BREITE_HZ = 1000e3                     # wie der LIAD-Plot
OSZI_SPUREN, OSZI_ABSTAND_S = 5, 0.6
CONTROL_PFAD = getattr(argv, "control_path", r"C:\Users\Cavity\Projekte\cavity-tools\Control")   # Ordner mit lib/
DEVICES_PFAD = Path("Devices")              # dort liegt laborratte_teilchen.py; Arbeitsordner ist der Server
REFERENZ_PATH = Path("laborratte_oszi_referenz.json")   # technische Linien, von der Laborratte gepflegt
DRUCK_KANAL, ABGEPUMPT_MBAR = 1, 1e-2
MAX_TOKENS = 1024                           # reichlich: Ist das Limit erschöpft, bevor Text kommt, bleibt die Antwort leer

# Nur Buchstaben, mindestens zwei Wörter; Bindestrich, Apostroph und Punkt innerhalb des Namens sind erlaubt
NAME_FORM = re.compile(r"[^\W\d_]+\.?(?:[ '’-][^\W\d_]+\.?)+")
ROEMISCH = re.compile(r"[IVXLCDM]{2,}\.?")
PLATZHALTER = {"nameless", "unnamed", "unknown", "particle", "nanoparticle", "untitled"}

# Ersatz, falls das Modell keinen brauchbaren Namen liefert
ERSATZ_VORNAMEN = ("Ada", "Albert", "Amelia", "Arthur", "Beatrice", "Bruno", "Celia", "Conrad", "Dorothy", "Edmund",
                   "Elsie", "Felix", "Greta", "Harold", "Ingrid", "Jasper", "Juliet", "Kenneth", "Lydia", "Marcus",
                   "Mabel", "Nigel", "Olive", "Oscar", "Penelope", "Quentin", "Rosalind", "Rupert", "Sylvia", "Theodore",
                   "Ursula", "Victor", "Winifred", "Walter", "Yvonne", "Zachary")
ERSATZ_NACHNAMEN = ("Ashworth", "Beamish", "Brightwell", "Coldwell", "Coherence", "Dipole", "Fairlight", "Finesse",
                    "Glimmer", "Holloway", "Lightfoot", "Lockwood", "Lumley", "Mirrorwell", "Moonbeam", "Nodewell",
                    "Phasewell", "Photonby", "Quill", "Rayleigh", "Scatterby", "Shimmer", "Silverton", "Stillwater",
                    "Sparkwell", "Tweezerton", "Vacuumby", "Wavelock", "Whitlock", "Zeeman")


def get_settings():
    return state


def load_settings(settings):
    global state
    state = settings


def _api_key() -> str:
    """Key aus den Geräteparametern, sonst aus Umgebung bzw. .env (wie Laborratte)."""
    key = getattr(argv, "anthropic_api_key", None) or os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        from decouple import Config, RepositoryEnv
        key = Config(RepositoryEnv(getattr(argv, "env_file", ".env")))("ANTHROPIC_API_KEY")
    return key


def _write_json_atomic(path: Path, data) -> None:
    """Atomar ersetzen (keine halben Dateien bei Absturz)."""
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def persist_name_to_settings(name: str) -> None:
    """Schreibt nur particleName.name, der Rest der settings.json bleibt erhalten."""
    data = {}
    if SETTINGS_PATH.exists():
        try:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError) as e:      # nie die Einstellungen der anderen Geraete ueberschreiben
            print(f"ParticleName: could not read settings.json, name not saved there: {e}")
            return
    data["particleName"] = {"name": name}
    _write_json_atomic(SETTINGS_PATH, data)


def load_used_names() -> list:
    try:
        with open(NAMES_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return [e for e in data if isinstance(e, dict) and e.get("name")] if isinstance(data, list) else []
    except FileNotFoundError:
        return []
    except (json.JSONDecodeError, OSError) as e:
        print(f"ParticleName: could not read {NAMES_PATH}: {e}")
        return []


def register_name(name: str) -> None:
    names = load_used_names()
    names.append({"name": name, "datum": datetime.now().isoformat(timespec="seconds")})
    _write_json_atomic(NAMES_PATH, names)


def _style(n_used: int) -> str:
    """Je mehr Namen vergeben sind, desto weniger muss es nach Quanten klingen."""
    if n_used < 15:
        return "a slight, clever quantum or physics twist (not just adding the word 'quantum')"
    if n_used < 40:
        return ("an optional light physics, optics or lab twist – quantum puns are no longer required; "
                "a charming, unusual but plausible name is perfect")
    return "any creative theme – physics references are optional, it just has to be distinct and memorable"


def name_ok(name: str) -> bool:
    """Ein echter Name: nur Buchstaben, keine Ziffern, keine römischen Zahlen, kein Platzhalter."""
    if not NAME_FORM.fullmatch(name):
        return False
    woerter = re.split(r"[ '’-]", name)
    return not any(ROEMISCH.fullmatch(w) or w.rstrip(".").lower() in PLATZHALTER for w in woerter)


def fallback_name(used_full: set, used_first: set) -> str:
    """Ohne Modell: bisher unbenutzter Vor- und Nachname, zur Not mit Doppelnamen. Kommt ohne Zahlen aus."""
    vor = random.sample(ERSATZ_VORNAMEN, len(ERSATZ_VORNAMEN))
    nach = random.sample(ERSATZ_NACHNAMEN, len(ERSATZ_NACHNAMEN))
    vor.sort(key=lambda v: v.lower() in used_first)   # unbenutzte Vornamen zuerst, sonst zufällig
    for v in vor:
        for n in nach:
            if f"{v} {n}".lower() not in used_full:
                return f"{v} {n}"
    for v in vor:
        for n in nach:
            for m in nach:
                if m != n and f"{v} {n}-{m}".lower() not in used_full:
                    return f"{v} {n}-{m}"
    raise RuntimeError("Alle Ersatznamen sind vergeben")


def generate_particle_name(ai: Anthropic) -> str:
    used = [e["name"] for e in load_used_names()]
    used_full = {u.lower() for u in used}
    used_first = {u.split()[0].lower() for u in used}
    system = (
        "You name a single solid nanoparticle that is trapped in a laser field and cooled in a quantum physics "
        f"experiment. Give it a first and a last name close to an ordinary female or male English name, with "
        f"{_style(len(used))}. Think out of the box and be really creative. The particle might become the hero "
        "if it remains stably trapped and we reveal its motional ground state. The name must clearly differ from "
        "all previously used names: no reused first names, no reused puns or word plays. Use letters only: never "
        "digits, numbers, Roman numerals or placeholders such as 'Nameless Particle'. Output just the full name."
    )
    # Alte Platzhalter nicht als Vorbild zeigen; für die Dublettenprüfung zählen sie weiter
    vorbilder = [u for u in used if name_ok(u)]
    prompt = "Previously used names:\n" + ("\n".join(vorbilder[-300:]) or "(none yet)") + "\n\nNew name:"
    abgelehnt = []
    for attempt in range(4):
        hinweis = f"\n\nAlready rejected, do not repeat: {', '.join(abgelehnt)}" if abgelehnt else ""
        response = ai.messages.create(model=MODEL, max_tokens=MAX_TOKENS, system=system,
                                      messages=[{"role": "user", "content": prompt + hinweis}])
        text = "".join(b.text for b in response.content if b.type == "text").strip()
        name = text.splitlines()[0].split(":")[-1].strip(" \"'.*") if text else ""
        if not name:
            print(f"ParticleName: empty answer, stop_reason={getattr(response, 'stop_reason', None)}")
            continue
        first_is_new = name.split()[0].lower() not in used_first
        if name_ok(name) and name.lower() not in used_full and (first_is_new or attempt == 3):
            return name
        abgelehnt.append(name)
    name = fallback_name(used_full, used_first)
    print(f"ParticleName: no usable name from the model (rejected: {abgelehnt}), using {name}")
    return name


def send_welcome_message(ai: Anthropic, name: str) -> None:
    try:
        if not hasattr(argv, "slack_token") or not hasattr(argv, "slack_channel"):
            print("ParticleName: Slack token or channel not provided.")
            return
        response = ai.messages.create(
            model=MODEL,
            max_tokens=MAX_TOKENS,
            messages=[{
                "role": "user",
                "content": f'Write a funny welcome message for a nanoparticle named "{name}", which is trapped in '
                           "a laser field and gonna be cooled and used in a quantum physics experiment. "
                           "It shouldn't be longer than 2 sentences. Output only the message.",
            }],
        )
        text = "".join(b.text for b in response.content if b.type == "text").strip()
        WebClient(token=argv.slack_token).chat_postMessage(channel=argv.slack_channel, text=text)
    except Exception as e:
        print(f"Error sending welcome message: {e}")


def new_particle(ai: Anthropic, welcome: bool) -> None:
    state["name"] = generate_particle_name(ai)
    register_name(state["name"])
    persist_name_to_settings(state["name"])
    send_status_update()
    if welcome:
        send_welcome_message(ai, state["name"])


def liad_meldungen(client, kanal, seit: float) -> tuple[list, float]:
    """Neue Nachrichten seit dem Zeitpunkt, aelteste zuerst, und der neue Zeitpunkt."""
    antwort = client.conversations_history(channel=kanal, oldest=f"{seit:.6f}", limit=50)
    neu = sorted((m for m in antwort.get("messages", []) if float(m.get("ts", 0)) > seit), key=lambda m: float(m["ts"]))
    return neu, float(neu[-1]["ts"]) if neu else seit


def hat_bild(meldung: dict) -> bool:
    return any(str(f.get("mimetype", "")).startswith("image/") for f in meldung.get("files") or [])


_oszi = {"ec": None, "laeuft": False}


def _spektrum_lesen(abgepumpt: bool) -> dict:
    """Wie get_trace() in LIAD.py und die Pruefung der Laborratte, nur lesend. Laeuft im eigenen Thread."""
    for pfad in (str(DEVICES_PFAD.resolve()), CONTROL_PFAD):
        if pfad not in sys.path:
            sys.path.insert(0, pfad)
    import laborratte_teilchen as T
    if _oszi["ec"] is None:
        from lib.ExperimentControl import ExperimentControl
        _oszi["ec"] = ExperimentControl()
    try:
        f_het = float(_oszi["ec"]["constants"].get_state()["heterodyneFrequency"])
        spuren = []
        for i in range(OSZI_SPUREN + 5):
            if i:
                time.sleep(OSZI_ABSTAND_S)
            s = T.spur(_oszi["ec"]["het"].oscilloscope_getFFT(0, f_het - OSZI_BREITE_HZ, f_het + OSZI_BREITE_HZ))
            if len(s[0]):
                spuren.append(s)
            if len(spuren) >= OSZI_SPUREN:
                break
    except Exception:
        _oszi["ec"] = None                        # beim naechsten Mal neu verbinden
        raise
    try:
        referenz = [float(x) for x in json.loads(REFERENZ_PATH.read_text(encoding="utf-8"))]
    except (OSError, ValueError, TypeError):
        referenz = []
    return T.spektrum_pruefen(spuren, f_het, referenz_hz=referenz, abgepumpt=abgepumpt)


def teilchen_im_spektrum() -> tuple[str, str]:
    """(signal/leer/unklar, Text). Das gepostete Bild enthaelt keine Daten, darum dieselbe Spur frisch vom Oszi: LIAD wartet
    in dem Moment auf stop/continue. Ein Haenger am Oszi haelt das Geraet nicht auf."""
    if _oszi["laeuft"]:
        return "unklar", "last scope read is still hanging"
    ergebnis = {}
    try:
        druck = get_device_state("pressure")["channels"][DRUCK_KANAL]["pressure"]
    except Exception:
        druck = None
    abgepumpt = bool(druck) and druck < ABGEPUMPT_MBAR   # wie in der Laborratte: abgepumpt entscheidet die z-Mode

    def lesen():
        _oszi["laeuft"] = True
        try:
            ergebnis["live"] = _spektrum_lesen(abgepumpt)
        except Exception as e:
            ergebnis["fehler"] = repr(e)
        finally:
            _oszi["laeuft"] = False

    t = threading.Thread(target=lesen, daemon=True)
    t.start()
    t.join(OSZI_TIMEOUT_S)
    if t.is_alive():
        return "unklar", f"no scope data after {OSZI_TIMEOUT_S} s"
    if "fehler" in ergebnis:
        return "unklar", f"scope not readable: {ergebnis['fehler']}"
    live = ergebnis["live"]
    if live.get("status") == "signal":
        lagen = ", ".join(f"{p['df_khz']:+.0f} kHz" for p in live["peaks"][:4])
        return "signal", f"peaks at {lagen}"
    return live.get("status", "unklar"), live.get("grund") or "no peak above threshold"


def main():
    ai = Anthropic(api_key=_api_key())
    try:
        if not state.get("name"):                 # ein Neustart ist kein neues Teilchen: letzten Namen weiterverwenden
            namen = load_used_names()
            if namen:
                state["name"] = namen[-1]["name"]
                persist_name_to_settings(state["name"])
                send_status_update()
                print(f"ParticleName: keeping last name from the register: {state['name']}")
        elif state["name"].lower() not in {e["name"].lower() for e in load_used_names()}:
            register_name(state["name"])          # Bestandsname ins Register nachtragen
    except Exception as e:
        print(f"ParticleName: start failed: {e!r}")

    kanal = getattr(argv, "liad_channel", None) or getattr(argv, "slack_channel", None)
    if not hasattr(argv, "slack_token") or not kanal:
        print("ParticleName: no slack_token or channel, cannot see LIAD, no new names")
        while is_running:
            time.sleep(1)
        return
    client = WebClient(token=argv.slack_token)
    seit = time.time()                            # Meldungen von vor dem Start zaehlen nicht: Ein Neustart gibt keinen Namen
    naechste_abfrage = naechste_pruefung = 0.0
    fang = 0.0                                    # Slack-Zeit des letzten "Particle trapped", bis sein Spektrum da ist
    plot_frist = pruefen_bis = None
    last_error = None
    print(f"ParticleName: waiting for the LIAD spectrum in {kanal}")
    while is_running:
        jetzt = time.time()
        try:
            if jetzt >= naechste_abfrage:
                naechste_abfrage = jetzt + LIAD_ABFRAGE_S
                meldungen, seit = liad_meldungen(client, kanal, seit)
                last_error = None                 # Kanal wieder lesbar
                for m in meldungen:
                    text, ts = (m.get("text") or "").strip(), float(m["ts"])
                    if LIAD_FANG.match(text):
                        fang, plot_frist = ts, jetzt + PLOT_FRIST_S
                    elif LIAD_WEITER.match(text):
                        fang, plot_frist, pruefen_bis = 0.0, None, None
                    if fang and ts - fang < PLOT_FENSTER_S and hat_bild(m):
                        fang, plot_frist = 0.0, None
                        pruefen_bis, naechste_pruefung = jetzt + PRUEF_DAUER_S, jetzt
                        print("ParticleName: LIAD posted a spectrum, checking it")
            if plot_frist is not None and jetzt >= plot_frist:
                fang, plot_frist = 0.0, None
                pruefen_bis, naechste_pruefung = jetzt + PRUEF_DAUER_S, jetzt
                print("ParticleName: 'Particle trapped' but no image visible in the channel, checking the spectrum anyway")
            if pruefen_bis is not None and jetzt >= naechste_pruefung:
                naechste_pruefung = jetzt + PRUEF_ABSTAND_S
                ergebnis, text = teilchen_im_spektrum()
                if ergebnis == "signal":
                    pruefen_bis = None            # vor dem Namen: Ein API-Fehler darf nicht zu zwei Namen fuehren
                    print(f"ParticleName: particle in the spectrum ({text})")
                    new_particle(ai, welcome=True)
                elif ergebnis == "leer" or jetzt >= pruefen_bis:
                    pruefen_bis = None
                    print(f"ParticleName: no particle in the LIAD spectrum ({text}), no new name")
        except Exception as e:
            if repr(e) != last_error:             # gleichen Fehler nur einmal ausgeben
                print(f"ParticleName: {e!r}")
                last_error = repr(e)
        time.sleep(1)
