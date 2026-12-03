"""
laborratte_hook.py – Starter der Laborratte: führt ein Laborskript unverändert aus und macht es sichtbar und
sauber stoppbar. So startet die Laborratte Skripte; von Hand geht es genauso (im Ordner des Skripts):
    python C:\\…\\Laborratte\\laborratte_hook.py LIAD.py [Argumente]
(Optional ginge auch „import laborratte_hook“ im Skript – nicht nötig, die Skripte bleiben unverändert.)

  • Status   <ORDNER>/<pid>.json – Skript, Start, ob es gerade auf einen Slack-Befehl wartet
  • Log      <ORDNER>/<skript>_<pid>.log – alle Ausgaben (zusätzlich zur Konsole), für Fehlersuche per Slack
  • Stoppen  legt die Laborratte <ORDNER>/<pid>.stop an, bekommt das Skript ein Strg+C (KeyboardInterrupt):
             finally- und with-Blöcke laufen – bei LIAD z. B. innolas.stoppump() (Pumplaser aus, Shutter zu)
ORDNER: Umgebungsvariable LABORRATTE_ORDNER, sonst ~/.laborratte (muss bei der Laborratte derselbe sein)
"""
from __future__ import annotations

import atexit
import json
import os
import signal
import sys
import threading
import time
from pathlib import Path

ORDNER = Path(os.environ.get("LABORRATTE_ORDNER") or (Path.home() / ".laborratte"))
# Steht der Hauptthread in einer dieser Funktionen, wartet das Skript auf einen Befehl (z. B. stop/continue)
WARTE_FUNKTIONEN = {f.strip() for f in os.environ.get("LABORRATTE_WARTEN", "wait_for_slack_message").split(",")
                    if f.strip()}
MAX_LOG_BYTES = 5_000_000

_zustand = {"pfad": "", "log": "", "start": time.time(), "stopp": 0.0}
_log_sperre = threading.Lock()
_log_datei = None


def _status_datei() -> Path:
    return ORDNER / f"{os.getpid()}.json"


def _stop_datei() -> Path:
    return ORDNER / f"{os.getpid()}.stop"


def _log_schreiben(text: str) -> None:
    global _log_datei
    if _log_datei is None or not text:
        return
    with _log_sperre:
        try:
            _log_datei.write(text)
            _log_datei.flush()
            if _log_datei.tell() > MAX_LOG_BYTES:            # einfach rotieren: alte Hälfte verwerfen
                pfad = Path(_zustand["log"])
                _log_datei.close()
                rest = pfad.read_bytes()[-MAX_LOG_BYTES // 2:]
                pfad.write_bytes(b"[... gekuerzt ...]\n" + rest)
                _log_datei = open(pfad, "a", encoding="utf-8", errors="replace")
        except Exception:
            pass


class _Tee:
    """Schreibt Ausgaben wie bisher in die Konsole und zusätzlich ins Log."""

    def __init__(self, strom):
        self._strom = strom

    def write(self, s):
        n = len(s)
        if self._strom is not None:
            try:
                n = self._strom.write(s)
            except Exception:
                pass
        _log_schreiben(s)
        return n

    def flush(self):
        if self._strom is not None:
            try:
                self._strom.flush()
            except Exception:
                pass

    def __getattr__(self, name):
        if self._strom is None:
            raise AttributeError(name)
        return getattr(self._strom, name)


def _wartet() -> bool:
    rahmen = sys._current_frames().get(threading.main_thread().ident)
    while rahmen is not None:
        if rahmen.f_code.co_name in WARTE_FUNKTIONEN:
            return True
        rahmen = rahmen.f_back
    return False


def _status_schreiben() -> None:
    daten = {"pid": os.getpid(), "skript": Path(_zustand["pfad"]).name, "pfad": _zustand["pfad"],
             "argv": sys.argv[1:], "cwd": os.getcwd(), "python": sys.executable, "start": _zustand["start"],
             "log": _zustand["log"], "wartet": _wartet(), "stopp": _zustand["stopp"], "stand": time.time()}
    ziel = _status_datei()
    tmp = ziel.with_suffix(".tmp")
    tmp.write_text(json.dumps(daten, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, ziel)


def _unterbrechen() -> None:
    """Wie Strg+C im Hauptthread – weckt auch ein laufendes time.sleep()."""
    if signal.getsignal(signal.SIGINT) in (signal.SIG_DFL, signal.SIG_IGN, None):
        import _thread
        _thread.interrupt_main()
    elif os.name == "nt":
        signal.raise_signal(signal.SIGINT)
    else:
        signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)


def _waechter() -> None:
    hauptthread = threading.main_thread()
    zuletzt = 0.0
    while hauptthread.is_alive():
        try:
            stop = _stop_datei()
            if stop.exists() and not _zustand["stopp"]:
                try:
                    grund = stop.read_text(encoding="utf-8").strip()
                except Exception:
                    grund = ""
                stop.unlink(missing_ok=True)
                _zustand["stopp"] = time.time()
                print(f"\n[Laborratte] Stopp angefordert{(' (' + grund + ')') if grund else ''} – beende sauber …",
                      flush=True)
                _unterbrechen()
                zuletzt = 0.0
            if time.time() - zuletzt >= 2:
                _status_schreiben()
                zuletzt = time.time()
        except Exception:
            pass
        time.sleep(0.5)


def _aufraeumen() -> None:
    for p in (_status_datei(), _stop_datei(), _status_datei().with_suffix(".tmp")):
        try:
            p.unlink(missing_ok=True)
        except Exception:
            pass
    if _zustand["log"]:
        _log_schreiben(f"\n[Laborratte] Skript beendet {time.strftime('%Y-%m-%d %H:%M:%S')}\n")


def _excepthook(typ, wert, tb, _alt=sys.excepthook):
    if issubclass(typ, KeyboardInterrupt) and _zustand["stopp"]:
        print("[Laborratte] Skript sauber gestoppt.", flush=True)
        return
    _alt(typ, wert, tb)


def aktivieren(skript_pfad: str | os.PathLike, log_pfad: str | None = None) -> None:
    """Einmal pro Prozess: Status, Log und Stopp-Überwachung einschalten."""
    global _log_datei
    if getattr(sys, "_laborratte_hook", False):
        return
    sys._laborratte_hook = True
    ORDNER.mkdir(parents=True, exist_ok=True)
    pfad = Path(skript_pfad).resolve() if skript_pfad else Path("unbekannt")
    _zustand["pfad"] = str(pfad)
    if log_pfad:                                       # von der Laborratte gestartet: Ausgabe geht schon ins Log
        _zustand["log"] = str(log_pfad)
    else:
        _zustand["log"] = str(ORDNER / f"{pfad.stem}_{time.strftime('%Y%m%d_%H%M%S')}_{os.getpid()}.log")
        try:
            _log_datei = open(_zustand["log"], "a", encoding="utf-8", errors="replace")
            _log_datei.write(f"[Laborratte] {pfad} gestartet {time.strftime('%Y-%m-%d %H:%M:%S')}, "
                             f"PID {os.getpid()}\n")
            sys.stdout, sys.stderr = _Tee(sys.stdout), _Tee(sys.stderr)
        except Exception:
            _log_datei = None
    sys.excepthook = _excepthook
    atexit.register(_aufraeumen)
    try:
        _status_schreiben()
    except Exception:
        pass
    threading.Thread(target=_waechter, name="laborratte_hook", daemon=True).start()


def _hauptskript() -> str:
    main = sys.modules.get("__main__")
    return getattr(main, "__file__", None) or (sys.argv[0] if sys.argv and sys.argv[0] else "")


def _als_starter() -> None:
    if len(sys.argv) < 2:
        print("Aufruf: python laborratte_hook.py SKRIPT.py [Argumente]")
        sys.exit(2)
    import runpy
    ziel = Path(sys.argv[1]).resolve()
    sys.argv = [str(ziel)] + sys.argv[2:]
    sys.path[0] = str(ziel.parent)                     # wie bei „python SKRIPT.py“: Ordner des Skripts zuerst
    aktivieren(ziel, os.environ.get("LABORRATTE_LOG") or None)
    runpy.run_path(str(ziel), run_name="__main__")


if __name__ == "__main__":
    _als_starter()
else:
    aktivieren(_hauptskript())
