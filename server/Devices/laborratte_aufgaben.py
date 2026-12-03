"""
Aufgabenplaner der Laborratte (v25): Aufträge aus dem Chat zu einer bestimmten Zeit oder wiederkehrend ausführen,
dazu Sensoralarme: Schwellen werden jede Minute in Python geprüft, ohne Claude und ohne Tokens.

Dieses Modul kennt weder Slack noch Claude. Es berechnet Termine, speichert die Aufgaben als JSON (übersteht Neustarts)
und ruft zur Fälligkeit zwei Funktionen der Laborratte auf:
    lauf(aufgabe, faellig, verspaetet) -> str | None    Auftrag ausführen; Rückgabe = Kurzfassung des Ergebnisses
    melden(user_id, text)                               Hinweis per DM an den Auftraggeber

Zeiten sind lokale Uhrzeiten ohne Zone („Freitag 11:00“ bleibt auch nach der Zeitumstellung 11:00).
Ein Lauf wird höchstens einmal gestartet: der nächste Termin wird gespeichert, bevor der Lauf beginnt.
"""
from __future__ import annotations

import asyncio
import calendar
import json
import os
import re
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Awaitable, Callable

FMT = "%Y-%m-%d %H:%M"
WOCHENTAGE = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
EINMAL_NACHHOLEN_H = 24         # einmalige Aufgaben werden nach einem Ausfall bis zu so lange nachgeholt
VERSPAETET_AB_S = 120           # darunter gilt ein Lauf noch als pünktlich
FEHLER_BIS_PAUSE = 3            # wiederkehrende Aufgaben pausieren nach so vielen Fehlern in Folge
VERLAUF_EINTRAEGE = 6
VERLAUF_ZEICHEN = 500
ALARM_TAKT_S = 60               # der Pico liefert 60-s-Mittelwerte, schneller bringt nichts
ALARM_MAX_ALTER_S = 900         # ältere Werte gelten als „keine Daten“
ALARM_KEINE_DATEN_S = 1800      # so lange ohne Daten, dann ein Hinweis an den Auftraggeber
STILL = re.compile(r"\[\s*still\s*\]", re.I)     # irgendwo in der Antwort: nichts posten

_TAGNAMEN = {
    "mo": 0, "mon": 0, "montag": 0, "montags": 0, "monday": 0,
    "di": 1, "die": 1, "dienstag": 1, "dienstags": 1, "tue": 1, "tuesday": 1,
    "mi": 2, "mit": 2, "mittwoch": 2, "mittwochs": 2, "wed": 2, "wednesday": 2,
    "do": 3, "don": 3, "donnerstag": 3, "donnerstags": 3, "thu": 3, "thursday": 3,
    "fr": 4, "fre": 4, "freitag": 4, "freitags": 4, "fri": 4, "friday": 4,
    "sa": 5, "sam": 5, "samstag": 5, "samstags": 5, "sat": 5, "saturday": 5,
    "so": 6, "son": 6, "sonntag": 6, "sonntags": 6, "sun": 6, "sunday": 6,
}


def fmt_zeit(t: datetime | str | None) -> str:
    """„Fr 06.11.2026 11:00“"""
    if t is None:
        return "–"
    if isinstance(t, str):
        t = datetime.strptime(t, FMT)
    return f"{WOCHENTAGE[t.weekday()]} {t:%d.%m.%Y %H:%M}"


def uhrzeit_lesen(angabe) -> str:
    """„11“, „11:00“, „8.30“, „11 Uhr“ → „HH:MM“."""
    m = re.fullmatch(r"(\d{1,2})(?:[:.](\d{2}))?(?:\s*uhr)?", str(angabe or "").strip().lower())
    if not m or int(m[1]) > 23 or int(m[2] or 0) > 59:
        raise ValueError(f"Uhrzeit „{angabe}“ nicht verstanden – bitte HH:MM.")
    return f"{int(m[1]):02d}:{int(m[2] or 0):02d}"


def zeitpunkt_lesen(angabe) -> datetime:
    """„2026-11-06 11:00“, „2026-11-06T11:00“ oder „06.11.2026 11:00“."""
    s = re.sub(r"\s*uhr$", "", str(angabe or "").strip().replace("T", " "), flags=re.I)
    for muster in (r"(\d{4})-(\d{1,2})-(\d{1,2})\s+(\d{1,2}):(\d{2})", r"(\d{1,2})\.(\d{1,2})\.(\d{4})\s+(\d{1,2}):(\d{2})"):
        m = re.match(muster, s)
        if m:
            a, b, c = int(m[1]), int(m[2]), int(m[3])
            j, mo, t = (a, b, c) if a > 31 else (c, b, a)
            try:
                return datetime(j, mo, t, int(m[4]), int(m[5]))
            except ValueError:
                break
    raise ValueError(f"Zeitpunkt „{angabe}“ nicht verstanden – bitte YYYY-MM-DD HH:MM.")


def datum_lesen(angabe) -> str:
    """„2026-11-30“ oder „30.11.2026“ → „2026-11-30“ (das Format, das naechster_termin vergleicht)."""
    s = str(angabe or "").strip()
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    n = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", s)
    try:
        if m:
            return date(int(m[1]), int(m[2]), int(m[3])).isoformat()
        if n:
            return date(int(n[3]), int(n[2]), int(n[1])).isoformat()
    except ValueError:
        pass
    raise ValueError(f"Datum „{angabe}“ nicht verstanden – bitte YYYY-MM-DD.")


def tage_lesen(angabe) -> list[int]:
    """„Fr“, „Mo, Mi“, „Mo-Fr“, „werktags“, „täglich“, ["Fr", "Sa"] → sortierte Wochentagsnummern (0 = Montag)."""
    if not angabe:
        return []
    roh = " , ".join(map(str, angabe)) if isinstance(angabe, (list, tuple)) else str(angabe)
    roh = roh.lower().replace("ä", "ae").replace("–", "-").strip()
    if re.search(r"taeglich|jeden tag|alle tage|daily|every day", roh):
        return list(range(7))
    if re.search(r"werktag|wochentag|weekday", roh):
        return list(range(5))
    if re.search(r"wochenende|weekend", roh):
        return [5, 6]
    tage: set[int] = set()
    for teil in re.split(r"[,;/&+]|\bund\b|\band\b|\s+", roh):
        teil = teil.strip(" .")
        if not teil or teil in ("jeden", "jede", "immer", "every", "am"):
            continue
        von_bis = teil.split("-")
        namen = [n.strip(" .") for n in von_bis]
        if not all(n in _TAGNAMEN for n in namen) or len(namen) > 2:
            raise ValueError(f"Wochentag „{teil}“ nicht verstanden (z. B. Fr, Mo-Fr, werktags, täglich).")
        if len(namen) == 2:
            a, b = _TAGNAMEN[namen[0]], _TAGNAMEN[namen[1]]
            tage.update((a + i) % 7 for i in range((b - a) % 7 + 1))
        else:
            tage.add(_TAGNAMEN[namen[0]])
    if not tage:
        raise ValueError(f"Wochentage „{angabe}“ nicht verstanden.")
    return sorted(tage)


def _um(tag: date, uhrzeit: str) -> datetime:
    return datetime(tag.year, tag.month, tag.day, int(uhrzeit[:2]), int(uhrzeit[3:5]))


def plan_bauen(zeitpunkt="", uhrzeit="", wochentage=None, monatstag=None, alle_minuten=None, von_uhr="", bis_uhr="",
               *, jetzt: datetime, min_intervall: int = 15) -> dict:
    """Aus den Angaben einen Plan machen. Löst ValueError mit einem verständlichen Text aus."""
    if zeitpunkt and any((uhrzeit, wochentage, monatstag, alle_minuten)):
        raise ValueError("Entweder ein einmaliger Zeitpunkt oder eine Wiederholung, nicht beides.")
    if zeitpunkt:
        t = zeitpunkt_lesen(zeitpunkt)
        if t <= jetzt:
            raise ValueError(f"{fmt_zeit(t)} liegt in der Vergangenheit (jetzt: {fmt_zeit(jetzt)}).")
        return {"typ": "einmal", "zeit": t.strftime(FMT)}
    if alle_minuten:
        minuten = int(alle_minuten)
        if minuten < min_intervall:
            raise ValueError(f"Kürzestes Intervall sind {min_intervall} min (jeder Lauf kostet Tokens).")
        von, bis = uhrzeit_lesen(von_uhr) if von_uhr else "00:00", uhrzeit_lesen(bis_uhr) if bis_uhr else "23:59"
        if von >= bis:
            raise ValueError("Das Zeitfenster muss am selben Tag beginnen und enden (von vor bis).")
        return {"typ": "intervall", "minuten": minuten, "von": von, "bis": bis,
                "tage": tage_lesen(wochentage) or list(range(7))}
    if monatstag:
        tag = int(monatstag)
        if not 1 <= tag <= 31:
            raise ValueError("Der Monatstag muss zwischen 1 und 31 liegen.")
        if not uhrzeit:
            raise ValueError("Für eine monatliche Aufgabe fehlt die Uhrzeit.")
        return {"typ": "monat", "tag": tag, "uhrzeit": uhrzeit_lesen(uhrzeit)}
    if uhrzeit and wochentage:
        return {"typ": "woche", "uhrzeit": uhrzeit_lesen(uhrzeit), "tage": tage_lesen(wochentage)}
    if uhrzeit:                                      # nur eine Uhrzeit: einmalig beim nächsten Mal
        t = _um(jetzt.date(), uhrzeit_lesen(uhrzeit))
        return {"typ": "einmal", "zeit": (t if t > jetzt else t + timedelta(days=1)).strftime(FMT)}
    if wochentage:
        raise ValueError("Für eine wöchentliche Aufgabe fehlt die Uhrzeit.")
    raise ValueError("Es fehlt die Angabe, wann die Aufgabe laufen soll.")


def alarm_plan(sensor: str, name: str, einheit: str, schwelle, richtung="unter", hysterese=0.5,
               min_abstand_min=30) -> dict:
    """Plan eines Sensoralarms. richtung: „unter“ (meldet beim Fallen) oder „ueber“ (meldet beim Steigen)."""
    r = str(richtung or "unter").strip().lower().replace("ü", "ue").replace("ä", "ae")
    if r in ("unter", "faellt", "fallen", "below", "<"):
        r = "unter"
    elif r in ("ueber", "steigt", "steigen", "above", ">"):
        r = "ueber"
    else:
        raise ValueError(f"Richtung „{richtung}“ nicht verstanden – „unter“ oder „über“.")
    try:
        schwelle, hysterese, abstand = float(schwelle), float(hysterese), float(min_abstand_min)
    except (TypeError, ValueError):
        raise ValueError("Schwelle, Hysterese und Mindestabstand müssen Zahlen sein.") from None
    if hysterese < 0 or abstand < 0:
        raise ValueError("Hysterese und Mindestabstand dürfen nicht negativ sein.")
    return {"typ": "alarm", "sensor": str(sensor), "name": name, "einheit": einheit, "schwelle": schwelle,
            "richtung": r, "hysterese": hysterese, "min_abstand_min": abstand}


def alarm_schritt(plan: dict, scharf: bool | None, wert: float) -> tuple[bool, bool]:
    """Ein neuer Messwert → (scharf, auslösen). Gemeldet wird nur der Übergang über die Schwelle; danach wird der Alarm
    erst wieder scharf, wenn der Wert die Schwelle um die Hysterese zurück überschritten hat (kein Flattern)."""
    s, h = plan["schwelle"], plan["hysterese"]
    jenseits = wert < s if plan["richtung"] == "unter" else wert > s
    if jenseits:
        return False, scharf is True
    if scharf is None:                               # erster Wert: nur den Zustand merken
        return True, False
    erholt = wert >= s + h if plan["richtung"] == "unter" else wert <= s - h
    return (True if erholt else scharf), False


def naechster_termin(plan: dict, nach: datetime, bis_datum: str | None = None) -> datetime | None:
    """Der erste Termin strikt nach `nach`; None, wenn keiner mehr kommt oder er hinter bis_datum läge."""
    typ, t = plan["typ"], None
    if typ == "alarm":                               # kein Zeitplan, siehe alarme_pruefen
        return None
    if typ == "einmal":
        z = datetime.strptime(plan["zeit"], FMT)
        t = z if z > nach else None
    elif typ == "woche":
        for i in range(8):
            tag = nach.date() + timedelta(days=i)
            k = _um(tag, plan["uhrzeit"])
            if tag.weekday() in plan["tage"] and k > nach:
                t = k
                break
    elif typ == "monat":
        j, m = nach.year, nach.month
        for _ in range(3):
            tag = min(plan["tag"], calendar.monthrange(j, m)[1])      # 31. im Februar → letzter Februartag
            k = _um(date(j, m, tag), plan["uhrzeit"])
            if k > nach:
                t = k
                break
            j, m = (j + 1, 1) if m == 12 else (j, m + 1)
    elif typ == "intervall":
        schritt = timedelta(minutes=plan["minuten"])
        for i in range(8):                           # Takt startet jeden Tag bei „von“: 08:00, 10:00, 12:00 …
            tag = nach.date() + timedelta(days=i)
            if tag.weekday() not in plan["tage"]:
                continue
            k, ende = _um(tag, plan["von"]), _um(tag, plan["bis"])
            if k <= nach:
                k += schritt * (int((nach - k) / schritt) + 1)
            if k <= ende:
                t = k
                break
    else:
        raise ValueError(f"Unbekannter Plan-Typ {typ!r}")
    if t is not None and bis_datum and t.date().isoformat() > bis_datum:
        return None
    return t


def _tage_text(tage: list[int]) -> str:
    if sorted(tage) == list(range(7)):
        return "täglich"
    if sorted(tage) == list(range(5)):
        return "werktags"
    if len(tage) == 1:
        return f"jeden {WOCHENTAGE[tage[0]]}"
    return ", ".join(WOCHENTAGE[t] for t in sorted(tage))


def plan_text(plan: dict) -> str:
    typ = plan["typ"]
    if typ == "alarm":
        wort = "unter" if plan["richtung"] == "unter" else "über"
        rest = f"Hysterese {plan['hysterese']:g}, Mindestabstand {plan['min_abstand_min']:g} min"
        return f"Alarm: {plan['name']} {wort} {plan['schwelle']:g} {plan['einheit']}".rstrip() + f" (jede Minute, {rest})"
    if typ == "einmal":
        return f"einmalig {fmt_zeit(plan['zeit'])}"
    if typ == "woche":
        return f"{_tage_text(plan['tage'])} um {plan['uhrzeit']}"
    if typ == "monat":
        return f"am {plan['tag']}. jedes Monats um {plan['uhrzeit']}"
    fenster = "" if (plan["von"], plan["bis"]) == ("00:00", "23:59") else f", {plan['von']}–{plan['bis']}"
    tage = "" if len(plan["tage"]) == 7 else f", {_tage_text(plan['tage'])}"
    return f"alle {plan['minuten']} min{tage}{fenster}"


def lauf_prompt(a: dict, faellig: datetime, jetzt_text: str, ziel_text: str) -> str:
    """Die Nachricht an Claude für einen geplanten Lauf. Er beginnt ohne Chatverlauf, also steht hier alles drin."""
    zeilen = [f"[Geplante Aufgabe #{a['nr']} „{a['titel']}“ · Auftraggeber: {a['von_name']} · "
              f"fällig {fmt_zeit(faellig)} · jetzt {jetzt_text}]",
              "Das ist ein automatischer Lauf, gerade wartet niemand auf dich. Führe den Auftrag selbstständig aus und "
              "stelle keine Rückfragen: Triff bei Unklarheiten die vernünftigste Annahme und nenne sie kurz.",
              f"Deine letzte Antwort wird automatisch nach {ziel_text} gepostet. Schreib sie als fertigen Post, ohne "
              "Vorrede und ohne Angebote wie „soll ich …“. Poste dorthin nicht zusätzlich mit kanal_posten.",
              "Behaupte nur, was Werkzeuge dir in diesem Lauf geliefert haben. Kannst du etwas nicht ermitteln, sag das "
              "klar, statt es zu erfinden.",
              "Aktionen mit Bestätigung (Pumpen, SmarAct, Code, Befehle) löst du wie gewohnt aus; sag dann knapp, was "
              "passieren soll. Das System bittet den Auftraggeber um sein „ja“."]
    if len(a.get("ziele", [])) > 1:
        zeilen.append("Bilder und Dateien, die du per Werkzeug postest, erscheinen nur im ersten Ziel; deine Antwort in allen.")
    if a.get("nur_bei_befund"):
        zeilen.append("Gibt es laut Auftrag nichts zu melden, antworte ausschließlich mit [still] – dann wird nichts gepostet.")
    frueher = [e for e in a.get("verlauf", []) if e.get("ok") and e.get("text")]
    if frueher:
        zeilen.append("Deine letzten Ergebnisse dieser Aufgabe (nichts davon wiederholen, sofern der Auftrag nichts "
                      "anderes verlangt):")
        zeilen += [f"- {e['t']}: {e['text']}" for e in frueher]
    zeilen += ["", "Auftrag:", a["auftrag"]]
    return "\n".join(zeilen)


def _voruebergehend(e: Exception) -> bool:
    """API überlastet oder Verbindung weg – einmal neu versuchen lohnt sich. Zeitüberschreitungen nicht (Kosten)."""
    if getattr(e, "status_code", None) in (408, 409, 429, 500, 502, 503, 504, 529):
        return True
    return "Connection" in type(e).__name__


def _fehlertext(e: Exception) -> str:
    return str(e).strip() or type(e).__name__        # TimeoutError hat keinen Text


class Aufgaben:
    def __init__(self, datei: Path, lauf: Callable[[dict, datetime, bool], Awaitable[str | None]],
                 melden: Callable[[str, str], Awaitable[None]], log: Callable[[str], None] = print, *,
                 nachholen_h: float = 6.0, max_laeufe_h: int = 20, takt_s: float = 20.0, wiederholen_s: float = 60.0,
                 jetzt: Callable[[], datetime] = datetime.now):
        self.pfad, self.lauf, self.melden, self.log = Path(datei), lauf, melden, log
        self.nachholen_h, self.max_laeufe_h, self.takt_s = nachholen_h, max_laeufe_h, takt_s
        self.wiederholen_s, self.jetzt = wiederholen_s, jetzt
        self.liste: list[dict] = []
        self.naechste_nr = 1
        self._laufend: set[int] = set()
        self._zeiten: list[float] = []
        self._tasks: set[asyncio.Task] = set()
        self._sem: asyncio.Semaphore | None = None   # Claude-Läufe höchstens zu zweit; erst in der Schleife anlegen
        try:
            daten = json.loads(self.pfad.read_text(encoding="utf-8"))
            self.liste, self.naechste_nr = daten["aufgaben"], int(daten["naechste_nr"])
        except FileNotFoundError:
            pass
        except Exception as e:                       # kaputte Datei nie überschreiben
            neu = self.pfad.with_name(self.pfad.stem + "_neu" + self.pfad.suffix)
            self.log(f"Aufgabenplaner: {self.pfad} nicht lesbar ({e!r}) – schreibe nach {neu}")
            self.pfad = neu
        self._abgebrochen = [a for a in self.liste if a.pop("laeuft_seit", None)]   # Neustart mitten im Lauf

    # ── Speichern ──
    def speichern(self) -> None:
        fd, tmp = tempfile.mkstemp(dir=str(self.pfad.resolve().parent), prefix=".tmp_", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"naechste_nr": self.naechste_nr, "aufgaben": self.liste}, f, indent=1, ensure_ascii=False)
            os.replace(tmp, self.pfad)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    # ── Verwalten ──
    def holen(self, nr) -> dict | None:
        m = re.search(r"\d+", str(nr))
        return next((a for a in self.liste if m and a["nr"] == int(m.group(0))), None)

    def aktive(self, user: str | None = None) -> list[dict]:
        return [a for a in self.liste if a["status"] in ("aktiv", "pausiert") and (user is None or a["von"] == user)]

    def anlegen(self, *, titel: str, auftrag: str, plan: dict, art: str, ziele: list[str], von: str, von_name: str,
                privat: bool, nur_bei_befund: bool = False, bis_datum: str | None = None) -> dict:
        jetzt = self.jetzt()
        alarm = plan["typ"] == "alarm"
        t = naechster_termin(plan, jetzt, bis_datum)
        if t is None and not alarm:
            raise ValueError("Mit diesen Angaben käme kein einziger Lauf zustande (Enddatum prüfen).")
        a = {"nr": self.naechste_nr, "titel": str(titel).strip()[:120], "auftrag": str(auftrag).strip(), "art": art,
             "plan": plan, "bis_datum": bis_datum or None, "ziele": ziele, "von": von, "von_name": von_name,
             "privat": bool(privat), "nur_bei_befund": bool(nur_bei_befund), "status": "aktiv",
             "naechster": t.strftime(FMT) if t else None, "letzter": None, "laeufe": 0, "fehler_in_folge": 0, "verlauf": [],
             "erstellt": jetzt.strftime(FMT)}
        if alarm:
            a["scharf"] = None
        self.naechste_nr += 1
        self.liste.append(a)
        self.speichern()
        return a

    def aendern(self, a: dict, **felder) -> None:
        """Felder setzen und den nächsten Termin neu berechnen, wenn Plan, Enddatum oder Status sich geändert haben."""
        neu_planen = any(k in felder for k in ("plan", "bis_datum", "status"))
        a.update(felder)
        if neu_planen and a["plan"]["typ"] == "alarm":
            a.update(naechster=None, fehler_in_folge=0, scharf=None)    # neu beginnen: erster Wert setzt den Zustand
            for k in ("letzter_ts", "keine_daten_seit", "keine_daten_gemeldet"):
                a.pop(k, None)
        elif neu_planen:
            if a["status"] == "aktiv":
                t = naechster_termin(a["plan"], self.jetzt(), a.get("bis_datum"))
                if t is None:
                    raise ValueError("Mit diesen Angaben käme kein Lauf mehr zustande.")
                a["naechster"] = t.strftime(FMT)
            else:
                a["naechster"] = None
            a["fehler_in_folge"] = 0
        self.speichern()

    def loeschen(self, nr) -> str:
        a = self.holen(nr)
        if not a:
            return f"Aufgabe {nr} gibt es nicht."
        self.liste.remove(a)
        self.speichern()
        return f"Aufgabe #{a['nr']} „{a['titel']}“ gelöscht."

    # ── Sensoralarme ──
    async def alarm_schleife(self, lesen: Callable[[list[str]], Awaitable[dict]],
                             ausloesen: Callable[[dict, float, float], Awaitable[None]]) -> None:
        await asyncio.sleep(min(self.takt_s, 20))
        while True:
            try:
                await self.alarme_pruefen(lesen, ausloesen)
            except Exception as e:
                self.log(f"Sensoralarme: Prüfung fehlgeschlagen ({e!r})")
            await asyncio.sleep(ALARM_TAKT_S)

    async def alarme_pruefen(self, lesen, ausloesen) -> None:
        """lesen(ids) → {id: (Unix-Zeit, Wert)} für alle Sensoren auf einmal; ausloesen(aufgabe, wert, t) postet."""
        aktive = [a for a in self.liste if a["status"] == "aktiv" and a["plan"]["typ"] == "alarm"]
        if not aktive:
            return
        fehler = ""
        try:
            werte = await lesen(sorted({a["plan"]["sensor"] for a in aktive}))
        except Exception as e:
            werte, fehler = {}, _fehlertext(e)
        jetzt = self.jetzt().timestamp()
        geaendert = False
        for a in aktive:
            p, messung = a["plan"], werte.get(a["plan"]["sensor"])
            if messung is None or jetzt - messung[0] > ALARM_MAX_ALTER_S:
                seit = a.setdefault("keine_daten_seit", jetzt)
                if jetzt - seit >= ALARM_KEINE_DATEN_S and not a.get("keine_daten_gemeldet"):
                    a["keine_daten_gemeldet"] = geaendert = True
                    grund = f": {fehler}" if fehler else ""
                    await self._melden(a["von"], f"⚠️ Alarm #{a['nr']} „{a['titel']}“: seit {(jetzt - seit) / 60:.0f} min "
                                                 f"keine aktuellen Werte von {p['name']}{grund}. Solange kann er nicht auslösen.")
                continue
            a.pop("keine_daten_seit", None)
            if a.pop("keine_daten_gemeldet", None):
                geaendert = True
                await self._melden(a["von"], f"✅ Alarm #{a['nr']} „{a['titel']}“: {p['name']} liefert wieder Werte.")
            t, wert = messung
            if a.get("letzter_ts") == t:             # nichts Neues seit der letzten Prüfung
                continue
            a["letzter_ts"], a["letzter_wert"] = t, wert
            scharf, ausloesung = alarm_schritt(p, a.get("scharf"), wert)
            if scharf != a.get("scharf"):
                a["scharf"], geaendert = scharf, True
            if not ausloesung:
                continue
            geaendert = True
            zuletzt = a.get("letzte_meldung")
            if zuletzt and jetzt - zuletzt < p["min_abstand_min"] * 60:
                self.log(f"Alarm #{a['nr']}: ausgelöst bei {wert:g}, aber Mindestabstand noch nicht um – nicht gepostet")
                continue
            a["letzte_meldung"], a["letzter"] = jetzt, self.jetzt().strftime(FMT)
            a["laeufe"] += 1
            eintrag = {"t": self.jetzt().strftime("%d.%m.%Y %H:%M"), "ok": True, "text": f"ausgelöst bei {wert:g} {p['einheit']}".strip()}
            try:
                await ausloesen(a, wert, t)
                self.log(f"Alarm #{a['nr']} „{a['titel']}“ ausgelöst bei {wert:g} {p['einheit']}")
            except Exception as e:
                eintrag.update(ok=False, text=_fehlertext(e)[:VERLAUF_ZEICHEN])
                self.log(f"Alarm #{a['nr']}: Post fehlgeschlagen ({e!r})")
                await self._melden(a["von"], f"⚠️ Alarm #{a['nr']} „{a['titel']}“ hat ausgelöst ({p['name']} = {wert:g} "
                                             f"{p['einheit']}), die Meldung ging aber nicht raus: {_fehlertext(e)}")
            a["verlauf"] = (a["verlauf"] + [eintrag])[-VERLAUF_EINTRAEGE:]
        if geaendert:
            self.speichern()                         # sonst bleibt die Datei unberührt: nicht jede Minute schreiben

    # ── Ablauf ──
    async def schleife(self) -> None:
        await asyncio.sleep(min(self.takt_s, 20))    # Start der Laborratte nicht aufhalten
        while True:
            try:
                await self.pruefen()
            except Exception as e:
                self.log(f"Aufgabenplaner: Prüfung fehlgeschlagen ({e!r})")
            await asyncio.sleep(self.takt_s)

    async def pruefen(self) -> None:
        jetzt = self.jetzt()
        geaendert, starten, hinweise = False, [], []
        abgebrochen, self._abgebrochen = self._abgebrochen, []
        for a in abgebrochen:                        # höchstens einmal: nicht von selbst wiederholen
            geaendert = True
            a["verlauf"] = (a["verlauf"] + [{"t": jetzt.strftime(FMT), "ok": False, "text": "durch Neustart abgebrochen"}])[-VERLAUF_EINTRAEGE:]
            hinweise.append((a["von"], f"⚠️ Der letzte Lauf von Aufgabe #{a['nr']} „{a['titel']}“ wurde durch einen Neustart "
                                       "der Laborratte abgebrochen und nicht wiederholt. Soll er nachgeholt werden, sag "
                                       f"„führe Aufgabe {a['nr']} aus“."))
        for a in self.liste:
            if a["status"] != "aktiv" or not a.get("naechster"):
                continue
            faellig = datetime.strptime(a["naechster"], FMT)
            if faellig > jetzt:
                continue
            geaendert = True
            einmal = a["plan"]["typ"] == "einmal"
            naechster = None if einmal else naechster_termin(a["plan"], jetzt, a.get("bis_datum"))
            a["naechster"] = naechster.strftime(FMT) if naechster else None
            if naechster is None:
                a["status"] = "erledigt"
            spaet = (jetzt - faellig).total_seconds()
            frist_h = EINMAL_NACHHOLEN_H if einmal else self.nachholen_h
            if a["plan"]["typ"] == "intervall":
                frist_h = min(frist_h, a["plan"]["minuten"] / 60)
            if spaet > frist_h * 3600:
                self.log(f"Aufgabe #{a['nr']}: Termin {fmt_zeit(faellig)} verpasst – Laborratte lief da nicht")
                a["verlauf"] = (a["verlauf"] + [{"t": faellig.strftime(FMT), "ok": False, "text": "verpasst"}])[-VERLAUF_EINTRAEGE:]
                if einmal:
                    a["status"] = "verpasst"
                weiter = f" Nächster Lauf: {fmt_zeit(a['naechster'])}." if a["naechster"] else ""
                hinweise.append((a["von"], f"⚠️ Aufgabe #{a['nr']} „{a['titel']}“ wurde nicht ausgeführt: Am "
                                           f"{fmt_zeit(faellig)} lief die Laborratte nicht.{weiter}"))
            elif a["nr"] in self._laufend:
                self.log(f"Aufgabe #{a['nr']}: voriger Lauf ist noch nicht fertig – Termin {fmt_zeit(faellig)} ausgelassen")
            else:
                starten.append((a, faellig, spaet > VERSPAETET_AB_S))
        if geaendert:
            self.speichern()                         # erst speichern, dann starten: höchstens einmal
        for user, text in hinweise:
            await self._melden(user, text)
        for a, faellig, verspaetet in starten:
            self._im_hintergrund(self._ausfuehren(a, faellig, verspaetet))

    def _im_hintergrund(self, coro) -> asyncio.Task:
        t = asyncio.create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        return t

    def jetzt_ausfuehren(self, a: dict, ziele: list[str] | None = None) -> bool:
        """Sofort laufen lassen, Plan bleibt unverändert. Mit `ziele` ist es ein Probelauf: Ausgabe dorthin, kein
        Eintrag im Verlauf. False, wenn sie gerade schon läuft."""
        if a["nr"] in self._laufend:
            return False
        kopie = dict(a, ziele=ziele) if ziele else a
        self._im_hintergrund(self._ausfuehren(kopie, self.jetzt(), False, probe=bool(ziele)))
        return True

    async def _melden(self, user: str, text: str) -> None:
        try:
            await self.melden(user, text)
        except Exception as e:
            self.log(f"Aufgabenplaner: Hinweis an {user} nicht gesendet ({e!r}): {text}")

    def _limit_erreicht(self) -> bool:
        t = time.time()
        self._zeiten = [x for x in self._zeiten if t - x < 3600]
        if len(self._zeiten) >= self.max_laeufe_h:
            return True
        self._zeiten.append(t)
        return False

    async def _ausfuehren(self, a: dict, faellig: datetime, verspaetet: bool, probe: bool = False) -> None:
        nr = a["nr"]
        self._laufend.add(nr)
        if not probe:
            a["laeuft_seit"] = self.jetzt().strftime(FMT)
            self.speichern()
        ergebnis, fehler = None, None
        start = time.time()
        try:
            self._sem = self._sem or asyncio.Semaphore(2)
            async with self._sem:
                if a["art"] != "erinnerung" and self._limit_erreicht():
                    raise RuntimeError(f"Stundenlimit von {self.max_laeufe_h} Läufen erreicht")
                for versuch in (1, 2):
                    try:
                        ergebnis = await self.lauf(a, faellig, verspaetet)
                        break
                    except Exception as e:
                        if versuch == 1 and _voruebergehend(e):
                            self.log(f"Aufgabe #{nr}: {e!r} – neuer Versuch in {self.wiederholen_s:.0f} s")
                            await asyncio.sleep(self.wiederholen_s)
                            continue
                        raise
        except asyncio.CancelledError:
            raise
        except Exception as e:
            fehler = e
        finally:
            self._laufend.discard(nr)
        dauer = time.time() - start
        zeit = self.jetzt().strftime("%d.%m.%Y %H:%M")
        if fehler is not None:
            self.log(f"Aufgabe #{nr} „{a['titel']}“ fehlgeschlagen nach {dauer:.0f} s: {fehler!r}")
        else:
            self.log(f"Aufgabe #{nr} „{a['titel']}“ fertig nach {dauer:.0f} s" + ("" if ergebnis else " (nichts gepostet)"))
        if probe:
            if fehler is not None:
                await self._melden(a["von"], f"⚠️ Probelauf von Aufgabe #{nr} fehlgeschlagen: {_fehlertext(fehler)}")
            return
        a.pop("laeuft_seit", None)
        a["letzter"] = self.jetzt().strftime(FMT)
        a["laeufe"] += 1
        eintrag = {"t": zeit, "ok": fehler is None, "text": (_fehlertext(fehler) if fehler is not None else str(ergebnis or ""))[:VERLAUF_ZEICHEN]}
        a["verlauf"] = (a["verlauf"] + [eintrag])[-VERLAUF_EINTRAEGE:]
        if fehler is None:
            a["fehler_in_folge"] = 0
            self.speichern()
            return
        a["fehler_in_folge"] += 1
        text = f"⚠️ Aufgabe #{nr} „{a['titel']}“ ist fehlgeschlagen: {_fehlertext(fehler)}"
        if a["plan"]["typ"] == "einmal":
            a["status"] = "fehlgeschlagen"
        elif a["fehler_in_folge"] >= FEHLER_BIS_PAUSE and a["status"] == "aktiv":
            a["status"], a["naechster"] = "pausiert", None
            text += f"\nNach {FEHLER_BIS_PAUSE} Fehlern in Folge habe ich sie pausiert."
        self.speichern()
        await self._melden(a["von"], text)
