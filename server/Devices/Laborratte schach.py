"""
laborratte_schach.py – Schach in den Slack-DMs der Laborratte

  • Einladen über die Laborratte („spiel Schach gegen Max“, „Schach gegen dich, Stärke 4“): Die eingeladene
    Person bekommt in ihrer DM Knöpfe zum Annehmen/Ablehnen
  • jede Seite hat in ihrer DM genau EIN Brett: Wer am Zug ist, bekommt es neu gepostet (mit Benachrichtigung),
    bei der anderen Seite wird es an Ort und Stelle aktualisiert; alte Brett-Bilder werden gelöscht
  • Züge über das Menü (alle legalen Züge) oder als Text in der DM: e4, Sf3, exd5, O-O, e8=D, e2e4
    (deutsche und englische Figurenbuchstaben)
  • Remis anbieten/annehmen, Aufgeben; Matt, Patt, Stellungswiederholung, 50-Züge-Regel und
    ungenügendes Material werden automatisch erkannt; am Ende die Partie als PGN
  • gegen die Laborratte: Stockfish (Stärke 1–10, SCHACH_ENGINE), ohne Stockfish eine kleine eingebaute Engine
  • Partien in schach_partien.json – überstehen Neustarts

Benötigt: pip install chess resvg-py   ·   Slack-App: „Interactivity“ einschalten (Socket Mode, keine URL nötig)
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import re
import tempfile
import time
from datetime import datetime
from pathlib import Path

import chess
import chess.engine
import chess.pgn
import chess.svg
from slack_sdk.errors import SlackApiError

try:
    import resvg_py                                   # SVG → PNG; ohne: Brett als Text
except ImportError:
    resvg_py = None

BOT = "BOT"
MAX_PARTIEN = 10                                      # laufende Partien je Person
FIGUR = {"K": "♔", "Q": "♕", "R": "♖", "B": "♗", "N": "♘"}
DEUTSCH = {"D": "Q", "T": "R", "L": "B", "S": "N"}
FIGURNAME = {chess.KING: "König", chess.QUEEN: "Dame", chess.ROOK: "Turm", chess.BISHOP: "Läufer",
             chess.KNIGHT: "Springer", chess.PAWN: "Bauer"}
GRUND = {chess.Termination.CHECKMATE: "Schachmatt", chess.Termination.STALEMATE: "Patt",
         chess.Termination.INSUFFICIENT_MATERIAL: "ungenügendes Material",
         chess.Termination.SEVENTYFIVE_MOVES: "75-Züge-Regel", chess.Termination.FIFTY_MOVES: "50-Züge-Regel",
         chess.Termination.FIVEFOLD_REPETITION: "Stellungswiederholung",
         chess.Termination.THREEFOLD_REPETITION: "Stellungswiederholung"}
FARBEN = {"square light": "#eeeed2", "square dark": "#769656", "square light lastmove": "#f6f669",
          "square dark lastmove": "#baca2b", "margin": "#312e2b", "coord": "#d9d9d9"}
ZUG_MUSTER = re.compile(r"^(?:[KQRBN][a-h]?[1-8]?x?[a-h][1-8]|[a-h](?:x[a-h])?[1-8](?:=[QRBN])?|O-O(?:-O)?"
                        r"|[a-h][1-8][a-h][1-8][qrbn]?)$")
WERT = {chess.PAWN: 1.0, chess.KNIGHT: 3.0, chess.BISHOP: 3.2, chess.ROOK: 5.0, chess.QUEEN: 9.0, chess.KING: 0.0}


def figurine(san: str) -> str:
    return re.sub(r"[KQRBN]", lambda m: FIGUR[m.group()], san)


def text_normalisieren(text: str) -> str:
    t = text.strip().rstrip("!?+#").replace("0-0-0", "O-O-O").replace("0-0", "O-O")
    if t[:1] in DEUTSCH:
        t = DEUTSCH[t[0]] + t[1:]
    t = re.sub(r"([a-h][18])=?([DTLSQRBN])$", lambda m: f"{m.group(1)}={DEUTSCH.get(m.group(2), m.group(2))}", t)
    return t


class Schach:
    def __init__(self, app, datei: Path, *, engine_pfad: str = "", log=print, name_von=None,
                 bot_name: str = "Laborratte", prozess_flags: dict | None = None):
        self.app, self.datei, self.engine_pfad, self.log = app, Path(datei), engine_pfad, log
        self.name_von, self.bot_name, self.prozess_flags = name_von, bot_name, prozess_flags or {}
        self.partien: dict[str, dict] = {}
        self.einladungen: dict[str, dict] = {}
        self.zaehler = 0
        self._dms: dict[str, str] = {}
        self._sperren: dict[str, asyncio.Lock] = {}
        self._laden()

        async def _handler(ack, body):               # ein Handler für alle Knöpfe/Menüs (action_id schach_…)
            await ack()
            try:
                await self._aktion(body)
            except Exception as e:
                self.log(f"Schach: Aktion fehlgeschlagen: {e!r}")
        app.action(re.compile(r"^schach_"))(_handler)

    # ── Speicher ──────────────────────────────────────────────────
    def _laden(self) -> None:
        try:
            d = json.loads(self.datei.read_text(encoding="utf-8"))
            self.partien, self.einladungen, self.zaehler = d.get("partien", {}), d.get("einladungen", {}), d.get("zaehler", 0)
        except FileNotFoundError:
            pass
        except Exception as e:
            self.log(f"Schach: {self.datei} nicht lesbar ({e!r}) – starte leer")

    def _speichern(self) -> None:
        fd, tmp = tempfile.mkstemp(dir=str(self.datei.resolve().parent), prefix=".tmp_", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"partien": self.partien, "einladungen": self.einladungen, "zaehler": self.zaehler},
                      f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.datei)

    def _neue_id(self, praefix: str) -> str:
        self.zaehler += 1
        return f"{praefix}{self.zaehler}"

    def _sperre(self, gid: str) -> asyncio.Lock:
        return self._sperren.setdefault(gid, asyncio.Lock())

    # ── Hilfen ────────────────────────────────────────────────────
    async def _name(self, uid: str) -> str:
        if uid == BOT:
            return self.bot_name
        try:
            return await self.name_von(uid) if self.name_von else uid
        except Exception:
            return uid

    async def _dm(self, uid: str) -> str:
        if uid not in self._dms:
            self._dms[uid] = (await self.app.client.conversations_open(users=uid))["channel"]["id"]
        return self._dms[uid]

    async def _notiz(self, uid: str, text: str) -> None:
        try:
            await self.app.client.chat_postMessage(channel=await self._dm(uid), text=text)
        except Exception as e:
            self.log(f"Schach: Hinweis an {uid} nicht gesendet ({e!r})")

    @staticmethod
    def _brett(p: dict) -> chess.Board:
        board = chess.Board()
        for uci in p["zuege"]:
            board.push(chess.Move.from_uci(uci))
        return board

    @staticmethod
    def _am_zug(p: dict, board: chess.Board | None = None) -> str:
        weiss_am_zug = (len(p["zuege"]) % 2 == 0) if board is None else board.turn == chess.WHITE
        return p["weiss"] if weiss_am_zug else p["schwarz"]

    @staticmethod
    def _gegner(p: dict, uid: str) -> str:
        return p["schwarz"] if p["weiss"] == uid else p["weiss"]

    def _laufende(self, uid: str) -> list[str]:
        return [g for g, p in self.partien.items() if p["status"] == "laeuft" and uid in (p["weiss"], p["schwarz"])]

    # ── Partien anlegen ───────────────────────────────────────────
    async def einladen(self, von: str, an: str, farbe: str = "zufall") -> str:
        if von == an:
            return "Gegen dich selbst geht nicht – lade jemand anderen ein oder spiel gegen mich."
        if any(e["von"] == von and e["an"] == an for e in self.einladungen.values()):
            return f"Eine Einladung an {await self._name(an)} ist schon unterwegs."
        if len(self._laufende(von)) >= MAX_PARTIEN:
            return f"Du hast schon {MAX_PARTIEN} laufende Partien."
        farbe_von = farbe if farbe in ("weiss", "schwarz") else random.choice(["weiss", "schwarz"])
        eid = self._neue_id("E")
        name_von, name_an = await self._name(von), await self._name(an)
        kanal = await self._dm(an)
        text = (f"♟ *{name_von}* lädt dich zu einer Partie Schach ein – du spielst "
                f"*{'Schwarz' if farbe_von == 'weiss' else 'Weiß'}*.")
        r = await self.app.client.chat_postMessage(channel=kanal, text=f"♟ {name_von} lädt dich zum Schach ein", blocks=[
            {"type": "section", "text": {"type": "mrkdwn", "text": text}},
            {"type": "actions", "elements": [
                {"type": "button", "action_id": "schach_einladung_annehmen", "style": "primary", "value": eid,
                 "text": {"type": "plain_text", "text": "Annehmen"}},
                {"type": "button", "action_id": "schach_einladung_ablehnen", "value": eid,
                 "text": {"type": "plain_text", "text": "Ablehnen"}}]}])
        self.einladungen[eid] = {"von": von, "an": an, "farbe_von": farbe_von, "kanal": kanal, "ts": r["ts"],
                                 "zeit": time.time()}
        self._speichern()
        self.log(f"Schach: Einladung {eid} {name_von} → {name_an}")
        return (f"Einladung an {name_an} ist raus (du spielst {'Weiß' if farbe_von == 'weiss' else 'Schwarz'}). "
                "Sobald sie angenommen ist, kommt das Brett in deine DM mit mir.")

    async def partie_gegen_bot(self, uid: str, farbe: str = "zufall", staerke: int = 5) -> str:
        if len(self._laufende(uid)) >= MAX_PARTIEN:
            return f"Du hast schon {MAX_PARTIEN} laufende Partien."
        farbe = farbe if farbe in ("weiss", "schwarz") else random.choice(["weiss", "schwarz"])
        staerke = min(max(int(staerke or 5), 1), 10)
        gid = await self._partie_anlegen(uid if farbe == "weiss" else BOT, BOT if farbe == "weiss" else uid, staerke)
        await self._anzeigen(gid, neu={uid})
        if farbe == "schwarz":
            asyncio.create_task(self._bot_zieht(gid))
        return (f"Partie gegen mich gestartet (du spielst {'Weiß' if farbe == 'weiss' else 'Schwarz'}, Stärke "
                f"{staerke}/10) – das Brett ist in deiner DM mit mir.")

    async def _partie_anlegen(self, weiss: str, schwarz: str, staerke: int | None = None) -> str:
        gid = self._neue_id("S")
        self.partien[gid] = {"weiss": weiss, "schwarz": schwarz, "zuege": [], "san": [], "status": "laeuft",
                             "remis": None, "staerke": staerke, "ergebnis": "*", "ergebnis_text": "",
                             "namen": {u: await self._name(u) for u in (weiss, schwarz)},
                             "nachrichten": {}, "start": datetime.now().isoformat(timespec="seconds")}
        self._speichern()
        self.log(f"Schach: Partie {gid} {self.partien[gid]['namen'][weiss]} – {self.partien[gid]['namen'][schwarz]}")
        return gid

    async def _einladung_antwort(self, uid: str, eid: str, annehmen: bool) -> None:
        e = self.einladungen.get(eid)
        if not e or e["an"] != uid:
            return
        del self.einladungen[eid]
        self._speichern()
        name_von, name_an = await self._name(e["von"]), await self._name(uid)
        antwort = "✅ Angenommen – das Brett kommt gleich." if annehmen else "Abgelehnt."
        try:
            await self.app.client.chat_update(channel=e["kanal"], ts=e["ts"], text=antwort, blocks=[
                {"type": "section", "text": {"type": "mrkdwn", "text": f"♟ Einladung von *{name_von}*: {antwort}"}}])
        except Exception as ex:
            self.log(f"Schach: Einladung {eid} nicht aktualisiert ({ex!r})")
        if not annehmen:
            await self._notiz(e["von"], f"♟ {name_an} hat deine Schach-Einladung abgelehnt.")
            return
        weiss, schwarz = (e["von"], uid) if e["farbe_von"] == "weiss" else (uid, e["von"])
        gid = await self._partie_anlegen(weiss, schwarz)
        await self._anzeigen(gid, neu={weiss, schwarz})

    # ── Ziehen ────────────────────────────────────────────────────
    def _ziehen(self, p: dict, board: chess.Board, zug: chess.Move) -> None:
        p["san"].append(board.san(zug))
        board.push(zug)
        p["zuege"].append(zug.uci())
        p["remis"] = None                             # ein offenes Remisangebot verfällt mit dem Zug

    def _ende_pruefen(self, p: dict, board: chess.Board) -> bool:
        o = board.outcome(claim_draw=True)
        if not o:
            return False
        grund = GRUND.get(o.termination, "Partieende")
        if o.winner is None:
            self._beenden(p, "1/2-1/2", f"½–½ Remis ({grund})")
        else:
            sieger = p["weiss"] if o.winner == chess.WHITE else p["schwarz"]
            self._beenden(p, "1-0" if o.winner == chess.WHITE else "0-1", f"{grund} – {p['namen'][sieger]} gewinnt 🎉")
        return True

    def _beenden(self, p: dict, ergebnis: str, text: str) -> None:
        p.update(status="beendet", ergebnis=ergebnis, ergebnis_text=text, remis=None,
                 ende=datetime.now().isoformat(timespec="seconds"))

    async def zug(self, gid: str, uid: str, uci: str) -> str:
        """Leerer String = gezogen; sonst der Grund."""
        async with self._sperre(gid):
            p = self.partien.get(gid)
            if not p or p["status"] != "laeuft":
                return "Diese Partie läuft nicht mehr."
            board = self._brett(p)
            if self._am_zug(p, board) != uid:
                return "Du bist gerade nicht am Zug."
            try:
                zug = chess.Move.from_uci(uci)
            except ValueError:
                return "Ungültiger Zug."
            if zug not in board.legal_moves:
                return "Der Zug ist in dieser Stellung nicht möglich."
            self._ziehen(p, board, zug)
            self._ende_pruefen(p, board)
            await self._anzeigen(gid, neu={self._am_zug(p, board)})
            if p["status"] == "laeuft" and self._am_zug(p, board) == BOT:
                asyncio.create_task(self._bot_zieht(gid))
        return ""

    async def text_zug(self, uid: str, text: str) -> bool:
        """Zug als Textnachricht in der DM. True = als Schachzug behandelt (dann nicht an Claude weitergeben)."""
        t = text_normalisieren(text or "")
        if not t or not ZUG_MUSTER.match(t):
            return False
        laufend = self._laufende(uid)
        if not laufend:
            return False
        am_zug = [g for g in laufend if self._am_zug(self.partien[g]) == uid]
        if not am_zug:
            await self._notiz(uid, "♟ Du bist gerade in keiner Partie am Zug.")
            return True
        if len(am_zug) > 1:
            await self._notiz(uid, "♟ Du bist in mehreren Partien am Zug – bitte über das Menü am jeweiligen Brett ziehen.")
            return True
        board = self._brett(self.partien[am_zug[0]])
        try:
            zug = board.parse_san(t)
        except ValueError:
            try:
                zug = chess.Move.from_uci(t.lower())
                zug = zug if zug in board.legal_moves else None
            except ValueError:
                zug = None
        if zug is None:
            await self._notiz(uid, f"♟ „{text.strip()}“ geht in dieser Stellung nicht.")
            return True
        if fehler := await self.zug(am_zug[0], uid, zug.uci()):
            await self._notiz(uid, f"♟ {fehler}")
        return True

    async def aufgeben(self, gid: str, uid: str) -> None:
        async with self._sperre(gid):
            p = self.partien.get(gid)
            if not p or p["status"] != "laeuft" or uid not in (p["weiss"], p["schwarz"]):
                return
            gegner = self._gegner(p, uid)
            self._beenden(p, "0-1" if uid == p["weiss"] else "1-0",
                          f"{p['namen'][uid]} hat aufgegeben – {p['namen'][gegner]} gewinnt 🎉")
            await self._anzeigen(gid, neu={gegner})

    async def remis_anbieten(self, gid: str, uid: str) -> None:
        async with self._sperre(gid):
            p = self.partien.get(gid)
            if not p or p["status"] != "laeuft" or uid not in (p["weiss"], p["schwarz"]) or p["remis"]:
                return
            p["remis"] = uid
            await self._anzeigen(gid, neu={self._gegner(p, uid)})

    async def remis_antwort(self, gid: str, uid: str, annehmen: bool) -> None:
        async with self._sperre(gid):
            p = self.partien.get(gid)
            if not p or p["status"] != "laeuft" or not p["remis"] or p["remis"] == uid:
                return
            anbieter = p["remis"]
            if annehmen:
                self._beenden(p, "1/2-1/2", "½–½ Remis (vereinbart)")
            else:
                p["remis"] = None
                await self._notiz(anbieter, f"♟ {p['namen'][uid]} hat dein Remisangebot abgelehnt.")
            await self._anzeigen(gid, neu={anbieter} if annehmen else set())

    async def _aktion(self, body: dict) -> None:
        uid = body["user"]["id"]
        a = body["actions"][0]
        aid = a["action_id"]
        wert = (a.get("selected_option") or {}).get("value") or a.get("value") or ""
        if aid in ("schach_einladung_annehmen", "schach_einladung_ablehnen"):
            await self._einladung_antwort(uid, wert, aid.endswith("annehmen"))
            return
        gid, _, uci = wert.partition("|")
        if aid == "schach_zug":
            if fehler := await self.zug(gid, uid, uci):
                await self._notiz(uid, f"♟ {fehler}")
                if gid in self.partien:
                    await self._anzeigen(gid)          # veraltetes Menü (Doppelklick) auffrischen
        elif aid == "schach_aufgeben":
            await self.aufgeben(gid, uid)
        elif aid == "schach_remis":
            await self.remis_anbieten(gid, uid)
        elif aid in ("schach_remis_annehmen", "schach_remis_ablehnen"):
            await self.remis_antwort(gid, uid, aid.endswith("annehmen"))

    # ── Laborratte zieht ──────────────────────────────────────────
    async def _bot_zieht(self, gid: str) -> None:
        async with self._sperre(gid):
            p = self.partien.get(gid)
            if not p or p["status"] != "laeuft":
                return
            board = self._brett(p)
            if self._am_zug(p, board) != BOT:
                return
            try:
                zug = await asyncio.to_thread(self._engine_zug, board.copy(), p.get("staerke") or 5)
            except Exception as e:
                self.log(f"Schach: Engine-Fehler ({e!r}) – ziehe zufällig")
                zug = random.choice(list(board.legal_moves))
            self._ziehen(p, board, zug)
            self._ende_pruefen(p, board)
            mensch = p["weiss"] if p["schwarz"] == BOT else p["schwarz"]
            await self._anzeigen(gid, neu={mensch})

    def _engine_zug(self, board: chess.Board, staerke: int) -> chess.Move:
        if self.engine_pfad:
            try:
                with chess.engine.SimpleEngine.popen_uci(self.engine_pfad, **self.prozess_flags) as eng:
                    eng.configure({"Skill Level": [0, 1, 3, 5, 7, 9, 12, 15, 18, 20][staerke - 1], "Threads": 1,
                                   "Hash": 16})
                    return eng.play(board, chess.engine.Limit(time=0.05 + 0.05 * staerke)).move
            except Exception as e:
                self.log(f"Schach: Stockfish nicht nutzbar ({e!r}) – nehme die eingebaute Engine")
        return self._mini_engine(board, staerke)

    def _mini_engine(self, board: chess.Board, staerke: int) -> chess.Move:
        """Kleine Alpha-Beta-Suche über Material – für den Fall ohne Stockfish."""
        tiefe = 1 if staerke <= 3 else 2 if staerke <= 7 else 3
        rauschen = 0.4 * (10 - staerke) / 9           # Stärke 10: kein Zufall

        def bewerten(b: chess.Board) -> float:
            if b.is_checkmate():
                return -1000.0
            if b.is_stalemate() or b.is_insufficient_material():
                return 0.0
            wert, eroeffnung = 0.0, len(b.move_stack) < 50
            for feld, f in b.piece_map().items():
                datei, reihe = chess.square_file(feld), chess.square_rank(feld)
                zentrum = 3.5 - max(abs(datei - 3.5), abs(reihe - 3.5))          # 0 (Rand) … 3 (Mitte)
                w = WERT[f.piece_type]
                if f.piece_type in (chess.KNIGHT, chess.BISHOP):
                    w += 0.08 * zentrum                                          # Leichtfiguren ins Zentrum
                elif f.piece_type == chess.PAWN and 2 <= datei <= 5:
                    w += 0.05 * (reihe if f.color == chess.WHITE else 7 - reihe)  # Zentrumsbauern vor
                elif f.piece_type == chess.KING and eroeffnung:
                    w -= 0.1 * zentrum                                           # König in Sicherheit
                elif f.piece_type in (chess.ROOK, chess.QUEEN) and eroeffnung and len(b.move_stack) < 16:
                    w -= 0.05 * (reihe if f.color == chess.WHITE else 7 - reihe)  # Schwerfiguren nicht zu früh raus
                wert += w if f.color == b.turn else -w
            return wert

        def sortiert(b: chess.Board):
            return sorted(b.legal_moves, key=lambda m: (not b.is_capture(m), not b.gives_check(m)))

        def negamax(b: chess.Board, t: int, alpha: float, beta: float) -> float:
            if t == 0 or not any(b.generate_legal_moves()):
                return bewerten(b)
            bester = -1e9
            for m in sortiert(b):
                b.push(m)
                wert = -negamax(b, t - 1, -beta, -alpha)
                b.pop()
                bester, alpha = max(bester, wert), max(alpha, wert)
                if alpha >= beta:
                    break
            return bester

        kandidaten = []
        for m in sortiert(board):
            board.push(m)
            kandidaten.append((-negamax(board, tiefe - 1, -1e9, 1e9) + random.uniform(0, rauschen), m))
            board.pop()
        return max(kandidaten, key=lambda x: x[0])[1]

    # ── Anzeige: ein Brett je Person, wer am Zug ist bekommt es neu ──
    @staticmethod
    def _png(board: chess.Board, weiss_unten: bool) -> bytes:
        letzter = board.peek() if board.move_stack else None
        svg = chess.svg.board(board, orientation=chess.WHITE if weiss_unten else chess.BLACK, lastmove=letzter,
                              check=board.king(board.turn) if board.is_check() else None, size=640,
                              coordinates=True, colors=FARBEN)
        return bytes(resvg_py.svg_to_bytes(svg_string=svg, width=640))

    def _blocks(self, gid: str, uid: str, datei: str | None, board: chess.Board) -> tuple[list, str]:
        p = self.partien[gid]
        gegner = self._gegner(p, uid)
        ng = p["namen"][gegner]
        laeuft = p["status"] == "laeuft"
        am_zug = laeuft and self._am_zug(p, board) == uid
        letzter = figurine(p["san"][-1]) if p["san"] else ""
        letzter_von_gegner = bool(p["san"]) and self._am_zug(p, board) == uid

        if not laeuft:
            status, kurz = f"*{p['ergebnis_text']}*", f"♟ {p['ergebnis_text']}"
        elif am_zug:
            status = "*Du bist am Zug.*" + (" ⚠️ Schach!" if board.is_check() else "")
            if letzter_von_gegner:
                status += f" {ng} zog {letzter}."
            kurz = f"♟ {ng} zog {letzter} – du bist am Zug" if letzter_von_gegner else "♟ Du bist am Zug"
        else:
            status = (f"Du hast {letzter} gezogen. " if letzter else "") + \
                     (f"{ng} denkt nach …" if gegner == BOT else f"Warte auf {ng} …")
            kurz = f"♟ Schach gegen {ng}"
        if laeuft and p["remis"] == gegner:
            status += f"\n🤝 {ng} bietet Remis an."
        elif laeuft and p["remis"] == uid:
            status += "\n🤝 Remis angeboten – warte auf Antwort."

        nw, ns = p["namen"][p["weiss"]], p["namen"][p["schwarz"]]
        staerke = f" · Stärke {p['staerke']}/10" if BOT in (p["weiss"], p["schwarz"]) and p.get("staerke") else ""
        blocks = [{"type": "section", "text": {"type": "mrkdwn",
                                               "text": f"*♟ {nw} (Weiß) – {ns} (Schwarz)*{staerke}\n{status}"}}]
        if datei:
            blocks.append({"type": "image", "block_id": f"brett_{gid}_{len(p['zuege'])}_{int(time.time())}",
                           "slack_file": {"id": datei}, "alt_text": f"Schachbrett nach {len(p['zuege'])} Halbzügen"})
        else:
            unten = chess.WHITE if p["weiss"] == uid else chess.BLACK
            blocks.append({"type": "section", "text": {"type": "mrkdwn", "text":
                           "```" + board.unicode(empty_square="·", orientation=unten) + "```"}})
        if p["san"]:
            paare = [f"{i // 2 + 1}. {figurine(p['san'][i])}" + (f" {figurine(p['san'][i + 1])}" if i + 1 < len(p["san"]) else "")
                     for i in range(0, len(p["san"]), 2)]
            blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text":
                           ("… " if len(paare) > 8 else "") + "   ".join(paare[-8:])}]})

        elemente = []
        if am_zug:
            gruppen: dict[int, list] = {}
            for zug in board.legal_moves:
                gruppen.setdefault(board.piece_type_at(zug.from_square), []).append(zug)
            option_gruppen, anzahl = [], 0
            for typ in (chess.PAWN, chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN, chess.KING):
                optionen = []
                for zug in sorted(gruppen.get(typ, []), key=lambda m: board.san(m)):
                    if anzahl < 100:                  # Slack-Grenze: 100 Einträge pro Menü
                        optionen.append({"text": {"type": "plain_text", "text": figurine(board.san(zug))},
                                         "value": f"{gid}|{zug.uci()}"})
                        anzahl += 1
                if optionen:
                    option_gruppen.append({"label": {"type": "plain_text", "text": FIGURNAME[typ]},
                                           "options": optionen})
            elemente.append({"type": "static_select", "action_id": "schach_zug", "option_groups": option_gruppen,
                             "placeholder": {"type": "plain_text", "text": "Zug wählen"}})
        if laeuft and p["remis"] == gegner:
            elemente += [{"type": "button", "action_id": "schach_remis_annehmen", "style": "primary", "value": gid,
                          "text": {"type": "plain_text", "text": "Remis annehmen"}},
                         {"type": "button", "action_id": "schach_remis_ablehnen", "value": gid,
                          "text": {"type": "plain_text", "text": "Remis ablehnen"}}]
        elif laeuft and not p["remis"] and gegner != BOT:
            elemente.append({"type": "button", "action_id": "schach_remis", "value": gid,
                             "text": {"type": "plain_text", "text": "Remis anbieten"}})
        if laeuft:
            elemente.append({"type": "button", "action_id": "schach_aufgeben", "style": "danger", "value": gid,
                             "text": {"type": "plain_text", "text": "Aufgeben"},
                             "confirm": {"title": {"type": "plain_text", "text": "Wirklich aufgeben?"},
                                         "text": {"type": "plain_text", "text": f"Die Partie gegen {ng} ist dann verloren."},
                                         "confirm": {"type": "plain_text", "text": "Aufgeben"},
                                         "deny": {"type": "plain_text", "text": "Weiterspielen"}}})
        if elemente:
            blocks.append({"type": "actions", "block_id": f"aktion_{gid}_{len(p['zuege'])}_{int(time.time())}",
                           "elements": elemente})
        if not laeuft:
            spiel = chess.pgn.Game.from_board(board)
            spiel.headers.update(Event="Laborratte-Schach", White=nw, Black=ns, Result=p["ergebnis"],
                                 Date=p["start"][:10].replace("-", "."))
            pgn = str(spiel)
            blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": "PGN:\n```" + pgn[:2800] + "```"}})
        return blocks, kurz

    async def _senden(self, kanal: str, blocks: list, text: str, ts: str | None = None) -> str:
        for versuch in range(5):                      # frisch hochgeladene Bilder brauchen kurz, bis Slack sie kennt
            try:
                if ts:
                    return (await self.app.client.chat_update(channel=kanal, ts=ts, blocks=blocks, text=text))["ts"]
                return (await self.app.client.chat_postMessage(channel=kanal, blocks=blocks, text=text))["ts"]
            except SlackApiError as e:
                if e.response.get("error") not in ("invalid_blocks", "invalid_blocks_format") or versuch == 4:
                    raise
                await asyncio.sleep(0.5 * 2 ** versuch)
        raise RuntimeError("nicht gesendet")

    async def _anzeigen(self, gid: str, neu: set | None = None) -> None:
        """Bretter beider Personen auffrischen. `neu`: diese bekommen das Brett neu gepostet (Benachrichtigung)."""
        p = self.partien[gid]
        board = self._brett(p)
        for farbe in ("weiss", "schwarz"):
            uid = p[farbe]
            if uid == BOT:
                continue
            alt = p["nachrichten"].get(uid, {})
            kanal = alt.get("kanal") or await self._dm(uid)
            datei = None
            if resvg_py is not None:
                try:
                    png = await asyncio.to_thread(self._png, board, farbe == "weiss")
                    r = await self.app.client.files_upload_v2(file=png, filename=f"schach_{gid}.png", title="Schachbrett")
                    datei = (r.get("file") or (r.get("files") or [{}])[0]).get("id")
                except Exception as e:
                    self.log(f"Schach: Brett-Bild nicht hochgeladen ({e!r}) – zeige Text")
            blocks, kurz = self._blocks(gid, uid, datei, board)
            neu_posten = uid in (neu or set()) or not alt.get("ts")
            try:
                ts = await self._senden(kanal, blocks, kurz, None if neu_posten else alt["ts"])
            except Exception as e:                    # Bild klappt nicht → Brett als Text
                self.log(f"Schach: Brett mit Bild nicht gesendet ({e!r}) – zeige Text")
                blocks, kurz = self._blocks(gid, uid, None, board)
                ts = await self._senden(kanal, blocks, kurz, None if neu_posten else alt["ts"])
            if neu_posten and alt.get("ts"):
                try:
                    await self.app.client.chat_delete(channel=kanal, ts=alt["ts"])
                except Exception:
                    pass
            if alt.get("datei") and alt["datei"] != datei:
                try:
                    await self.app.client.files_delete(file=alt["datei"])
                except Exception:
                    pass
            p["nachrichten"][uid] = {"kanal": kanal, "ts": ts, "datei": datei}
        self._speichern()

    # ── Übersicht ─────────────────────────────────────────────────
    def uebersicht(self, uid: str) -> str:
        zeilen = []
        for gid in self._laufende(uid):
            p = self.partien[gid]
            dran = "du bist am Zug" if self._am_zug(p) == uid else f"{p['namen'][self._gegner(p, uid)]} ist am Zug"
            zeilen.append(f"{gid}: {p['namen'][p['weiss']]} – {p['namen'][p['schwarz']]}, Zug {len(p['zuege']) // 2 + 1}, {dran}")
        for e in self.einladungen.values():
            if uid in (e["von"], e["an"]):
                zeilen.append(f"offene Einladung: {'von dir' if e['von'] == uid else 'an dich'}")
        fertig = [p for p in self.partien.values() if p["status"] == "beendet" and uid in (p["weiss"], p["schwarz"])]
        if fertig:
            siege = sum(1 for p in fertig if (p["ergebnis"] == "1-0" and p["weiss"] == uid)
                        or (p["ergebnis"] == "0-1" and p["schwarz"] == uid))
            remis = sum(1 for p in fertig if p["ergebnis"] == "1/2-1/2")
            zeilen.append(f"Bilanz: {siege} Siege, {remis} Remis, {len(fertig) - siege - remis} Niederlagen")
        return "\n".join(zeilen) or "Keine laufenden Partien und keine offenen Einladungen."
