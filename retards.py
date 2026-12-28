"""Retard réel de chaque source, et droit de donner des signaux.

Une source donne des signaux seulement si son retard médian est de 15 minutes au plus sur au moins 10 annonces.
Les articles déjà présents à la première lecture, ou après une interruption, ne sont pas mesurés.
"""
from __future__ import annotations

import sqlite3
import statistics
from datetime import datetime, timedelta, timezone

MIN_MEASURED = 10
MAX_MEDIAN_MINUTES = 15
WINDOW = 30  # the latest measures only: a source can lose or regain its right
MAX_GAP = timedelta(minutes=11)  # two missed passes: a delay would then be ours, not the source's
NEVER = {"gdelt"}  # removed from signals by decision: about two hours late
# Alpaca dates each item from its own half-hourly batch, not from the publication: the automatic measure (4 min) is
# misleading. Checked by hand on 28 December 2026 against the original pages: number of articles, median delay.
MEASURED_BY_HAND = {"Alpaca": (10, 156.0)}
# Feeds read through a time window: their old lines never come back, so they can be forgotten.
WINDOWED = ("gdelt", "SEC", "Alpaca")

ALLOWED, TRIAL, SLOW, REMOVED = "autorisée", "essai", "lente", "retirée"


def record(conn: sqlite3.Connection, source: str, items: list[tuple[str, datetime]], now: datetime) -> None:
    """Note each newly seen item. To be called after every successful reading, even when nothing is new."""
    row = conn.execute("SELECT last_read_utc FROM source_reads WHERE source = ?", (source,)).fetchone()
    # An unchanged feed gives no item at first: its old items are only discovered later, and must not be measured.
    known = conn.execute("SELECT 1 FROM source_delays WHERE source = ? LIMIT 1", (source,)).fetchone()
    regular = row is not None and known is not None and now - datetime.fromisoformat(row[0]) <= MAX_GAP
    for uid, published in items:
        delay = round((now - published).total_seconds() / 60, 1)
        conn.execute("INSERT OR IGNORE INTO source_delays VALUES (?, ?, ?, ?, ?)",
                     (source, uid, published.isoformat(), now.isoformat(), delay if regular and delay >= 0 else None))
    conn.execute("INSERT OR REPLACE INTO source_reads VALUES (?, ?)", (source, now.isoformat()))
    if source in WINDOWED:
        conn.execute("DELETE FROM source_delays WHERE source = ? AND first_seen_utc < ?", (source, (now - timedelta(days=14)).isoformat()))
    conn.commit()


def state(conn: sqlite3.Connection, source: str) -> dict:
    if source in MEASURED_BY_HAND:
        count, median = MEASURED_BY_HAND[source]
        return {"mesures": count, "mediane": median, "etat": ALLOWED if median <= MAX_MEDIAN_MINUTES else SLOW}
    values = [r[0] for r in conn.execute(
        "SELECT delay_minutes FROM source_delays WHERE source = ? AND delay_minutes IS NOT NULL ORDER BY first_seen_utc DESC LIMIT ?",
        (source, WINDOW))]
    median = round(statistics.median(values), 1) if values else None
    if source in NEVER:
        verdict = REMOVED
    elif len(values) < MIN_MEASURED:
        verdict = TRIAL
    else:
        verdict = ALLOWED if median <= MAX_MEDIAN_MINUTES else SLOW
    return {"mesures": len(values), "mediane": median, "etat": verdict}


def calendar_state(conn: sqlite3.Connection, source: str) -> dict:
    """Scheduled figures: each one is already checked against the clock, so no trial, but a slow source loses its right."""
    values = [r[0] for r in conn.execute(
        "SELECT delay_minutes FROM actual_observations WHERE source = ? AND delay_minutes IS NOT NULL ORDER BY first_seen_utc DESC LIMIT ?",
        (source, WINDOW))]
    median = round(statistics.median(values), 1) if values else None
    slow = len(values) >= MIN_MEASURED and median > MAX_MEDIAN_MINUTES
    return {"mesures": len(values), "mediane": median, "etat": SLOW if slow else ALLOWED}


def mode(found: dict) -> str:
    """'' : signal possible ; 'essai' : analysée sans signal ; 'étude' : source trop lente ou retirée."""
    return {ALLOWED: "", TRIAL: "essai"}.get(found["etat"], "étude")
