"""Notifications gratuites via ntfy.sh. Le nom du canal est secret (NTFY_SUJET) : qui le connaît peut lire les messages.

Contenu : actif, sens, durée, accord des IA, explication et risque. Jamais de cours ni de titre de presse.
Une « Alerte info » donne seulement le type d'événement, le lieu et le nombre de médias : aucun pari.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv

import alertes
import lanceur
import limites
from actions import FIXED

BASE = Path(__file__).resolve().parent
SENT = BASE / "data" / "notifications.json"
SITE = "https://moueleux.github.io/veille-bourse/"
PARIS = ZoneInfo("Europe/Paris")
NIGHT_START, NIGHT_END = 23, 7  # info alerts only: a signal is still sent at night
RETRY = timedelta(minutes=20)  # after that, an alert would come too late to be useful


def send(title: str, message: str, priority: int = 3, tags: tuple[str, ...] = ()) -> None:
    load_dotenv(BASE / ".env", override=False)
    topic = (os.getenv("NTFY_SUJET") or "").strip()
    if not topic:
        raise RuntimeError("NTFY_SUJET absent")
    requests.post(
        "https://ntfy.sh/", timeout=15,
        json={"topic": topic, "title": title, "message": message, "priority": priority, "tags": list(tags), "click": SITE},
    ).raise_for_status()
    limites.count("ntfy")


def compose(row) -> tuple[str, str, int, tuple[str, ...]]:
    asset = FIXED.get(row["symbol"]) or row["nom_actif"] or row["symbol"]
    test = "TEST : " if row["is_test"] else ""
    days = f"{row['horizon_jours']} jour" + ("s" if (row["horizon_jours"] or 0) > 1 else "")
    why = "\n".join(filter(None, (row["explication"], row["risque"] and f"Risque : {row['risque']}")))
    body = f"[{row['forecast_status']}] Accord {row['vote'] or '2/2'}. Durée visée : {days}.\n{why}\nAucun argent réel."
    if row["status"] == "signal":
        up = row["direction"] == "hausse"
        return f"{test}Signal : {asset} en {row['direction']}", body, 4, ("chart_with_upwards_trend" if up else "chart_with_downwards_trend",)
    return f"{test}Trop tard : {asset} en {row['direction']}", "Le cours a déjà dépassé la limite d'entrée.\n" + body, 2, ("hourglass",)


def compose_cancelled(row) -> tuple[str, str, int, tuple[str, ...]]:
    asset = FIXED.get(row["symbol"]) or row["nom_actif"] or row["symbol"]
    test = "TEST : " if row["is_test"] else ""
    return (f"{test}Annulé : {asset} en {row['direction']}",
            "Le cours a touché le stop. Ce signal est annulé, même si le cours revient.\nAucun argent réel.", 4, ("no_entry",))


def info_since(now: datetime) -> datetime | None:
    """From when to send info alerts: none at night, and the whole night in the morning (until 9 a.m., in case runs are late)."""
    local = now.astimezone(PARIS)
    if local.hour >= NIGHT_START or local.hour < NIGHT_END:
        return None
    if local.hour < NIGHT_END + 2:
        return (local - timedelta(days=1)).replace(hour=NIGHT_START, minute=0, second=0, microsecond=0) - RETRY
    return now - RETRY


def compose_info(alert: dict) -> tuple[str, str, int, tuple[str, ...]]:
    place = " et ".join(p.split("|")[-1] for p in sorted(alert["lieux"], key=lambda p: p != alert["lieu"])[:2])
    return (f"Alerte info : {place}",
            f"Repérée le {datetime.fromisoformat(alert['utc']).astimezone(PARIS):%d/%m à %H h %M}. {alert['type'][0].upper()}{alert['type'][1:]}, d'après {alert['sites']} médias ({', '.join(alert['exemples'][:3])}…).\n"
            "Information seulement : aucun pari, aucun signal. À vérifier, la presse peut se tromper au début.", 4, ("rotating_light",))


def notify_new(now: datetime | None = None, path: Path = SENT) -> tuple[int, int]:
    """Return (sent, failed). Each result is sent once; a failure is retried at the next run."""
    now = now or datetime.now(timezone.utc)
    done = json.loads(path.read_text()) if path.exists() else []
    sent = failed = 0
    since = (now - RETRY).replace(microsecond=0).isoformat()
    todo = [(r["id"], compose, r) for r in lanceur.query(
        "SELECT * FROM signals WHERE is_test = 0 AND status IN ('signal', 'trop tard') AND created_at_utc >= ? ORDER BY id", since)]
    todo += [(f"annulé-{r['id']}", compose_cancelled, r) for r in lanceur.query(
        "SELECT * FROM signals WHERE status = 'signal' AND etat = 'annulé' AND etat_vu_utc >= ? ORDER BY id", since)
        if not (r["is_test"] and lanceur.tests_over())]
    since_info = info_since(now)
    todo += [(f"info-{a['lieu']}-{a['utc']}", compose_info, a) for a in (alertes.to_send(since_info) if since_info else [])]
    for key, message, row in todo:
        if key in done:
            continue
        try:
            send(*message(row))
        except Exception:  # a notification problem must never stop the monitoring
            failed += 1
            continue
        done.append(key)
        sent += 1
    if sent:
        path.write_text(json.dumps(done[-200:]))
    return sent, failed
