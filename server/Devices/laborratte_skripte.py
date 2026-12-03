"""
laborratte_skripte.py – Laborskripte für die Laborratte: lesen, durchsuchen, ändern (mit Diff und Backup),
starten, sauber stoppen, Logs lesen, Befehle ausführen, Pico-Konsole (CircuitPython) mitlesen,
Python-Code mit vollem Zugriff ausführen (Geräte per IP/VISA/COM, lib.ExperimentControl) – v35.

Die Slack-Werkzeuge und Bestätigungen stecken in Laborratte.py; hier ist nur die Logik (ohne Slack testbar).
Ordner: wurzeln (SKRIPT_ORDNER) = lesen und ändern; lese_wurzeln (LESE_ORDNER) = nur lesen und durchsuchen.
Die Laborskripte selbst bleiben unverändert:
  • von Hand gestartete Skripte stoppt die Laborratte mit Strg+C an ihr Konsolenfenster (finally läuft)
  • von der Laborratte gestartete Skripte laufen über laborratte_hook.py (Log, Status, sauberer Stopp)
Benötigt: pip install psutil pyserial
"""
from __future__ import annotations

import difflib
import fnmatch
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

try:
    import psutil
except ImportError:                                   # ohne psutil: nur Dateien, keine Prozesse
    psutil = None

WINDOWS = os.name == "nt"
NO_WINDOW = 0x08000000 if WINDOWS else 0
NEW_GROUP = 0x00000200 if WINDOWS else 0
DETACHED = 0x00000008 if WINDOWS else 0

# Strg+C an die Konsole eines fremden Prozesses (Windows): eigener Hilfsprozess hängt sich an dessen Konsole,
# ignoriert Strg+C selbst und löst es dort aus – wie wenn jemand im Fenster Strg+C drückt. Das Skript bleibt unverändert.
_STRG_C = r"""
import ctypes, sys, time
k = ctypes.windll.kernel32
k.FreeConsole()
if not k.AttachConsole(int(sys.argv[1])):
    sys.exit(2)
k.SetConsoleCtrlHandler(None, True)
ok = k.GenerateConsoleCtrlEvent(0, 0)
time.sleep(0.5)
k.FreeConsole()
sys.exit(0 if ok else 3)
"""

# Python mit vollem Zugriff (v35, Werkzeug python_ausfuehren): Netz, Geräte, Prozesse und Dateien sind erlaubt – nur
# Zugangsdaten (SPERRE) und die eigenen Daten der Laborratte (Gedächtnis, Archiv, Aufgaben, .env) sind gesperrt.
# Ein Audit-Hook verhindert das Öffnen dieser Dateien; das schützt vor Versehen und eingeschleusten Anweisungen,
# ist aber keine harte Isolation. Dateien der Python-Installation sind ausgenommen (stdlib enthält secrets.py).
_RUNNER = r'''# Von der Laborratte erzeugt – wird bei jedem Lauf überschrieben.
import json, os, re, sys, threading, traceback

CFG = json.loads(sys.argv[1])
if sys.path and os.path.abspath(sys.path[0]) == os.path.dirname(os.path.abspath(__file__)):
    sys.path.pop(0)                                   # Ordner des Starters nie als Modulquelle
for _p in reversed(CFG["pfade"]):                     # Arbeitsordner und lib/-Ordner: Laborskript-Module importierbar
    if _p and _p not in sys.path:
        sys.path.insert(0, _p)


def _norm(p):
    return os.path.normcase(os.path.realpath(p))


GESPERRT = {_norm(p) for p in CFG["gesperrt"]}
SPERRMUSTER = re.compile(CFG["sperrmuster"], re.I)
_BIB = [_norm(p) for p in {sys.prefix, sys.base_prefix, sys.exec_prefix} if p]
try:
    import site
    _BIB.append(_norm(site.getusersitepackages()))
except Exception:
    pass
_BIB = tuple(b.rstrip(os.sep) + os.sep for b in _BIB)
_lokal = threading.local()


def _hook(event, args):
    if event != "open" or not args or args[0] is None or isinstance(args[0], int) or getattr(_lokal, "aktiv", False):
        return
    _lokal.aktiv = True
    try:
        try:
            p = _norm(os.fsdecode(os.fspath(args[0])))
        except Exception:
            return
        if p in GESPERRT or (SPERRMUSTER.search(p) and not p.startswith(_BIB)):
            raise PermissionError(f"Laborratte: {p} ist gesperrt (Zugangsdaten bzw. Daten der Laborratte)")
    finally:
        _lokal.aktiv = False


sys.addaudithook(_hook)

_ns = {"__name__": "__main__", "__file__": CFG["skript"], "ERGEBNIS_ORDNER": CFG["ergebnis"], **CFG["werte"]}
_status = 0
try:
    with open(CFG["skript"], encoding="utf-8") as _f:
        _code = _f.read()
    exec(compile(_code, CFG["skript"], "exec"), _ns)
except SystemExit as e:
    _status = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
except BaseException:
    traceback.print_exc()
    _status = 1
try:                                                  # offene Abbildungen sichern, falls keine gespeichert wurde
    _plt = sys.modules.get("matplotlib.pyplot")
    if _plt is not None and _plt.get_fignums() and not any(
            n.lower().endswith((".png", ".jpg", ".jpeg", ".svg", ".pdf")) for n in os.listdir(CFG["ergebnis"])):
        for _i, _nr in enumerate(_plt.get_fignums(), 1):
            _plt.figure(_nr).savefig(os.path.join(CFG["ergebnis"], f"abbildung_{_i}.png"), dpi=150, bbox_inches="tight")
except Exception:
    traceback.print_exc()
sys.stdout.flush()
sys.stderr.flush()
sys.exit(_status)
'''

# Geheimnisse in Dateien/Logs werden maskiert; beim Ändern setzt die Laborratte die echten Werte wieder ein
GEHEIM = re.compile(r"""(?P<name>\b[A-Za-z_][A-Za-z0-9_]*(?:key|token|secret|passw(?:or)?d|pwd|webhook)[A-Za-z0-9_]*\b)"""
                    r"""(?P<zw>["']?\s*[:=]\s*)(?P<q>["'])(?P<wert>[^"'\n]{4,})(?P=q)""", re.I)
MASKE = "«geheim»"
# Dateien, die weder gelesen noch geschrieben werden (Zugangsdaten)
SPERRE = re.compile(r"(^|[\\/])(\.env[^\\/]*|settings\.toml|secrets?\.(py|json|toml)|credentials[^\\/]*\.json"
                    r"|token[^\\/]*\.json|id_rsa[^\\/]*|id_ed25519[^\\/]*)$|\.(pem|pfx|p12|key)$|[\\/]\.(ssh|git)[\\/]",
                    re.I)
# Ordner, die nie durchsucht werden (System, Programme, Python-Umgebungen, Build-Zwischenstände) – auch bei breiten
# Skript-Ordnern wie C:\Users\Cavity bleibt der Index so klein und schnell. bin/ wird durchsucht (v35): Dort liegt
# bei C#-Programmen oft die Konfiguration, die wirklich gilt (Geräte-IPs, Ports); Python-Umgebungen erkennt _walk.
UEBERSPRINGEN = {"__pycache__", "node_modules", "venv", "env", "envs", "obj", "appdata", "application data",
                 "site-packages", "dist-packages", "anaconda3", "miniconda3", "miniforge3", "pkgs", "packages",
                 "windows", "program files", "program files (x86)", "programdata", "system volume information",
                 "$recycle.bin", "recovery", "skript_backups", "build", "dist", "cache", "temp", "tmp"}
INDEX_MAX = 300_000                                   # Dateien im Index
INDEX_ALTER_S = 600                                   # so oft wird der Index neu aufgebaut
TEXT_ENDUNGEN = {".py", ".pyw", ".txt", ".md", ".json", ".toml", ".ini", ".cfg", ".yaml", ".yml", ".csv", ".cs",
                 ".js", ".ts", ".html", ".css", ".bat", ".ps1", ".sh", ".xml", ".xaml", ".csproj", ".sln", ".c",
                 ".h", ".cpp", ".m", ".ipynb", ".log", ".env.example",
                 # Konfigurationen von C#-/.NET-Programmen und Geräten (v35)
                 ".config", ".settings", ".props", ".targets", ".resx", ".conf", ".vb", ".jsonl", ".tsv", ".tex"}

# Befehle, die nur lesen – laufen ohne Rückfrage (ohne Shell, ohne Umleitungen)
LESEND = [re.compile(m, re.I) for m in (
    r"^git\s+(status|diff|log|show|blame)\b(?!.*(--output|\s-o\b|--ext-diff|--textconv))",
    r"^git\s+branch(\s+(-a|-v|-vv|--list|-r))*\s*$",
    r"^git\s+remote\s+-v\s*$",
    r"^(python|py|python3)(\.exe)?(\s+-\d(\.\d+)?)?\s+(--version|-V)\s*$",
    r"^(python|py|python3)(\.exe)?(\s+-\d(\.\d+)?)?\s+-m\s+(pip\s+(list|freeze|show\s+[\w.\-]+)|py_compile\s+[^\s]+)\s*$",
    r"^pip(\.exe)?\s+(list|freeze|show\s+[\w.\-]+)\s*$",
    r"^where(\.exe)?\s+[\w.\-]+\s*$",
    # Netzwerk nur ansehen (v35): ist ein Gerät unter der IP erreichbar?
    r"^ping(\.exe)?(\s+-[nwc]\s+\d{1,5})*\s+[\w.\-:]+(\s+-[nwc]\s+\d{1,5})*\s*$",
    r"^ipconfig(\.exe)?(\s+/all)?\s*$",
    r"^arp(\.exe)?\s+-a(\s+[\d.]+)?\s*$",
    r"^nslookup(\.exe)?\s+[\w.\-]+\s*$",
)]
METAZEICHEN = re.compile(r"[&|<>^;`$%!\r\n]")
GEFAEHRLICH = re.compile(r"\b(taskkill|stop-process|shutdown|format|rmdir|rd\s+/s|del\s+/[sq]|remove-item|rm\s+-r"
                         r"|reg\s+(add|delete)|diskpart|git\s+(push|reset\s+--hard|clean|checkout\s+--))\b", re.I)


def maskieren(text: str) -> str:
    return GEHEIM.sub(lambda m: f"{m['name']}{m['zw']}{m['q']}{MASKE}{m['q']}", text or "")


def demaskieren(text: str, original: str) -> str:
    werte: dict[str, str] = {}
    for m in GEHEIM.finditer(original or ""):
        werte.setdefault(m["name"], m["wert"])

    def ersetzen(m):
        if m["wert"] == MASKE and m["name"] in werte:
            return f"{m['name']}{m['zw']}{m['q']}{werte[m['name']]}{m['q']}"
        return m.group(0)
    return GEHEIM.sub(ersetzen, text or "")


def _zeilennummern_entfernen(text: str) -> str:
    """Falls Claude Zeilen samt Nummer aus datei_lesen kopiert hat („   12│ code“)."""
    zeilen = text.split("\n")
    if zeilen and all(re.match(r"^\s*\d+│ ?", z) for z in zeilen if z.strip()):
        return "\n".join(re.sub(r"^\s*\d+│ ?", "", z) for z in zeilen)
    return text


def _dekodieren(roh: bytes) -> tuple[str, str]:
    for kodierung in ("utf-8-sig" if roh.startswith(b"\xef\xbb\xbf") else "utf-8", "cp1252", "latin-1"):
        try:
            return roh.decode(kodierung), kodierung
        except UnicodeDecodeError:
            continue
    return roh.decode("latin-1"), "latin-1"


def _ausgabe_dekodieren(roh: bytes) -> str:
    if not roh:
        return ""
    try:
        return roh.decode("utf-8")
    except UnicodeDecodeError:
        return roh.decode("oem" if WINDOWS else "latin-1", "replace")


def _dauer(sekunden: float) -> str:
    s = int(max(0, sekunden))
    return f"{s // 3600} h {s % 3600 // 60} min" if s >= 3600 else f"{s // 60} min" if s >= 60 else f"{s} s"


def _groesse(n: float) -> str:
    for einheit in ("B", "kB", "MB", "GB"):
        if n < 1024 or einheit == "GB":
            return f"{n:.0f} {einheit}" if einheit == "B" else f"{n:.1f} {einheit}"
        n /= 1024
    return ""


@dataclass
class Aenderung:
    pfad: Path
    anzeige: str
    alt_hash: str | None                              # None = neue Datei
    neu: bytes
    diff: str
    plus: int
    minus: int
    pico: bool
    neu_datei: bool = False
    hinweise: list[str] = field(default_factory=list)

    @property
    def zusammenfassung(self) -> str:
        was = "neu anlegen" if self.neu_datei else f"ändern (+{self.plus} −{self.minus} Zeilen)"
        return f"{self.anzeige} {was}" + (" – der Pico startet danach neu" if self.pico else "")


class Skripte:
    def __init__(self, wurzeln, *, status_ordner, backup_ordner, python: str, hook_pfad, eigene_dateien=(),
                 stopp_skripte=("LIAD.py",), pico_port: str = "", log=print, lese_wurzeln=(), gesperrt=()):
        self.wurzeln = [Path(w).expanduser() for w in wurzeln if str(w).strip()]          # lesen + ändern
        rw = {self._norm(w) for w in self.wurzeln}
        self.lese_wurzeln = [Path(w).expanduser() for w in lese_wurzeln                    # nur lesen
                             if str(w).strip() and self._norm(Path(w).expanduser()) not in rw]
        self.alle_wurzeln = self.wurzeln + self.lese_wurzeln                                # Schreib-Ordner zuerst
        self.gesperrt_roh = sorted({str(Path(p).expanduser().resolve(strict=False)) for p in gesperrt if p})
        self.gesperrt = {self._norm(Path(p)) for p in self.gesperrt_roh}                    # eigene Daten der Laborratte
        self.status_ordner = Path(status_ordner)
        self.backup_ordner = Path(backup_ordner)
        self.python = python
        self.hook_pfad = Path(hook_pfad)
        self.eigene = {self._norm(Path(p)) for p in eigene_dateien if p}
        self.stopp_skripte = {s.strip().lower() for s in stopp_skripte if s.strip()}
        self.pico_port_fest = pico_port
        self.log = log
        self.gestartet: dict[int, dict] = {}            # von der Laborratte gestartete Prozesse
        self.geschuetzt = self._eigene_prozesse()
        self.status_ordner.mkdir(parents=True, exist_ok=True)
        self._index: list[Path] = []
        self._index_t = 0.0
        self._index_sperre = threading.Lock()

    # ── Pfade ─────────────────────────────────────────────────────
    @staticmethod
    def _norm(p: Path) -> str:
        return os.path.normcase(str(p.resolve(strict=False)))

    def _in_wurzel(self, p: Path, schreiben: bool = False) -> bool:
        n = self._norm(p)
        for w in (self.wurzeln if schreiben else self.alle_wurzeln):
            wn = self._norm(w).rstrip("\\/")
            if n == wn or n.startswith(wn + os.sep) or (wn.endswith(":") and n.startswith(wn)):
                return True
        return False

    def standard_ordner(self) -> Path:
        """Arbeitsordner für Befehle: erster erreichbarer Skript-Ordner, sonst Lese-Ordner."""
        for w in self.alle_wurzeln:
            if w.is_dir():
                return w
            if w.is_file():
                return w.parent
        return Path.cwd()

    def _anzeige(self, p: Path) -> str:
        for w in self.alle_wurzeln:
            try:
                return str(Path(w.name or str(w)) / p.resolve().relative_to(w.resolve()))
            except ValueError:
                continue
        return str(p)

    def _walk(self, start: Path, max_dateien: int = 5000):
        n = 0
        for wurzel, ordner, dateien in os.walk(start):
            if "pyvenv.cfg" in dateien or "conda-meta" in ordner:     # Python-Umgebung: komplett überspringen
                ordner[:] = []
                continue
            ordner[:] = sorted(o for o in ordner if o.lower() not in UEBERSPRINGEN and not o.startswith((".", "$")))
            for d in sorted(dateien):
                n += 1
                if n > max_dateien:
                    return
                yield Path(wurzel) / d

    def index(self, neu: bool = False) -> list[Path]:
        """Alle Dateien unter den Skript-Ordnern (für Namenssuche, Volltextsuche, Muster); alle 10 min neu."""
        with self._index_sperre:
            if neu or not self._index or time.time() - self._index_t > INDEX_ALTER_S:
                dateien: list[Path] = []
                gesehen: set[str] = set()                  # Ordner dürfen sich überlappen (Projekte in C:\Users\Cavity)
                for w in self.alle_wurzeln:                # Schreib-Ordner zuerst: deren Dateien sind sicher im Index
                    try:
                        if w.is_file():                    # einzelne Datei freigegeben, z. B. K:\code.py
                            kandidaten = [w.resolve()]
                        elif w.exists():
                            kandidaten = self._walk(w.resolve(), INDEX_MAX - len(dateien))
                        else:
                            continue
                        for d in kandidaten:
                            n = os.path.normcase(str(d))
                            if n not in gesehen:
                                gesehen.add(n)
                                dateien.append(d)
                    except OSError:
                        continue
                    if len(dateien) >= INDEX_MAX:
                        break
                self._index, self._index_t = dateien, time.time()
            return self._index

    def _unter(self, start: Path) -> list[Path]:
        s = self._norm(start).rstrip("\\/")
        return [d for d in self.index() if os.path.normcase(str(d)).startswith(s + os.sep) or
                (s.endswith(":") and os.path.normcase(str(d)).startswith(s))]

    def uebersicht(self) -> str:
        """Wo liegen Python-Skripte? Ordner mit den meisten .py-Dateien zuerst."""
        idx = self.index()
        zaehler: dict[Path, int] = {}
        for d in idx:
            if d.suffix.lower() in (".py", ".pyw"):
                zaehler[d.parent] = zaehler.get(d.parent, 0) + 1
        zeilen = []
        for w in self.alle_wurzeln:
            fehlt = "" if w.exists() else (
                " (gibt es nicht – Pfad in der .env falsch, nicht der Rechner offline)" if Path(w.anchor or ".").exists()
                else " (Laufwerk gerade nicht verbunden)")
            zeilen.append(f"📁 {w}{fehlt}"
                          + (" (nur lesen)" if w in self.lese_wurzeln else "")
                          + (" – Pico (CIRCUITPY)" if w.exists() and self._ist_pico(w / "x") else ""))
        zeilen.append(f"Index: {len(idx)} Dateien, davon {sum(zaehler.values())} Python-Skripte in {len(zaehler)} Ordnern"
                      + (" (Obergrenze erreicht – Ordner enger fassen)" if len(idx) >= INDEX_MAX else ""))
        for ordner, n in sorted(zaehler.items(), key=lambda x: (-x[1], str(x[0]).lower()))[:30]:
            zeilen.append(f"  {n:>4} × .py  {self._anzeige(ordner)}")
        return "\n".join(zeilen)

    def _ordner_text(self) -> str:
        return "; ".join([*map(str, self.wurzeln), *(f"{w} (nur lesen)" for w in self.lese_wurzeln)])

    def aufloesen(self, pfad, muss_existieren: bool = True) -> Path:
        if not self.alle_wurzeln:
            raise ValueError("Keine Ordner eingerichtet (SKRIPT_ORDNER bzw. LESE_ORDNER in der .env).")
        roh = str(pfad or "").strip().strip('"').strip("'")
        if not roh:
            raise ValueError("Kein Pfad angegeben.")
        p = Path(roh)
        kandidaten = [p] if p.is_absolute() else [w / p for w in self.alle_wurzeln if not w.is_file()]
        for k in kandidaten:
            if self._in_wurzel(k) and (k.exists() or not muss_existieren and k.parent.exists()):
                return k.resolve()
        if p.is_absolute():
            raise ValueError(f"{p} liegt außerhalb der freigegebenen Ordner ({self._ordner_text()}).")
        if muss_existieren:                            # nur Dateiname angegeben → im Index aller Ordner suchen
            ende = os.path.normcase(roh.replace("/", os.sep).replace("\\", os.sep))
            treffer = [d for d in self.index() if d.name.lower() == p.name.lower()
                       and os.path.normcase(str(d)).endswith(ende) and d.exists()]
            if not treffer:                            # evtl. gerade erst angelegt → Index erneuern
                treffer = [d for d in self.index(neu=True) if d.name.lower() == p.name.lower()
                           and os.path.normcase(str(d)).endswith(ende)]
            if len(treffer) == 1:
                return treffer[0].resolve()
            if len(treffer) > 1:
                raise ValueError("Mehrdeutig – bitte genauer: " + "; ".join(self._anzeige(t) for t in treffer[:8]))
        raise ValueError(f"„{roh}“ nicht gefunden in {self._ordner_text()}.")

    def _gesperrt(self, p: Path) -> bool:
        return bool(SPERRE.search(str(p))) or self._norm(p) in self.gesperrt

    def _lesen_pruefen(self, p: Path) -> None:
        if SPERRE.search(str(p)):
            raise PermissionError(f"{p.name} enthält Zugangsdaten und ist für mich gesperrt.")
        if self._norm(p) in self.gesperrt:
            raise PermissionError(f"{p.name} enthält Daten der Laborratte (z. B. private DM-Notizen) und ist gesperrt.")

    def _schreiben_pruefen(self, p: Path) -> None:
        self._lesen_pruefen(p)
        if self._norm(p) in self.eigene:
            raise PermissionError(f"{p.name} gehört zur Laborratte selbst – die ändere ich nicht.")
        if not self._in_wurzel(p, schreiben=True):
            raise PermissionError(f"{p} liegt in einem Ordner, den ich nur lesen darf (LESE_ORDNER). Ändern geht nur "
                                  f"in den Skript-Ordnern: {'; '.join(map(str, self.wurzeln)) or 'keine eingerichtet'}.")

    @staticmethod
    def _ist_pico(p: Path) -> bool:
        try:
            return (Path(p.anchor) / "boot_out.txt").exists() if p.anchor else False
        except OSError:
            return False

    # ── Lesen, Suchen, Auflisten ──────────────────────────────────
    def lesen(self, pfad, von: int = 1, bis: int = 0) -> str:
        p = self.aufloesen(pfad)
        if p.is_dir():
            return self.auflisten(str(p))
        self._lesen_pruefen(p)
        roh = p.read_bytes()
        if b"\0" in roh[:4096]:
            return f"{self._anzeige(p)} ist keine Textdatei ({_groesse(len(roh))})."
        text, _ = _dekodieren(roh)
        zeilen = text.splitlines()
        von = max(1, int(von or 1))
        bis = min(len(zeilen), int(bis or 0) or von + 399)
        kopf = f"{p} – {len(zeilen)} Zeilen"
        if von > 1 or bis < len(zeilen):
            kopf += f", Ausschnitt {von}–{bis} (mehr mit von/bis)"
        if self._ist_pico(p):
            kopf += " – liegt auf dem Pico (CIRCUITPY)"
        inhalt = "\n".join(f"{i:>5}│ {z}" for i, z in enumerate(zeilen[von - 1:bis], von))
        return kopf + "\n" + maskieren(inhalt)[:60000]

    def suchen(self, text: str, muster: str = "", ordner: str = "") -> str:
        if not str(text or "").strip():
            return "Suchtext fehlt."
        try:
            rx = re.compile(text, re.I)
        except re.error:
            rx = re.compile(re.escape(text), re.I)
        kandidaten = self._unter(self.aufloesen(ordner)) if ordner else self.index()
        treffer, dateien = [], 0
        for d in kandidaten:
            if muster and not fnmatch.fnmatch(d.name.lower(), muster.lower()):
                continue
            if not muster and d.suffix.lower() not in TEXT_ENDUNGEN:
                continue
            if self._gesperrt(d):
                continue
            try:
                if d.stat().st_size > 2_000_000:
                    continue
                inhalt, _ = _dekodieren(d.read_bytes())
            except OSError:
                continue
            dateien += 1
            for nr, zeile in enumerate(inhalt.splitlines(), 1):
                if rx.search(zeile):
                    treffer.append(f"{self._anzeige(d)}:{nr}: {zeile.strip()[:200]}")
                    if len(treffer) >= 80:
                        break
            if len(treffer) >= 80 or dateien >= 20000:
                break
        if not treffer:
            return f"Keine Treffer für „{text}“ in {dateien} Dateien."
        return maskieren("\n".join(treffer)) + ("\n… (mehr als 80 Treffer – enger suchen)" if len(treffer) >= 80 else "")

    def auflisten(self, ordner: str = "", muster: str = "") -> str:
        if not ordner and not muster:
            return "Skript-Ordner:\n" + self.uebersicht()
        if ordner:
            ziel = self.aufloesen(ordner)
            if ziel.is_file():
                st = ziel.stat()
                return f"{ziel} – {_groesse(st.st_size)}, {datetime.fromtimestamp(st.st_mtime):%d.%m.%Y %H:%M}"
        if muster:                                     # Muster: rekursiv über den Index (alle Ordner oder einen)
            quelle = self._unter(ziel) if ordner else self.index()
            eintraege = [d for d in quelle if fnmatch.fnmatch(d.name.lower(), muster.lower())]
            ziel_text = str(ziel) if ordner else "alle Skript-Ordner"
            dateien = []
            for p in eintraege[:5000]:
                try:
                    dateien.append((p, p.stat()))
                except OSError:
                    pass
            dateien.sort(key=lambda x: x[1].st_mtime, reverse=True)
            zeilen = [f"{ziel_text} – {len(eintraege)} Dateien passen zu „{muster}“ (neueste zuerst)"]
            zeilen += [f"📄 {self._anzeige(p)} – {_groesse(st.st_size)}, {datetime.fromtimestamp(st.st_mtime):%d.%m.%Y %H:%M}"
                       for p, st in dateien[:150]]
            return "\n".join(zeilen)
        eintraege = [p for p in ziel.iterdir() if p.is_file()]
        unterordner = sorted((p for p in ziel.iterdir() if p.is_dir() and p.name.lower() not in UEBERSPRINGEN),
                             key=lambda p: p.name.lower())
        dateien = []
        for p in eintraege:
            try:
                dateien.append((p, p.stat()))
            except OSError:
                pass
        dateien.sort(key=lambda x: x[1].st_mtime, reverse=True)
        zeilen = [f"{ziel} – {len(unterordner)} Ordner, {len(dateien)} Dateien"]
        zeilen += [f"📁 {p.name}" for p in unterordner[:60]]
        zeilen += [f"📄 {p.relative_to(ziel)} – {_groesse(st.st_size)}, {datetime.fromtimestamp(st.st_mtime):%d.%m.%Y %H:%M}"
                   for p, st in dateien[:100]]
        return "\n".join(zeilen)

    # ── Ändern ────────────────────────────────────────────────────
    def aenderung(self, pfad, ersetzungen: list) -> Aenderung | str:
        try:
            p = self.aufloesen(pfad)
            self._schreiben_pruefen(p)
        except (ValueError, PermissionError) as e:
            return str(e)
        if p.is_dir():
            return f"{p} ist ein Ordner."
        roh = p.read_bytes()
        text, kodierung = _dekodieren(roh)
        zeilenende = "\r\n" if "\r\n" in text else "\n"
        arbeit = text.replace("\r\n", "\n")
        if isinstance(ersetzungen, dict):
            ersetzungen = [ersetzungen]
        if not ersetzungen:
            return "Keine Änderungen angegeben (aenderungen: [{alt, neu}, …])."
        for i, e in enumerate(ersetzungen, 1):
            alt = demaskieren(_zeilennummern_entfernen(str(e.get("alt", "")).replace("\r\n", "\n")), arbeit)
            neu = demaskieren(_zeilennummern_entfernen(str(e.get("neu", "")).replace("\r\n", "\n")), arbeit)
            if MASKE in alt or MASKE in neu:
                return f"Änderung {i}: enthält «geheim», das ich keinem Wert zuordnen kann – diese Zeile auslassen."
            if not alt:
                return f"Änderung {i}: „alt“ ist leer – für neue Dateien datei_schreiben nutzen."
            n = arbeit.count(alt)
            if n == 0:
                ohne = [nr for nr, z in enumerate(arbeit.split("\n"), 1) if alt.strip().split("\n")[0].strip() in z]
                tipp = f" Ähnliche Zeile(n): {', '.join(map(str, ohne[:5]))} – Einrückung/Leerzeichen prüfen." if ohne else ""
                return f"Änderung {i}: „alt“ kommt in der Datei nicht vor (genau so, inkl. Einrückung).{tipp}"
            if n > 1:
                return f"Änderung {i}: „alt“ kommt {n}× vor – mehr umgebende Zeilen angeben, damit es eindeutig ist."
            arbeit = arbeit.replace(alt, neu, 1)
        neu_text = arbeit.replace("\n", zeilenende) if zeilenende == "\r\n" else arbeit
        return self._vorbereiten(p, roh, text, neu_text, kodierung)

    def datei_neu(self, pfad, inhalt: str) -> Aenderung | str:
        try:
            p = self.aufloesen(pfad, muss_existieren=False)
            self._schreiben_pruefen(p)
        except (ValueError, PermissionError) as e:
            return str(e)
        if p.is_dir():
            return f"{p} ist ein Ordner."
        inhalt = _zeilennummern_entfernen(str(inhalt or "")).replace("\r\n", "\n")
        if p.exists():
            roh = p.read_bytes()
            text, kodierung = _dekodieren(roh)
            inhalt = demaskieren(inhalt, text.replace("\r\n", "\n"))
            if "\r\n" in text:
                inhalt = inhalt.replace("\n", "\r\n")
            if MASKE in inhalt:
                return "Der neue Inhalt enthält «geheim», das ich keinem Wert zuordnen kann."
            return self._vorbereiten(p, roh, text, inhalt, kodierung)
        if MASKE in inhalt:
            return "Der neue Inhalt enthält «geheim» – Geheimnisse trägt bitte der Nutzer selbst ein."
        return self._vorbereiten(p, None, "", inhalt, "utf-8")

    def _vorbereiten(self, p: Path, alt_roh: bytes | None, alt_text: str, neu_text: str, kodierung: str):
        if alt_roh is not None and neu_text == alt_text:
            return "Keine Änderung – der neue Inhalt ist identisch."
        hinweise = []
        if p.suffix.lower() in (".py", ".pyw"):
            try:
                compile(neu_text, str(p), "exec", dont_inherit=True)
            except SyntaxError as e:
                return (f"Syntaxfehler nach der Änderung in Zeile {e.lineno}: {e.msg} – "
                        f"„{(e.text or '').strip()[:120]}“. Bitte korrigieren.")
        try:
            neu_bytes = neu_text.encode(kodierung)      # gleiche Kodierung wie bisher („utf-8-sig“ behält das BOM)
        except UnicodeEncodeError:
            neu_bytes = neu_text.encode("utf-8")
            hinweise.append("Datei wird als UTF-8 gespeichert.")
        a_z, n_z = alt_text.replace("\r\n", "\n").splitlines(), neu_text.replace("\r\n", "\n").splitlines()
        anzeige = self._anzeige(p)
        diff = "\n".join(difflib.unified_diff(a_z, n_z, f"a/{anzeige}", f"b/{anzeige}", n=3, lineterm=""))
        plus = sum(1 for z in diff.splitlines() if z.startswith("+") and not z.startswith("+++"))
        minus = sum(1 for z in diff.splitlines() if z.startswith("-") and not z.startswith("---"))
        return Aenderung(pfad=p, anzeige=anzeige, alt_hash=hashlib.sha256(alt_roh).hexdigest() if alt_roh is not None else None,
                         neu=neu_bytes, diff=maskieren(diff), plus=plus, minus=minus, pico=self._ist_pico(p),
                         neu_datei=alt_roh is None, hinweise=hinweise)

    def anwenden(self, a: Aenderung) -> str:
        p = a.pfad
        if a.alt_hash is None:
            if p.exists():
                return f"❌ {a.anzeige} existiert inzwischen – nichts geschrieben."
        else:
            if not p.exists() or hashlib.sha256(p.read_bytes()).hexdigest() != a.alt_hash:
                return f"❌ {a.anzeige} wurde inzwischen geändert – nichts geschrieben. Bitte neu vorschlagen."
        backup = ""
        if a.alt_hash is not None:
            self.backup_ordner.mkdir(parents=True, exist_ok=True)
            name = re.sub(r"[^\w.\-]+", "_", a.anzeige)[-120:]
            ziel = self.backup_ordner / f"{datetime.now():%Y%m%d_%H%M%S}_{name}"
            ziel.write_bytes(p.read_bytes())
            backup = str(ziel)
        if a.pico:                                     # FAT auf dem Pico: direkt schreiben und sofort auf Platte
            with open(p, "wb") as f:
                f.write(a.neu)
                f.flush()
                os.fsync(f.fileno())
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_name(f".{p.name}.laborratte_tmp")
            tmp.write_bytes(a.neu)
            os.replace(tmp, p)
        if a.neu_datei:
            with self._index_sperre:
                self._index.append(p)
        self.log(f"Skripte: {a.anzeige} geschrieben" + (f" (Backup {backup})" if backup else ""))
        teile = [f"✅ {a.anzeige} {'angelegt' if a.neu_datei else 'geändert'}."]
        if backup:
            teile.append(f"Backup: `{backup}`")
        if a.pico:
            teile.append("Der Pico lädt den Code jetzt neu.")
        teile += a.hinweise
        return " ".join(teile)

    # ── Prozesse ──────────────────────────────────────────────────
    def _eigene_prozesse(self) -> set[int]:
        pids = {os.getpid()}
        if psutil:
            try:
                pids |= {p.pid for p in psutil.Process().parents()}
            except Exception:
                pass
        return pids

    def _status_dateien(self) -> dict[int, dict]:
        status = {}
        for d in self.status_ordner.glob("*.json"):
            try:
                s = json.loads(d.read_text(encoding="utf-8"))
                status[int(s["pid"])] = s
            except Exception:
                continue
        return status

    @staticmethod
    def _skript_aus_cmd(cmd: list[str]) -> str | None:
        args = list(cmd[1:])
        i = 0
        while i < len(args):
            a = args[i]
            if a == "-m" and i + 1 < len(args):
                return f"-m {args[i + 1]}"
            if a == "-c":
                return None
            if a in ("-W", "-X", "--check-hash-based-pycs") and i + 1 < len(args):
                i += 2
                continue
            if a.startswith("-"):
                i += 1
                continue
            if Path(a).name.lower() == "laborratte_hook.py" and i + 1 < len(args):
                return args[i + 1]
            return a
        return None

    def prozesse(self) -> list[dict]:
        if psutil is None:
            raise RuntimeError("psutil fehlt – pip install psutil")
        status = self._status_dateien()
        liste = []
        for p in psutil.process_iter(["pid", "name", "cmdline", "create_time"]):
            try:
                info = p.info
                name = (info.get("name") or "").lower()
                if not (name.startswith("python") or name in ("py.exe", "py")):
                    continue
                skript = self._skript_aus_cmd(info.get("cmdline") or [])
                if not skript:
                    continue
                pid = info["pid"]
                st = status.get(pid)
                if st and abs(float(st.get("start", 0)) - info["create_time"]) > 900:
                    st = None                          # PID wurde wiederverwendet
                pfad = (st or {}).get("pfad") or skript
                eigen = pid in self.geschuetzt or self._norm(Path(pfad)) in self.eigene
                liste.append({"pid": pid, "skript": Path(pfad).name if not pfad.startswith("-m ") else pfad,
                              "pfad": pfad, "start": info["create_time"], "hook": bool(st),
                              "wartet": bool(st and st.get("wartet")), "stopp": bool(st and st.get("stopp")),
                              "log": (st or {}).get("log") or self.gestartet.get(pid, {}).get("log", ""),
                              "geschuetzt": eigen, "von_mir": pid in self.gestartet})
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        self._aufraeumen(status)
        return sorted(liste, key=lambda e: e["start"])

    def _aufraeumen(self, status: dict) -> None:
        for pid in status:
            if psutil and not psutil.pid_exists(pid):
                for endung in (".json", ".stop", ".tmp"):
                    try:
                        (self.status_ordner / f"{pid}{endung}").unlink(missing_ok=True)
                    except OSError:
                        pass
        grenze = time.time() - 14 * 86400
        for d in self.status_ordner.glob("*.log"):
            try:
                if d.stat().st_mtime < grenze:
                    d.unlink()
            except OSError:
                pass

    def finden(self, ziel) -> list[dict]:
        ziel = str(ziel or "").strip()
        alle = self.prozesse()
        if ziel.isdigit():
            return [e for e in alle if e["pid"] == int(ziel)]
        z = ziel.lower().removesuffix(".py")
        exakt = [e for e in alle if Path(e["skript"]).stem.lower() == z or e["skript"].lower() == ziel.lower()]
        return exakt or [e for e in alle if z and z in e["skript"].lower()]

    def laeuft(self, pid: int) -> bool:
        if pid in self.gestartet and self.gestartet[pid]["popen"].poll() is not None:
            return False
        if psutil is None:
            return False
        try:
            return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
        except psutil.NoSuchProcess:
            return False

    def stopp_anfordern(self, pid: int, grund: str = "") -> str:
        """Sauberer Stopp (KeyboardInterrupt → finally läuft). „ok“ = angefordert, sonst der Grund."""
        e = next((x for x in self.prozesse() if x["pid"] == pid), None)
        if not e:
            return "läuft nicht"
        if e["geschuetzt"]:
            return "geschützt"
        if e["hook"]:                                  # von der Laborratte gestartet bzw. mit Hook
            (self.status_ordner / f"{pid}.stop").write_text(grund or "Laborratte", encoding="utf-8")
            self.log(f"Skripte: Stopp für {e['skript']} (PID {pid}) angefordert – {grund}")
            return "ok"
        r = self.strg_c(pid)                           # von Hand im Konsolenfenster gestartet
        if r == "ok":
            self.log(f"Skripte: Strg+C an {e['skript']} (PID {pid}) – {grund}")
        return r

    def strg_c(self, pid: int) -> str:
        if not WINDOWS:
            import signal
            try:
                os.kill(pid, signal.SIGINT)
                return "ok"
            except OSError as ex:
                return f"Strg+C nicht möglich ({ex})"
        try:
            r = subprocess.run([self.python, "-c", _STRG_C, str(pid)], capture_output=True, timeout=15,
                               creationflags=DETACHED | NEW_GROUP)
        except Exception as ex:
            return f"Strg+C nicht möglich ({ex!r})"
        if r.returncode == 0:
            return "ok"
        if r.returncode == 2:
            return "ohne konsole"
        return f"Strg+C nicht möglich (Exit {r.returncode}: {_ausgabe_dekodieren(r.stderr).strip()[-200:]})"

    def hart_beenden(self, pid: int) -> str:
        if psutil is None:
            return "psutil fehlt – pip install psutil"
        if pid in self.geschuetzt:
            return "Das ist die Laborratte selbst bzw. ihr Server-Prozess – den beende ich nicht."
        try:
            p = psutil.Process(pid)
            kinder = p.children(recursive=True)
            for k in kinder:
                k.kill()
            p.kill()
            psutil.wait_procs([p, *kinder], timeout=10)
        except psutil.NoSuchProcess:
            return "Der Prozess läuft schon nicht mehr."
        self.log(f"Skripte: PID {pid} hart beendet")
        return f"🛑 PID {pid} hart beendet" + (f" (mit {len(kinder)} Unterprozess(en))" if kinder else "") + "."

    def starten(self, pfad, argumente: str = "") -> dict:
        p = self.aufloesen(pfad)
        self._lesen_pruefen(p)
        if p.suffix.lower() not in (".py", ".pyw"):
            raise ValueError("Ich starte nur Python-Skripte (.py).")
        if not self.hook_pfad.exists():
            raise FileNotFoundError(f"{self.hook_pfad} fehlt – ohne Hook starte ich keine Skripte.")
        log = self.status_ordner / f"{p.stem}_{datetime.now():%Y%m%d_%H%M%S}.log"
        args = shlex.split(argumente, posix=not WINDOWS) if str(argumente or "").strip() else []
        umgebung = {k: v for k, v in os.environ.items() if not re.search(r"ANTHROPIC|OPENAI", k, re.I)}
        umgebung.update(PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8", LABORRATTE_ORDNER=str(self.status_ordner),
                        LABORRATTE_LOG=str(log))
        with open(log, "ab") as f:
            f.write(f"[Laborratte] {p} {' '.join(args)} gestartet {datetime.now():%Y-%m-%d %H:%M:%S}\n".encode())
            f.flush()
            proc = subprocess.Popen([self.python, str(self.hook_pfad), str(p), *args], cwd=str(p.parent),
                                    stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT, env=umgebung,
                                    creationflags=NEW_GROUP | NO_WINDOW, start_new_session=not WINDOWS)
        self.gestartet[proc.pid] = {"pfad": str(p), "log": str(log), "popen": proc, "t": time.time()}
        self.log(f"Skripte: {p.name} gestartet (PID {proc.pid}), Log {log}")
        return {"pid": proc.pid, "log": str(log), "pfad": p}

    def log_lesen(self, ziel, zeilen: int = 60) -> str:
        zeilen = max(5, min(int(zeilen or 60), 300))
        pfad, name = "", str(ziel)
        try:
            treffer = self.finden(ziel) if psutil else []
        except RuntimeError:
            treffer = []
        if len(treffer) > 1:
            return "Mehrere laufen – PID angeben: " + ", ".join(f"{e['skript']} (PID {e['pid']})" for e in treffer)
        if treffer:
            pfad, name = treffer[0]["log"], f"{treffer[0]['skript']} (PID {treffer[0]['pid']}, läuft)"
            if not pfad:
                return (f"{name} wurde von Hand gestartet – seine Ausgabe steht nur in dessen Konsolenfenster. "
                        "Startet man es über die Laborratte, gibt es ein Log, das ich lesen kann.")
        else:                                          # beendet: neuestes Log zu diesem Namen
            stamm = Path(str(ziel)).stem.lower()
            logs = sorted((d for d in self.status_ordner.glob("*.log") if d.name.lower().startswith(stamm)),
                          key=lambda d: d.stat().st_mtime, reverse=True)
            if not logs:
                return f"Kein Log zu „{ziel}“ gefunden."
            pfad, name = str(logs[0]), f"{logs[0].name} (beendet, {datetime.fromtimestamp(logs[0].stat().st_mtime):%d.%m. %H:%M})"
        return f"Log {name}:\n" + self.log_datei_lesen(pfad, zeilen)

    @staticmethod
    def log_datei_lesen(pfad, zeilen: int = 60) -> str:
        try:
            with open(pfad, "rb") as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - 200_000))
                roh = f.read()
        except OSError as e:
            return f"(Log nicht lesbar: {e})"
        text = _ausgabe_dekodieren(roh).replace("\r\n", "\n")
        saubere = [z.split("\r")[-1] for z in text.split("\n")]       # Fortschrittszeilen mit \r
        saubere = [z for z in saubere if z.strip()]
        return maskieren("\n".join(saubere[-zeilen:])) or "(noch keine Ausgabe)"

    # ── Befehle ───────────────────────────────────────────────────
    @staticmethod
    def ist_lesend(befehl: str) -> bool:
        b = " ".join(str(befehl or "").split())
        return bool(b) and not METAZEICHEN.search(b) and any(m.match(b) for m in LESEND)

    @staticmethod
    def ist_gefaehrlich(befehl: str) -> bool:
        return bool(GEFAEHRLICH.search(str(befehl or "")))

    def befehl(self, befehl: str, ordner: str = "", timeout: int = 120) -> str:
        befehl = " ".join(str(befehl or "").split()) if self.ist_lesend(befehl) else str(befehl or "").strip()
        if not befehl:
            return "Kein Befehl."
        cwd = self.aufloesen(ordner) if ordner else self.standard_ordner()
        if cwd.is_file():
            cwd = cwd.parent
        umgebung = {k: v for k, v in os.environ.items() if not re.search(r"ANTHROPIC|OPENAI", k, re.I)}
        umgebung.setdefault("PYTHONIOENCODING", "utf-8")
        t0 = time.time()
        try:
            if self.ist_lesend(befehl):
                args = shlex.split(befehl, posix=not WINDOWS)
                if re.fullmatch(r"(python|py|python3)(\.exe)?", args[0], re.I):
                    args = [self.python] + [a for a in args[1:] if not re.fullmatch(r"-\d(\.\d+)?", a)]
                r = subprocess.run(args, cwd=cwd, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL,
                                   env=umgebung, creationflags=NO_WINDOW)
            else:
                r = subprocess.run(befehl, shell=True, cwd=cwd, capture_output=True, timeout=timeout,
                                   stdin=subprocess.DEVNULL, env=umgebung, creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired as e:
            ausgabe = _ausgabe_dekodieren((e.stdout or b"") + (e.stderr or b""))
            return f"$ {befehl}\n(abgebrochen nach {timeout} s)\n{maskieren(ausgabe[-5000:])}"
        except FileNotFoundError as e:
            return f"$ {befehl}\nProgramm nicht gefunden: {e}"
        ausgabe = (_ausgabe_dekodieren(r.stdout) + _ausgabe_dekodieren(r.stderr)).replace("\r\n", "\n").strip()
        if len(ausgabe) > 6000:
            ausgabe = ausgabe[:1500] + "\n… (gekürzt) …\n" + ausgabe[-4400:]
        return f"$ {befehl}   (in {cwd}, Exit {r.returncode}, {time.time() - t0:.1f} s)\n{maskieren(ausgabe) or '(keine Ausgabe)'}"

    # ── Python mit vollem Zugriff (v35): Geräte per IP/VISA/COM, lib.ExperimentControl ──
    @staticmethod
    def _baum_beenden(proc: subprocess.Popen) -> None:
        """Prozess samt Unterprozessen beenden (z. B. nach Zeitüberschreitung)."""
        if psutil:
            try:
                for k in psutil.Process(proc.pid).children(recursive=True):
                    try:
                        k.kill()
                    except psutil.Error:
                        pass
            except psutil.Error:
                pass
        try:
            proc.kill()
        except OSError:
            pass

    def python_lauf(self, code: str, job, *, cwd=None, pfade=(), timeout: float = 60, werte: dict | None = None) -> dict:
        """Führt `code` als eigenen Python-Prozess (SKRIPT_PYTHON) aus: Netz, Geräte und Dateien erlaubt, nur
        Zugangsdaten und die Daten der Laborratte gesperrt. job = Ergebnisordner (ERGEBNIS_ORDNER im Skript),
        cwd = Arbeitsordner (Standard: job); cwd und pfade sind importierbar. Rückgabe: exit (None = Zeitlimit),
        ausgabe (stdout+stderr, Geheimnisse maskiert), dauer."""
        job = Path(job)
        (job / "tmp").mkdir(parents=True, exist_ok=True)
        skript = job / "skript.py"
        skript.write_text(str(code), encoding="utf-8")
        self.status_ordner.mkdir(parents=True, exist_ok=True)
        starter = self.status_ordner / "_laborratte_lauf.py"
        starter.write_text(_RUNNER, encoding="utf-8")
        arbeit = Path(cwd) if cwd else job
        cfg = {"skript": str(skript), "ergebnis": str(job), "pfade": [str(arbeit), *(str(p) for p in pfade if p)],
               "gesperrt": self.gesperrt_roh, "sperrmuster": SPERRE.pattern, "werte": werte or {}}
        umgebung = {k: v for k, v in os.environ.items()
                    if not re.search(r"TOKEN|KEY|SECRET|PASSW|ANTHROPIC|OPENAI|SLACK|PYTHONSTARTUP|PYTHONINSPECT", k, re.I)}
        tmp = str(job / "tmp")
        umgebung.update(PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1", MPLBACKEND="Agg",
                        TEMP=tmp, TMP=tmp, TMPDIR=tmp)
        t0 = time.time()
        try:
            proc = subprocess.Popen([self.python, str(starter), json.dumps(cfg)], cwd=str(arbeit),
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    env=umgebung, creationflags=NO_WINDOW | NEW_GROUP, start_new_session=not WINDOWS)
        except OSError as e:
            return {"exit": -1, "ausgabe": f"Python nicht startbar ({self.python}): {e}", "dauer": 0.0}
        exitcode = None
        try:
            roh, _ = proc.communicate(timeout=timeout)
            exitcode = proc.returncode
        except subprocess.TimeoutExpired:
            self._baum_beenden(proc)
            try:
                roh, _ = proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:          # ein Enkelprozess hält die Ausgabe offen
                roh = b"(Ausgabe nicht lesbar - ein Unterprozess haelt sie offen)"
        ausgabe = _ausgabe_dekodieren(roh or b"").replace("\r\n", "\n")
        ausgabe = "\n".join(z.split("\r")[-1] for z in ausgabe.split("\n"))     # Fortschrittszeilen mit \r
        dauer = time.time() - t0
        self.log(f"Skripte: Python-Lauf in {arbeit} – " + ("Zeitlimit" if exitcode is None else f"Exit {exitcode}")
                 + f", {dauer:.1f} s")
        return {"exit": exitcode, "ausgabe": maskieren(ausgabe), "dauer": dauer}

    # ── Pico (CircuitPython über USB-Seriell) ─────────────────────
    def pico_port(self) -> str | None:
        if self.pico_port_fest:
            return self.pico_port_fest
        try:
            from serial.tools import list_ports
        except ImportError:
            return None
        for p in list_ports.comports():
            if p.vid in (0x239A, 0x2E8A) or "circuitpython" in (p.description or "").lower():
                return p.device
        return None

    def pico_lesen(self, sekunden: float = 10, neustart: bool = False) -> str:
        try:
            import serial
        except ImportError:
            return "pyserial fehlt – pip install pyserial"
        port = self.pico_port()
        if not port:
            return "Kein Pico am USB gefunden (oder PICO_PORT in der .env setzen, z. B. COM7)."
        sekunden = min(max(float(sekunden or 10), 1), 60)
        puffer = bytearray()
        try:
            with serial.Serial(port, 115200, timeout=0.3) as s:
                if neustart:
                    s.write(b"\x03")                  # Strg+C: laufenden Code unterbrechen
                    time.sleep(0.3)
                    s.write(b"\x04")                  # Strg+D: Soft-Reload, code.py startet neu
                ende = time.time() + sekunden
                while time.time() < ende and len(puffer) < 300_000:
                    puffer += s.read(4096)
        except serial.SerialException as e:
            if re.search(r"PermissionError|Zugriff|Access is denied|busy|belegt", str(e), re.I):
                return f"{port} ist belegt – ist Thonny, Mu oder ein serielles Terminal offen? ({e})"
            return f"{port}: {e}"
        text = puffer.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
        text = re.sub(r"\x1b\][^\x1b\x07]*(\x1b\\|\x07)", "", text)      # Statuszeile von CircuitPython
        text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text)
        zeilen = [z for z in text.split("\n") if z.strip()]
        kopf = f"Pico an {port}, {sekunden:g} s mitgelesen{' nach Neustart' if neustart else ''}:"
        return kopf + "\n" + (maskieren("\n".join(zeilen[-150:])) or "(keine Ausgabe in dieser Zeit)")
