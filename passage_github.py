"""Un passage sur GitHub Actions. Les journaux y sont publics : on n'affiche que des nombres et des statuts."""
from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import etat
import lanceur
import notifications

HISTORY = Path(__file__).resolve().parent / "historique" / "signaux.csv"
UPCOMING = HISTORY.with_name("prochaines.json")
TEST_FILE = HISTORY.with_name("test.csv")  # kept apart: never read by the statistics
COLUMNS = ("date_utc", "campagne", "etiquette", "annonce", "lien", "age_min", "statut", "actif", "direction", "horizon_jours", "volatilite",
           "nom", "vote", "explication", "risque")
MAX_WATCH = timedelta(minutes=50)


def public_row(r) -> tuple:
    """One line of our own results: no price, forecast, figure or press headline."""
    if r["source_kind"] == "calendar":
        name, link = r["event_name"], ""
    else:  # headlines belong to their publishers: publish the theme and the link only
        name = f"nouvelle imprévue : {r['theme'] or 'autre'}" if r["source_kind"] == "imprevue" else "communiqué Fed/BCE"
        uid = r["event_uid"] or ""
        link = r["url"] or (uid if uid.startswith("http") else f"https://{uid}")
    return (r["created_at_utc"], r["campagne"], r["forecast_status"], name, link, r["publication_age_minutes"],
            r["status"], r["symbol"] or "", r["direction"] or "", r["horizon_jours"] or "", r["volatility_score"] or "",
           *((r[k] or "") if r["status"] != "aucun signal" else "" for k in ("nom_actif", "vote", "explication", "risque")))


def export_history(path: Path = HISTORY) -> int:
    """Append new analyses to the public history. Our own results only: no price, forecast, figure or press headline."""
    known = set()
    if path.exists():
        with path.open(encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            old = list(reader)
            outdated = tuple(reader.fieldnames or ()) != COLUMNS
        known = {(r["date_utc"], r["annonce"], r["lien"]) for r in old}
        if outdated:  # columns were added: keep every past line
            with path.open("w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, COLUMNS, restval="", extrasaction="ignore")
                writer.writeheader()
                writer.writerows(old)
    rows = []
    for r in lanceur.query(
        """SELECT s.*, n.url, n.theme FROM signals s LEFT JOIN news_items n ON n.item_uid = s.event_uid
           WHERE s.is_test = 0 ORDER BY s.id"""
    ):
        row = public_row(r)
        if (row[0], row[3], row[4]) not in known:
            rows.append(row)
    if rows or not path.exists():
        path.parent.mkdir(exist_ok=True)
        fresh = not path.exists()
        with path.open("a", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            if fresh:
                writer.writerow(COLUMNS)
            writer.writerows(rows)
    return len(rows)


def export_upcoming(path: Path = UPCOMING, now: datetime | None = None) -> None:
    """Announcements this project will analyse (time, name, label), without any forecast or figure."""
    day = (now or datetime.now(timezone.utc)).replace(hour=0, minute=0, second=0, microsecond=0)
    rows = lanceur.query(
        """SELECT DISTINCT event_time_utc AS date_utc, name AS annonce, currency AS devise, importance, forecast_status AS etiquette
           FROM calendar_events WHERE source = 'showmytrades' AND event_time_utc BETWEEN ? AND ?
             AND (forecast IS NOT NULL OR forecast_status = 'sans_chiffre') ORDER BY event_time_utc, name""",
        day.isoformat(), (day + timedelta(days=7)).isoformat(),
    )
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps([dict(r) for r in rows], ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def export_test(row: dict, path: Path = TEST_FILE) -> None:
    line = list(public_row({**row, "campagne": "TEST", "url": "", "event_uid": "", "theme": ""}))
    line[3], line[4] = "fausse annonce : commande de défense", ""
    path.parent.mkdir(exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows([COLUMNS, line])


def publish_history() -> None:
    etat.git("add", "historique")
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=etat.BASE).returncode:
        etat.git("commit", "-m", "Mise à jour de l'historique")
        etat.git("pull", "--rebase", "origin", "main")
        etat.git("push", "origin", "HEAD:main")


def summary(since: str, seconds: float) -> None:
    runs = lanceur.query("SELECT collector, status FROM collection_runs WHERE started_at_utc >= ?", since)
    sources = ", ".join(f"{r['collector']}={r['status']}" for r in runs) or "aucune collecte"
    signals = lanceur.query("SELECT status FROM signals WHERE created_at_utc >= ? AND is_test = 0", since)
    print(f"{since} passage en {seconds:.0f} s | {sources} | analyses : {len(signals)}", flush=True)


def one_pass(kind: str, state: str) -> str:
    start, t0 = datetime.now(timezone.utc).replace(microsecond=0).isoformat(), time.monotonic()
    lanceur.one_pass(kind)
    summary(start, time.monotonic() - t0)
    sent, failed = notifications.notify_new()
    if sent or failed:
        print(f"notifications : {sent} envoyée(s), {failed} en échec", flush=True)
    # Save at once: a later failure must not lose this run.
    state = etat.save(state)
    export_history()
    export_upcoming()
    publish_history()
    return state


def main() -> int:
    if os.getenv("TEST_ANNONCE") == "true":
        import essai_annonce
        code = essai_annonce.main(notify=os.getenv("TEST_NOTIFICATION") == "true")
        if essai_annonce.SIGNALS.get("us"):
            export_test(essai_annonce.SIGNALS["us"])
            publish_history()
        return code
    if os.getenv("TEST_NOTIFICATION") == "true":
        notifications.send("Test réussi", "Les notifications de Veille bourse fonctionnent depuis GitHub.", 3, ("white_check_mark",))
        print("notification de test envoyée")
        return 0
    state = etat.restore()
    lanceur.setup_log()
    began = datetime.now(timezone.utc)
    near = lanceur.nearby_events(began)
    full = not near and lanceur.is_due("dernier_complet", lanceur.FULL_EVERY, began)
    state = one_pass("complet" if full else "régulier", state)
    # Around a scheduled release, stay on duty: GitHub's own schedule is too irregular for the 15-minute rule.
    while True:
        now = datetime.now(timezone.utc)
        near = lanceur.nearby_events(now)
        if not near or now - began > MAX_WATCH or os.getenv("UN_SEUL_PASSAGE"):
            return 0
        time.sleep(lanceur.wait_seconds(now, [t for t, _ in near]))
        state = one_pass("rapproché", state)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        # Public log: the type only, never the content.
        print(f"échec : {type(exc).__name__}")
        sys.exit(1)
