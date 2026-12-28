"""Vérifie chaque analyse après 1 heure, 1 jour et 3 jours : le cours est-il allé dans le sens annoncé ?

Les cours restent dans la base chiffrée. Seuls « bon », « mauvais » et les taux de réussite sont publiés.
Bourse fermée à l'échéance : c'est le premier cours suivant qui compte.
Le même pari (même actif, même sens) refait à moins de 3 heures d'écart compte une seule fois.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import lanceur
import suivi
from db import get_connection, init_db

STEPS = {"1h": timedelta(hours=1), "1j": timedelta(days=1), "3j": timedelta(days=3)}
GOOD, BAD, IMPOSSIBLE = "bon", "mauvais", "impossible"
SETTLED = timedelta(minutes=20)  # free quotes arrive late: a bar is final only after this margin
GIVE_UP = timedelta(days=10)
MAX_SYMBOLS = 12  # per run
SAME_BET = timedelta(hours=3)
AIS = (("Gemini", "gemini"), ("Qwen", "groq"), ("GPT-OSS", "ia3"))
GROUPS = ("Signaux", "À temps, sans signal", "Sources à l'essai", "Études hors délai")
PATH = Path(__file__).resolve().parent / "historique" / "reussite.json"


def register(conn) -> None:
    """One check per opinion and per step: the common verdict of the AIs, and each AI alone."""
    for r in conn.execute("SELECT * FROM signals WHERE is_test = 0 AND id NOT IN (SELECT signal_id FROM verifications)").fetchall():
        opinions = [("accord", r["symbol"], r["direction"])] if r["vote"] else []
        opinions += [(name, r[f"{key}_actif"], r[f"{key}_direction"]) for name, key in AIS]
        created = datetime.fromisoformat(r["created_at_utc"])
        for who, symbol, direction in opinions:
            if symbol and symbol != "AUCUN" and direction in ("hausse", "baisse"):
                conn.executemany(
                    "INSERT OR IGNORE INTO verifications (signal_id, qui, echeance, symbol, direction, depart_utc, prevu_utc) VALUES (?,?,?,?,?,?,?)",
                    [(r["id"], who, step, symbol, direction, r["created_at_utc"], (created + wait).isoformat()) for step, wait in STEPS.items()])
    conn.commit()


def judge(direction: str, created: datetime, due: datetime, bars: list[suivi.Bar], now: datetime) -> tuple[str, float, float] | None:
    """Compare the price at the analysis with the first final price at or after the due time. None: not known yet."""
    before = [b for b in bars if b[0] + b[1] <= created]
    after = next((b for b in bars if b[0] + b[1] >= due and b[0] > created), None)
    if after is None or after[0] + after[1] + SETTLED > now:
        return None
    if not before:
        return IMPOSSIBLE, 0.0, after[4]
    start, end = before[-1][4], after[4]
    move = end - start if direction == "hausse" else start - end
    return (GOOD if move > 0 else BAD), start, end  # an unchanged price is not a success


def check(now: datetime | None = None) -> tuple[int, int]:
    """Return (opinions checked, symbols without quotes)."""
    now = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    conn = get_connection(lanceur.DB_PATH)
    try:
        init_db(conn)
        register(conn)
        # Not known yet (closed market, network): once an hour is enough, since past bars stay available.
        ready = conn.execute(
            "SELECT * FROM verifications WHERE resultat IS NULL AND prevu_utc <= ? AND COALESCE(essai_utc, '') <= ? "
            "ORDER BY COALESCE(essai_utc, ''), prevu_utc",
            ((now - SETTLED).isoformat(), (now - timedelta(hours=1)).isoformat())).fetchall()
        done = failed = 0
        for symbol in list(dict.fromkeys(r["symbol"] for r in ready))[:MAX_SYMBOLS]:
            try:
                bars = suivi.fetch_bars(symbol, "1mo", (("5m", 5),))
            except Exception:
                bars, failed = [], failed + 1
            for r in (r for r in ready if r["symbol"] == symbol):
                due = datetime.fromisoformat(r["prevu_utc"])
                found = judge(r["direction"], datetime.fromisoformat(r["depart_utc"]), due, bars, now)
                if found is None and now - due > GIVE_UP:
                    found = IMPOSSIBLE, None, None
                result, start, end = found or (None, None, None)
                done += result in (GOOD, BAD)
                conn.execute("UPDATE verifications SET resultat = ?, cours_depart = ?, cours_fin = ?, essai_utc = ? "
                             "WHERE signal_id = ? AND qui = ? AND echeance = ?",
                             (result, start, end, now.isoformat(), r["signal_id"], r["qui"], r["echeance"]))
        conn.commit()
        return done, failed
    finally:
        conn.close()


def group_of(row) -> str:
    if row["mode"]:
        return GROUPS[2] if row["mode"] == "essai" else GROUPS[3]
    return GROUPS[0] if row["status"] == "signal" else GROUPS[1]


def distinct(rows: list) -> list:
    """Keep one bet when the same asset and direction come back within 3 hours of the bet already kept.

    Compared per opinion, group and step, oldest first: a study never hides a signal. A bet that cannot be checked
    does not count, so it hides nothing. The kept bet is the first one, chosen without looking at its result.
    """
    kept, last = [], {}
    for r in sorted((r for r in rows if r["resultat"] != IMPOSSIBLE), key=lambda r: (r["depart_utc"], r["signal_id"])):
        key = r["qui"], group_of(r), r["echeance"], r["symbol"], r["direction"]
        start = datetime.fromisoformat(r["depart_utc"])
        if key not in last or start - last[key] >= SAME_BET:
            last[key] = start
            kept.append(r)
    return kept


def rates() -> dict:
    """Good answers and number of checks, never mixed between groups, repeated bets counted once. No price."""
    empty = lambda: {step: [0, 0] for step in STEPS}
    groups, ais = {g: empty() for g in GROUPS}, {name: empty() for name, _ in AIS}
    waiting = 0
    for r in distinct(lanceur.query("SELECT v.*, s.mode, s.status FROM verifications v JOIN signals s ON s.id = v.signal_id WHERE s.is_test = 0")):
        if r["resultat"] is None:
            waiting += r["qui"] == "accord"
            continue
        cell = (groups[group_of(r)] if r["qui"] == "accord" else ais[r["qui"]])[r["echeance"]]
        cell[0] += r["resultat"] == GOOD
        cell[1] += 1
    return {"accord": [{"nom": k, **v} for k, v in groups.items()], "ia": [{"nom": k, **v} for k, v in ais.items()],
            "en_attente": waiting}


def export(path: Path = PATH) -> None:
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(rates(), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
