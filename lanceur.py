"""Lancé par macOS toutes les 5 minutes (voir demarrer.sh).

- À chaque lancement : calendrier, communiqués, annonces imprévues et analyse ; cours toutes les 30 minutes.
- Autour d'une annonce utile (de -15 à +35 min) : reste actif, garde le Mac éveillé et enchaîne les passages.
"""
from __future__ import annotations

import csv
import json
import logging
import os
import signal
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

from limites import take_lock

BASE = Path(__file__).resolve().parent
DB_PATH = BASE / "data" / "veille_bourse.db"
STATE_PATH = BASE / "data" / "lanceur.json"
LOG_PATH = BASE / "journal" / "veille.log"
HISTORY = BASE / "historique" / "signaux.csv"  # public

BEFORE, AFTER = timedelta(minutes=15), timedelta(minutes=35)
FULL_EVERY = timedelta(minutes=30)
# A little under 5 min so that a launch arriving a few seconds early is not skipped.
NEWS_EVERY = timedelta(minutes=3)

log = logging.getLogger("veille")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def setup_log() -> None:
    LOG_PATH.parent.mkdir(exist_ok=True)
    handler = RotatingFileHandler(LOG_PATH, maxBytes=1_000_000, backupCount=5, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)


def scrub(text: str) -> str:
    """Never let a key reach the log."""
    try:
        for line in (BASE / ".env").read_text().splitlines():
            value = line.partition("=")[2].strip().strip("'\"")
            if len(value) >= 8:
                text = text.replace(value, "[CLÉ MASQUÉE]")
    except OSError:
        pass
    return text


def read_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text())
    except (OSError, ValueError):
        return {}


def write_state(**values: str) -> None:
    STATE_PATH.parent.mkdir(exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps({**read_state(), **values}, indent=1))
    os.replace(tmp, STATE_PATH)


def is_due(key: str, every: timedelta, now: datetime) -> bool:
    last = read_state().get(key)
    if not last:
        return True
    elapsed = now - datetime.fromisoformat(last)
    return elapsed >= every or elapsed < timedelta(0)


def tests_over() -> bool:
    """True for good once a real signal exists, in the database or in the published history: no more TEST card or alert."""
    if query("SELECT 1 FROM signals WHERE is_test = 0 AND status = 'signal' LIMIT 1"):
        return True
    if not HISTORY.exists():
        return False
    with HISTORY.open(encoding="utf-8", newline="") as f:
        return any(r.get("statut") == "signal" for r in csv.DictReader(f))


def query(sql: str, *args: str) -> list[sqlite3.Row]:
    if not DB_PATH.exists():
        return []
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def nearby_events(now: datetime) -> list[tuple[datetime, str]]:
    """Announcements that can give a signal: ShowMyTrades forecast, or speech/communiqué."""
    iso = lambda d: d.replace(microsecond=0).isoformat()
    rows = query(
        """SELECT event_time_utc, name FROM calendar_events
           WHERE source = 'showmytrades' AND event_time_utc BETWEEN ? AND ?
             AND (forecast IS NOT NULL OR forecast_status = 'sans_chiffre')
           ORDER BY event_time_utc""",
        iso(now - AFTER), iso(now + BEFORE),
    )
    return [(datetime.fromisoformat(r["event_time_utc"]), r["name"]) for r in rows]


def wait_seconds(now: datetime, times: list[datetime]) -> float:
    """5 min before the release, 2 min while a signal is possible, then 4 min to measure slow sources."""
    waits = []
    for t in times:
        if now < t:
            waits.append(min(300.0, (t - now).total_seconds() + 15))
        elif now < t + timedelta(minutes=17):
            waits.append(120.0)
        else:
            waits.append(240.0)
    return min(waits)


def run_step(script: str, *args: str, timeout: int) -> bool:
    try:
        proc = subprocess.run(
            [sys.executable, str(BASE / script), *args],
            cwd=BASE, capture_output=True, text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        log.error("%s interrompu après %s s (bloqué)", script, timeout)
        return False
    # collect.py returns 1 when a source failed: details are read from the database below.
    if proc.returncode not in (0, 1) or proc.stderr.strip():
        tail = " | ".join(scrub(proc.stderr).strip().splitlines()[-3:])
        log.error("%s : code %s %s", script, proc.returncode, tail)
    return proc.returncode == 0


def report(since: str) -> None:
    """Copy errors, delays and results of this run into the log."""
    for r in query("SELECT collector, error_message FROM collection_runs WHERE started_at_utc >= ? AND error_message IS NOT NULL", since):
        log.error("source %s : %s", r["collector"], scrub(r["error_message"]))
    for r in query(
        """SELECT o.*, c.name FROM actual_observations o
           JOIN calendar_events c ON c.event_uid = o.event_uid AND c.source = 'showmytrades'
           WHERE o.first_seen_utc >= ?""", since,
    ):
        log.info("DÉLAI %s : %s vu %.1f min après l'annonce (absent au contrôle de %s)",
                 r["source"], r["name"], r["delay_minutes"], r["last_absent_utc"] or "aucun")
    recent = (datetime.fromisoformat(since) - timedelta(minutes=15)).isoformat()
    for r in query(
        "SELECT * FROM news_items WHERE first_seen_utc >= ? AND published_at_utc >= ? AND duplicate_of IS NULL", since, recent
    ):
        log.info("IMPRÉVUE [%s] %s (%s, publiée à %s UTC)", r["theme"], r["title"], r["domain"], r["published_at_utc"][11:16])
    for r in query("SELECT * FROM signals WHERE created_at_utc >= ? AND is_test = 0", since):
        level = logging.ERROR if r["status_reason"].startswith("erreur") else logging.INFO
        log.log(level, "ANALYSE (%s) %s [%s] : %s — %s", r["campagne"], r["event_name"], r["forecast_status"], r["status"], scrub(r["status_reason"]))


def one_pass(kind: str) -> None:
    start, t0 = _now().replace(microsecond=0), time.monotonic()
    if kind == "complet":
        write_state(dernier_complet=start.isoformat(), dernier_flux=start.isoformat())
        ok = run_step("collect.py", timeout=120)
    elif is_due("dernier_flux", NEWS_EVERY, start):
        write_state(dernier_flux=start.isoformat())
        ok = run_step("collect.py", "--sans-cours", timeout=90)
    else:
        ok = run_step("collect.py", "--sans-cours", "--sans-rss", "--sans-actus", timeout=60)
    ok = run_step("analyze.py", timeout=300) and ok
    report(start.isoformat())
    log.info("passage %s %s en %.0f s", kind, "réussi" if ok else "AVEC ERREURS", time.monotonic() - t0)


def main() -> int:
    setup_log()
    lock = take_lock("lanceur")
    if lock is None:
        log.warning("un lanceur tourne déjà : ce lancement est ignoré")
        return 0
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    now = _now()
    write_state(dernier_reveil=now.replace(microsecond=0).isoformat())

    if not nearby_events(now):
        if is_due("dernier_complet", FULL_EVERY, now):
            one_pass("complet")
        elif is_due("dernier_flux", NEWS_EVERY, now):
            one_pass("régulier")

    events = nearby_events(_now())
    if not events:
        return 0
    # -i: no idle sleep; -w: ends with this process. No system setting is changed.
    awake = subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())])
    log.info("annonce proche : veille empêchée (%s)", "; ".join(sorted({n for _, n in events})))
    try:
        while events:
            one_pass("rapproché")
            events = nearby_events(_now())
            if events:
                time.sleep(wait_seconds(_now(), [t for t, _ in events]))
                events = nearby_events(_now())
        log.info("fin de la période d'annonce : veille de nouveau permise")
    finally:
        awake.terminate()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        log.exception("erreur du lanceur : %s", type(exc).__name__)
        sys.exit(1)
