"""Essai complet avec une FAUSSE annonce, marquée TEST, dans une base temporaire : rien n'entre dans l'historique.

Les vraies IA et les vraies vérifications de l'action sont utilisées. Si le marché est fermé, seuls les contrôles
d'horaire et de fraîcheur du cours sont simulés, et c'est signalé.
"""
from __future__ import annotations

import io
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from rich.console import Console

import analyze
import notifications
from db import get_connection, init_db

FAKE = {
    "us": ("White House awards Lockheed Martin a record multi-year contract for new missile defense interceptors", "guerre", "whitehouse.gov"),
    "fr": ("French defence ministry orders dozens of additional Rafale fighter jets from Dassault Aviation", "guerre", "defense.gouv.fr"),
}


SIGNALS: dict[str, dict] = {}


def run(which: str, notify: bool) -> bool:
    title, theme, domain = FAKE[which]
    now = datetime.now(timezone.utc).replace(microsecond=0)
    published = (now - timedelta(minutes=3)).isoformat()
    simulated = []

    def snapshot(symbol, **kwargs):
        snap = real_snapshot(symbol, **kwargs)
        if not (snap["market_open"] and snap["is_fresh"] and snap["quote_after_announcement"]):
            simulated.append(True)
            snap.update(market_open=True, is_fresh=True, quote_after_announcement=True, price_before=snap["price"],
                        price_before_time=now - timedelta(minutes=4))
        return snap

    real_snapshot = analyze.fetch_market_snapshot
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "essai.db"
        conn = get_connection(path)
        init_db(conn)
        conn.execute(
            """INSERT INTO news_items (item_uid, title, url, domain, official, theme, published_at_utc, first_seen_utc, n_sources)
               VALUES (?, ?, 'https://example.com/test', ?, 1, ?, ?, ?, 1)""",
            (f"test-{which}", title, domain, theme, published, now.isoformat()),
        )
        conn.commit()
        with patch.object(analyze, "DEFAULT_DB_PATH", path), patch.object(analyze, "console", Console(file=io.StringIO())), \
             patch.object(analyze, "fetch_market_snapshot", snapshot):
            analyze.run_analysis(is_test=True)
        row = conn.execute("SELECT * FROM signals ORDER BY id DESC LIMIT 1").fetchone()
        error = conn.execute("SELECT error_message FROM triage_runs ORDER BY id DESC LIMIT 1").fetchone()
        conn.close()
    print(f"\n[TEST] fausse annonce : {title}")
    if row is None:
        print("aucune analyse", "(tri en erreur)" if error and error[0] else "(annonce non retenue par le tri)")
        return False
    print(f"statut : {row['status']} | {row['status_reason']}")
    if row["status"] != "signal":
        return False
    SIGNALS[which] = dict(row)
    print(f"{row['nom_actif']} ({row['symbol']}) en {row['direction']}, {row['horizon_jours']} j | accord {row['vote']} | volatilité {row['volatility_score']}/10")
    print("Pourquoi :", row["explication"])
    print("Risque   :", row["risque"])
    if simulated:
        print("(marché fermé : horaires et fraîcheur du cours simulés pour cet essai)")
    if notify:
        notifications.send(*notifications.compose(row))
        print("notification TEST envoyée")
    return True


def main(notify: bool = False) -> int:
    results = [run(which, notify) for which in FAKE]
    return 0 if any(results) else 1  # a disagreement between AIs is a valid result


if __name__ == "__main__":
    sys.exit(main("--notifier" in sys.argv))
