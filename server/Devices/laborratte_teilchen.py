"""
Teilchenprüfung der Laborratte (v28): Heterodyn-Spektrum auswerten, LIAD-Verlauf lesen, beides zu einem Urteil verbinden.

Reine Logik ohne Slack und ohne Geräte, damit sie sich ohne Labor testen lässt. Die Kriterien folgen LIAD.py:
  • Rauschboden aus dem Spektrum außerhalb von ±200 kHz um f_het, Teilchen-Signal = 10 dB darüber
  • Rauschboden über -50 dB oder Träger weniger als 20 dB über dem Rauschboden: Detektion nicht aussagekräftig
Zusätzlich gegenüber LIAD:
  • mehrere Spuren: Peaks werden im Leistungsmittel gesucht (unterdrückt Rausch-Spitzen ungemittelter FFTs) und müssen
    in mindestens der Hälfte der Spuren an derselben Stelle liegen (kein einzelner Ausreißer)
  • eine Spur, die sich nie ändert, gilt als stehendes Oszi und ergibt kein Urteil
  • Rauschboden je Seitenband als unteres Quantil (verträgt breite Moden, die den größten Teil des Bandes füllen)
  • eine symmetrische z-Mode zählt bei jedem Druck als Signal, abgepumpt entscheidet sie allein
  • Referenzlinien: technische Linien aus einem Leerspektrum werden nicht als Teilchen gezählt
Abgepumpt gilt ein eigenes, eindeutiges Kriterium (v29): die z-Mode, ein Peak mindestens 5 dB über dem Rauschboden bei
50–90 kHz auf beiden Seiten von f_het. Der Boden wird dort lokal bestimmt, weil die Flanke des Trägers hineinreichen kann.
"""
from __future__ import annotations

import io
import re
from datetime import datetime

import numpy as np

SEGMENT_HZ = 200e3
PEAK_ABSTAND_HZ = 5e3
BODEN_QUANTIL = 20
Z_BAND_HZ = (50e3, 90e3)
Z_SCHWELLE_DB = 5.0
Z_TOLERANZ_HZ = 3e3


def spur(daten) -> tuple[np.ndarray, np.ndarray]:
    """Rückgabe von oscilloscope_getFFT → (f in Hz, PSD in dB), ohne ungültige Werte."""
    f, psd = np.asarray(daten[0], dtype=float), np.asarray(daten[1], dtype=float)
    n = min(f.size, psd.size)
    f, psd = f[:n], psd[:n]
    ok = np.isfinite(f) & np.isfinite(psd)
    return f[ok], psd[ok]


def _grundlinie(df: np.ndarray, psd: np.ndarray, aussparung_hz: float) -> np.ndarray:
    """Rauschboden je Seitenband: unteres Quantil, flach; Träger bleibt NaN. Bei einem Teilchen füllen breite Moden den
    größten Teil des Bandes, deshalb nur die untersten Punkte. Eine angepasste Gerade kippte in die Moden und lag 5 dB zu hoch."""
    basis = np.full(df.shape, np.nan)
    for maske in (df < -aussparung_hz, df > aussparung_hz):
        if maske.any():
            basis[maske] = np.percentile(psd[maske], BODEN_QUANTIL)
    return basis


def mittel_spur(spuren: list) -> tuple[np.ndarray, np.ndarray]:
    """Leistungsmittel mehrerer Spuren (dB) auf dem Frequenzraster der letzten Spur."""
    f = spuren[-1][0]
    leistung = [10 ** (np.interp(f, x, y) / 10) for x, y in spuren]
    return f, 10 * np.log10(np.mean(leistung, axis=0))


def _eindeutig(spuren: list) -> list:
    """Exakt gleiche Spuren entfernen: Das Oszi hat dazwischen nicht neu aufgenommen."""
    neu = []
    for f, p in spuren:
        if not any(f.size == g.size and np.array_equal(p, q) for g, q in neu):
            neu.append((f, p))
    return neu


def peaks_finden(f, psd, f_het: float, aussparung_hz: float = 200e3, schwelle_db: float = 10.0,
                 abstand_hz: float = PEAK_ABSTAND_HZ) -> list[dict]:
    """Zusammenhängende Bereiche über der Schwelle → je ein Peak (höchster Punkt), stärkster zuerst."""
    df = f - f_het
    ueber = psd - _grundlinie(df, psd, aussparung_hz)
    idx = np.where(np.isfinite(ueber) & (ueber >= schwelle_db))[0]
    if idx.size == 0:
        return []
    idx = idx[np.argsort(df[idx])]
    gruppen, aktuell = [], [idx[0]]
    for i in idx[1:]:
        if df[i] - df[aktuell[-1]] > abstand_hz:
            gruppen.append(aktuell)
            aktuell = []
        aktuell.append(i)
    gruppen.append(aktuell)
    peaks = []
    for g in gruppen:
        g = np.asarray(g)
        i = g[np.argmax(ueber[g])]
        peaks.append({"f_hz": float(f[i]), "df_khz": float(df[i] / 1e3), "ueber_db": float(ueber[i]),
                      "psd_db": float(psd[i]), "von_hz": float(f[g].min()), "bis_hz": float(f[g].max())})
    return sorted(peaks, key=lambda p: -p["ueber_db"])


def _ueberlappt(p: dict, q: dict, toleranz_hz: float) -> bool:
    return p["von_hz"] - toleranz_hz <= q["bis_hz"] and q["von_hz"] - toleranz_hz <= p["bis_hz"]


def _z_seite(f, psd, f_het: float, seite: int, band, schwelle_db: float, rauschen: float, abstand_hz: float):
    """Peaks im z-Band einer Seite (seite = ±1) über dem lokalen Boden → (Peaks, f im Band, Boden im Band).
    Boden: Medianpegel knapp innerhalb und außerhalb des Bandes, dazwischen linear in log|Δf| (so verläuft eine
    Lorentz-Flanke des Trägers in dB), nie unter dem Rauschboden der Seitenbänder."""
    df = (f - f_het) * seite
    lo, hi = band
    drin = (df >= lo) & (df <= hi)
    if not drin.any():
        return [], f[:0], psd[:0]
    innen, aussen = (df >= 0.6 * lo) & (df < lo), (df > hi) & (df <= 1.45 * hi)
    boden = np.full(int(drin.sum()), rauschen)
    if innen.any() and aussen.any():
        xi, xa = np.log(np.median(df[innen])), np.log(np.median(df[aussen]))
        yi, ya = np.median(psd[innen]), np.median(psd[aussen])
        boden = np.maximum(boden, yi + (ya - yi) * (np.log(df[drin]) - xi) / (xa - xi))
    elif innen.any() or aussen.any():
        boden = np.maximum(boden, np.median(psd[innen | aussen]))
    x, ueber = f[drin], psd[drin] - boden
    idx = np.where(ueber >= schwelle_db)[0]
    peaks, gruppen = [], []
    for i in idx:
        if gruppen and abs(x[i] - x[gruppen[-1][-1]]) <= abstand_hz:
            gruppen[-1].append(i)
        else:
            gruppen.append([i])
    for g in gruppen:
        i = g[int(np.argmax(ueber[g]))]
        peaks.append({"f_hz": float(x[i]), "df_khz": float((x[i] - f_het) / 1e3), "ueber_db": float(ueber[i]),
                      "psd_db": float(psd[drin][i]), "von_hz": float(x[g].min()), "bis_hz": float(x[g].max())})
    return sorted(peaks, key=lambda p: -p["ueber_db"]), x, boden


def z_pruefen(spuren: list, f, psd, f_het: float, rauschen: float, band=Z_BAND_HZ, schwelle_db: float = Z_SCHWELLE_DB,
              toleranz_hz: float = Z_TOLERANZ_HZ, referenz_hz=()) -> dict:
    """Symmetrisches Peak-Paar im z-Band → {"paar": (oben, unten) oder None, "einseitig": [...], "referenz": n}."""
    abstand = max(1.5e3, 2 * float(np.median(np.diff(f)))) if f.size > 1 else 1.5e3
    toleranz = max(toleranz_hz, 1.5 * float(np.median(np.diff(f)))) if f.size > 1 else toleranz_hz
    oben, x_o, b_o = _z_seite(f, psd, f_het, +1, band, schwelle_db, rauschen, abstand)
    unten, x_u, b_u = _z_seite(f, psd, f_het, -1, band, schwelle_db, rauschen, abstand)
    noetig = max(2, (len(spuren) + 1) // 2) if len(spuren) >= 2 else 1

    def in_den_spuren(p, x_band, boden) -> bool:
        treffer = 0
        for x, y in spuren:
            s = (x >= p["von_hz"] - toleranz) & (x <= p["bis_hz"] + toleranz)
            treffer += bool(s.any() and np.max(y[s] - np.interp(x[s], x_band, boden)) >= schwelle_db - 2)
        return treffer >= noetig

    def technisch(p) -> bool:
        return any(abs(p["f_hz"] - r) <= toleranz for r in referenz_hz)

    oben = [p for p in oben if in_den_spuren(p, x_o, b_o)]
    unten = [p for p in unten if in_den_spuren(p, x_u, b_u)]
    paare = []
    for o in oben:
        for u in unten:
            o_von, o_bis = o["von_hz"] - f_het, o["bis_hz"] - f_het
            u_von, u_bis = f_het - u["bis_hz"], f_het - u["von_hz"]          # gespiegelt auf die obere Seite
            if o_von - toleranz <= u_bis and u_von - toleranz <= o_bis:
                paare.append((o, u))
    paare.sort(key=lambda a: -min(a[0]["ueber_db"], a[1]["ueber_db"]))
    echte = [a for a in paare if not (technisch(a[0]) and technisch(a[1]))]
    gepaart = {id(p) for a in paare for p in a}
    return {"paar": echte[0] if echte else None, "alle_paare": paare, "referenz": len(paare) - len(echte),
            "einseitig": [p for p in oben + unten if id(p) not in gepaart and not technisch(p)]}


def spektrum_pruefen(spuren: list, f_het: float, aussparung_hz: float = 200e3, schwelle_db: float = 10.0,
                     traeger_db: float = 20.0, rausch_max_db: float = -50.0, referenz_hz=(),
                     toleranz_hz: float = PEAK_ABSTAND_HZ, abgepumpt: bool = False, z_band=Z_BAND_HZ,
                     z_schwelle_db: float = Z_SCHWELLE_DB, z_toleranz_hz: float = Z_TOLERANZ_HZ) -> dict:
    """status: signal (bestätigte Peaks), leer (Detektion in Ordnung, keine Peaks), unklar (Detektion nicht aussagekräftig)."""
    leer = {"peaks": [], "alle_peaks": [], "spuren": 0}
    if not spuren or not all(len(s[0]) for s in spuren):
        return {**leer, "status": "unklar", "grund": "das Oszi liefert keine Daten"}
    verschieden = _eindeutig(spuren)
    if len(spuren) >= 2 and len(verschieden) < 2:
        return {**leer, "f": spuren[-1][0], "psd": spuren[-1][1], "spuren": 1, "status": "unklar",
                "grund": f"alle {len(spuren)} Oszi-Spuren sind identisch, das Oszi nimmt nicht neu auf"}
    n = len(verschieden)
    f, psd = mittel_spur(verschieden)
    df = f - f_het
    basis = _grundlinie(df, psd, aussparung_hz)
    leer["spuren"], leer["f"], leer["psd"] = n, f, psd
    if not np.isfinite(basis).any():
        return {**leer, "status": "unklar", "grund": "das Spektrum enthält keine Seitenbänder"}
    rauschen = float(np.nanmedian(basis))
    mitte = psd[np.abs(df) <= aussparung_hz]
    traeger = float(mitte.max()) if mitte.size else None
    werte = {**leer, "rauschen_db": rauschen, "traeger_db": traeger}
    if rauschen > rausch_max_db:
        return {**werte, "status": "unklar",
                "grund": f"Rauschboden {rauschen:.0f} dB liegt über {rausch_max_db:.0f} dB, Detektion prüfen"}
    if traeger is None or traeger < rauschen + traeger_db:
        return {**werte, "status": "unklar", "grund": "kein Heterodyn-Träger im Spektrum, Detektion oder LO prüfen"}

    kandidaten = peaks_finden(f, psd, f_het, aussparung_hz, schwelle_db, toleranz_hz)
    noetig = max(2, (n + 1) // 2) if n >= 2 else 1
    bestaetigt = []
    for p in kandidaten:
        treffer = 0
        for x, y in verschieden:
            s = (x >= p["von_hz"] - toleranz_hz) & (x <= p["bis_hz"] + toleranz_hz)
            b = np.interp(x[s], f, basis)
            treffer += bool(s.any() and np.nanmax(y[s] - b) >= schwelle_db - 3)
        if treffer >= noetig:
            bestaetigt.append(p)
    teilchen = [p for p in bestaetigt if not any(abs(p["f_hz"] - r) <= toleranz_hz for r in referenz_hz)]
    z = z_pruefen(verschieden, f, psd, f_het, rauschen, z_band, z_schwelle_db, z_toleranz_hz, referenz_hz)
    z_linien = [p for a in z["alle_paare"] for p in a]
    if not abgepumpt:
        peaks = list(z["paar"] or ()) + teilchen
        return {**werte, "status": "signal" if peaks else "leer", "peaks": peaks, "alle_peaks": z_linien + bestaetigt,
                "grund": "", "referenzlinien": len(bestaetigt) - len(teilchen) + z["referenz"], "kriterium": "allgemein"}
    # Abgepumpt entscheidet allein die symmetrische z-Mode; andere Linien sind nur noch Information
    return {**werte, "status": "signal" if z["paar"] else "leer", "peaks": list(z["paar"] or ()),
            "alle_peaks": z_linien + bestaetigt, "weitere": teilchen, "einseitig": z["einseitig"], "grund": "",
            "referenzlinien": len(bestaetigt) - len(teilchen) + z["referenz"], "kriterium": "z", "z_band": z_band}


def peaks_text(peaks: list[dict], n: int = 5) -> str:
    return ", ".join(f"{p['df_khz']:+.0f} kHz (+{p['ueber_db']:.0f} dB)" for p in peaks[:n])


# ── LIAD-Verlauf ──

_START = re.compile(r"^Starting LIAD", re.I)
_ZWISCHENSTAND = re.compile(r"^\d+ shots? and \d+ flythroughs?\. Total time", re.I)   # bearbeitete Start-Nachricht
_FANG = re.compile(r"^Particle trapped after (\d+) shots? and (\d+) flythroughs?", re.I)
_BEHALTEN = re.compile(r"^Stopping LIAD", re.I)
_WEITER = re.compile(r"^Continuing LIAD", re.I)
_KEIN_FANG = re.compile(r"but no particle trapped", re.I)

LIAD_SQL = ("SELECT CAST(ts AS REAL), text FROM nachrichten WHERE kanal = ? AND (text LIKE 'Starting LIAD%' "
            "OR text LIKE 'Stopping LIAD%' OR text LIKE 'Continuing LIAD%' OR text LIKE 'Particle trapped%' "
            "OR text LIKE '%no particle trapped%' OR text LIKE '% flythrough%Total time%') "
            "ORDER BY CAST(ts AS REAL) DESC LIMIT 200")


def historie_auswerten(ereignisse) -> dict:
    """(Unix-Zeit, Text) der LIAD-Meldungen → zustand: kein_fang | laedt | offen | behalten."""
    h = {"zustand": "kein_fang", "fang_t": None, "schuesse": None, "durchfluege": None, "entscheid_t": None,
         "start_t": None, "verworfen_t": None, "ende_t": None}
    for t, text in sorted(ereignisse, key=lambda e: e[0]):
        text = (text or "").strip()
        m = _FANG.match(text)
        if m:
            h.update(zustand="offen", fang_t=t, schuesse=int(m[1]), durchfluege=int(m[2]), entscheid_t=None)
        elif _BEHALTEN.match(text):
            h.update(zustand="behalten", entscheid_t=t)
        elif _WEITER.match(text):
            h.update(zustand="laedt", verworfen_t=t, fang_t=None, entscheid_t=None)
        elif _KEIN_FANG.search(text):
            h.update(zustand="kein_fang", ende_t=t, fang_t=None, entscheid_t=None)
        elif _START.match(text) or (_ZWISCHENSTAND.match(text) and h["zustand"] != "laedt"):
            h.update(zustand="laedt", start_t=t, fang_t=None, entscheid_t=None, ende_t=None)
    return h


# ── Urteil ──

URTEILE = {
    ("behalten", "signal"): "✅ Teilchen drin",
    ("behalten", "leer"): "⚠️ vermutlich verloren: Fang ist belegt, aber im Spektrum ist kein Signal mehr",
    ("behalten", "unklar"): "❔ Fang ist belegt, live gerade nicht prüfbar",
    ("offen", "signal"): "🟡 frisch gefangen, wartet auf stop oder continue",
    ("offen", "leer"): "⚠️ Fang wurde gemeldet, aber im Spektrum ist kein Signal mehr",
    ("offen", "unklar"): "🟡 Fang wurde gemeldet, live gerade nicht prüfbar",
    ("laedt", "signal"): "🟡 LIAD lädt, gerade Signal im Spektrum (Durchflug oder Teilchen)",
    ("laedt", "leer"): "LIAD lädt, kein Teilchen drin",
    ("laedt", "unklar"): "LIAD lädt, live gerade nicht prüfbar",
    ("kein_fang", "signal"): "❔ Signal im Spektrum, aber kein passender LIAD-Fang "
                             "(technische Linie oder anders geladenes Teilchen)",
    ("kein_fang", "leer"): "Kein Teilchen drin",
    ("kein_fang", "unklar"): "❔ kein LIAD-Fang im Verlauf, live gerade nicht prüfbar",
}


def _zeit(t) -> str:
    return f"{datetime.fromtimestamp(t):%d.%m. %H:%M}"


def live_text(live: dict) -> str:
    """Live-Befund in Worten, ohne Urteil."""
    status = live.get("status", "unklar")
    if status == "unklar":
        t = live.get("grund") or "nicht lesbar"
    elif live.get("kriterium") == "z":
        lo, hi = (x / 1e3 for x in live["z_band"])
        if status == "signal":
            o, u = live["peaks"]
            t = (f"z-Mode symmetrisch bei {o['df_khz']:+.1f} / {u['df_khz']:+.1f} kHz "
                 f"(+{o['ueber_db']:.0f} / +{u['ueber_db']:.0f} dB)")
        else:
            t = f"keine symmetrische z-Mode bei ±{lo:.0f}–{hi:.0f} kHz"
            if live.get("einseitig"):
                t += f", nur einseitig: {peaks_text(live['einseitig'])}"
        if live.get("weitere"):
            t += f"; weitere Linien: {peaks_text(live['weitere'])}"
    elif status == "signal":
        t = f"{len(live['peaks'])} Peak(s): {peaks_text(live['peaks'])}"
    else:
        t = "kein Peak über der Schwelle, Träger da"
    if live.get("referenzlinien"):
        t += f"; {live['referenzlinien']} Referenzlinie(n) ignoriert"
    if live.get("hinweis"):
        t += f"; {live['hinweis']}"
    return t


def lage_text(h: dict, live: dict, liad_laeuft: bool | None = None, name: str = "") -> str:
    """Eine Zeile fürs Laborstatus und Briefing. liad_laeuft None = Prozess nicht prüfbar."""
    zustand = h["zustand"]
    verlauf = []
    if zustand == "laedt" and liad_laeuft is False:      # „Starting LIAD“ steht im Kanal, das Skript läuft aber nicht mehr
        zustand = "kein_fang"
        verlauf.append(f"LIAD seit {_zeit(h['start_t'] or h['verworfen_t'])} gestartet, läuft aber nicht mehr"
                       if h["start_t"] or h["verworfen_t"] else "LIAD läuft nicht mehr")
    elif h["fang_t"]:
        if zustand == "offen" and liad_laeuft is False:
            zustand = "behalten"                         # Skript beendet, also wartet niemand mehr auf stop/continue
        schuss = f" nach {h['schuesse']} Schüssen und {h['durchfluege']} Durchflügen" if h["schuesse"] is not None else ""
        verlauf.append(f"Fang {_zeit(h['fang_t'])}{schuss}")
        if h["entscheid_t"]:
            verlauf.append(f"behalten {_zeit(h['entscheid_t'])}")
        elif liad_laeuft is False:
            verlauf.append("keine Entscheidung, LIAD läuft nicht mehr")
    elif h["verworfen_t"] and zustand == "laedt":
        verlauf.append(f"zuletzt verworfen {_zeit(h['verworfen_t'])}")
    elif zustand == "laedt" and h["start_t"]:
        verlauf.append(f"gestartet {_zeit(h['start_t'])}")
    elif h["ende_t"]:
        verlauf.append(f"letzter Scan ohne Fang, {_zeit(h['ende_t'])}")
    else:
        verlauf.append("kein LIAD-Fang im Kanalverlauf")

    status = live.get("status", "unklar")
    urteil = URTEILE[(zustand, status)]
    if live.get("kriterium") == "z" and status == "signal":
        urteil = "✅ Teilchen drin"                       # die z-Mode ist eindeutig, auch ohne LIAD-Meldung
    teile = [f"Teilchen: {urteil}.", "Verlauf: " + ", ".join(verlauf) + ".", f"Live: {live_text(live)}."]
    if name:
        teile.append(f"Zuletzt vergebener Name: {name}.")
    return " ".join(teile)


# ── Ausgabe ──

def spur_csv(f, psd, f_het: float) -> str:
    zeilen = ["f_Hz,delta_f_kHz,psd_dB"]
    zeilen += [f"{a:.1f},{(a - f_het) / 1e3:.4f},{b:.3f}" for a, b in zip(f, psd)]
    return "\n".join(zeilen) + "\n"


def spektrum_plot(f, psd, f_het: float, peaks: list[dict], titel: str = "") -> bytes:
    from matplotlib.figure import Figure
    fig = Figure(figsize=(8, 3.6), dpi=130)
    ax = fig.subplots()
    x = (f - f_het) / 1e3
    ax.plot(x, psd, lw=0.7)
    for p in peaks[:8]:
        ax.annotate(f"{p['df_khz']:+.0f}", (p["df_khz"], p["psd_db"]), textcoords="offset points", xytext=(0, 5),
                    ha="center", fontsize=7)
    ax.set_xlabel(r"$f - f_\mathrm{het}$ (kHz)")
    ax.set_ylabel("PSD (dB)")
    ax.set_xlim(x.min(), x.max())
    ax.grid(True, alpha=0.3)
    if titel:
        ax.set_title(titel, fontsize=10)
    fig.tight_layout()
    puffer = io.BytesIO()
    fig.savefig(puffer, format="png")
    return puffer.getvalue()
