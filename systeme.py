"""Relevé public « État du système » : appels comptés, limites annoncées, sources et bilan du mois. Aucune clé, aucun cours.

Une limite n'est publiée que si le service l'a annoncée lui-même ; sinon elle vaut null (« inconnue »).
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

import lanceur
import limites
import retards
from actualites import OFFICIAL_FEEDS, PRESS_FEEDS, active_sources
from collectors import OFFICIAL_RSS_FEEDS
from db import get_connection, init_db

PATH = Path(__file__).resolve().parent / "data" / "systeme.json"
PARIS = ZoneInfo("Europe/Paris")
# Date affichée par GitHub à la création de la clé de cron-job.org : à changer ici quand elle est renouvelée.
TOKEN_EXPIRES = "2027-03-26"
DOCUMENTED = {"groq": 100, "gptoss": 100}  # https://console.groq.com/docs/rate-limits, until the first answer of the day tells it
COUNTERS = (  # name, counter, where the limit comes from, what to say when it is unknown
    ("Gemini", "gemini", "limite annoncée par Google", f"non publiée par Google ; arrêt de sécurité à {limites.DAILY_CAPS['gemini']}"),
    ("Qwen", "groq", "limite annoncée par Groq", "limite pas encore annoncée"),
    ("GPT-OSS", "gptoss", "limite annoncée par Groq", "limite pas encore annoncée"),
    ("ntfy", "ntfy", "limite de ntfy, par adresse IP", "limite pas encore annoncée"),
)
SOURCES = (  # name, kind, collector, names used in its error messages (none: any error counts)
    ("ShowMyTrades", "annonces", "calendar_showmytrades", ("showmytrades",)),
    ("biquote", "annonces", "calendar_showmytrades", ("biquote",)),
    *((label, "annonces", "rss_fed_bce", tuple(f["feed_name"] for f in OFFICIAL_RSS_FEEDS if f["institution"] == code))
      for label, code in (("Fed", "FED"), ("BCE", "BCE"))),
    *((n, "annonces", "annonces_imprevues", (n,)) for n in ("SEC", "Alpaca")),
    ("GDELT (presse)", "annonces", "annonces_imprevues", ("gdelt",)),
    *(({"voanews.com": "Voice of America"}.get(n, n), "annonces", "annonces_imprevues", (n,)) for n in (*PRESS_FEEDS, *OFFICIAL_FEEDS)),
    ("Yahoo Finance", "cours", "quotes_yfinance", ()),
)


def ask_ntfy_limit() -> None:
    """Once a day, read the free limit given by ntfy itself."""
    if limites.announced("ntfy").get("day") == limites.today():
        return
    try:
        resp = requests.get("https://ntfy.sh/v1/account", timeout=10)
        resp.raise_for_status()
        limites.announce("ntfy", int(resp.json()["limits"]["messages"]))
    except Exception:  # the last known limit stays; never stop the monitoring for this
        pass


def counters() -> list[dict]:
    rows = []
    for name, key, known, unknown in COUNTERS:
        said = limites.announced(key)
        limit = said.get("limit") or DOCUMENTED.get(key)
        if limit and not said.get("limit"):
            known = "limite de la documentation de Groq"
        rows.append({"nom": name, "utilise": limites.used(key), "limite": limit, "note": known if limit else unknown})
    return rows


def sources() -> list[dict]:
    runs: dict[str, list] = {}
    for r in lanceur.query("SELECT collector, finished_at_utc, status, error_message FROM collection_runs ORDER BY id DESC LIMIT 3000"):
        runs.setdefault(r["collector"], []).append(r)
    rows, active = [], active_sources()
    conn = get_connection(lanceur.DB_PATH)
    init_db(conn)
    for name, kind, collector, keys in SOURCES:
        pattern = re.compile("|".join(rf"(?:^|; ){re.escape(k)}(?: \(|:)" for k in keys)) if keys else None
        failed = lambda r: r["status"] != "ok" and (pattern is None or not r["error_message"] or bool(pattern.search(r["error_message"])))
        if not active.get(name, True):
            rows.append({"nom": name, "genre": kind, "verif_utc": None, "ok": False, "succes_utc": None, "inactive": True})
            continue
        seen = runs.get(collector, [])
        rows.append({"nom": name, "genre": kind, "verif_utc": seen[0]["finished_at_utc"] if seen else None,
                     "ok": bool(seen) and not failed(seen[0]),
                     "succes_utc": next((r["finished_at_utc"] for r in seen if not failed(r)), None)})
        if collector == "calendar_showmytrades":
            rows[-1]["retard"] = retards.calendar_state(conn, keys[0])
        elif kind == "annonces":
            rows[-1]["retard"] = retards.state(conn, {"Fed": "FED"}.get(name, name if name == "BCE" else keys[0]))
    conn.close()
    return rows


def month(now: datetime) -> dict:
    """Announcements read: each one counted once. Tests are left out."""
    first = now.astimezone(PARIS).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    start, end = first.astimezone(timezone.utc).isoformat(), now.astimezone(timezone.utc).isoformat()
    one = lambda sql, *a: int(lanceur.query(sql, *a)[0][0] or 0)
    calendar = one("SELECT COUNT(*) FROM calendar_events WHERE source = 'showmytrades' AND event_time_utc BETWEEN ? AND ?", start, end)
    banks = one("SELECT COUNT(*) FROM rss_items WHERE published_at_utc BETWEEN ? AND ?", start, end)
    news = one("SELECT SUM(inserted_count) FROM collection_runs WHERE collector = 'annonces_imprevues' AND started_at_utc >= ?", start)
    real = "SELECT COUNT(*) FROM signals WHERE is_test = 0 AND created_at_utc >= ?"
    since = lanceur.query("SELECT MIN(started_at_utc) FROM collection_runs WHERE started_at_utc >= ?", start)[0][0]
    return {"mois": f"{first:%Y-%m}", "depuis_utc": since, "annonces": calendar + banks + news,
            "detail": {"calendrier": calendar, "banques": banks, "imprevues": news}, "analyses": one(real, start),
            "a_part": one(real + " AND COALESCE(mode, '') != ''", start),
            "signaux": one(real + " AND status = 'signal'", start),
            "annules": one(real + " AND status = 'signal' AND etat = 'annulé'", start)}


def build(now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    return {"releve_utc": now.replace(microsecond=0).isoformat(), "compteurs": counters(), "sources": sources(),
            "jeton_expire": TOKEN_EXPIRES, "mois": month(now)}


def write(path: Path = PATH) -> None:
    ask_ntfy_limit()
    path.write_text(json.dumps(build(), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
