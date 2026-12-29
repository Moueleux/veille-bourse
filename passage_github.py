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
import suivi
import systeme
import verification
from db import get_connection, init_db, insert_signal

HISTORY = lanceur.HISTORY
UPCOMING = HISTORY.with_name("prochaines.json")
TEST_FILE = HISTORY.with_name("test.csv")  # kept apart: never read by the statistics
COLUMNS = ("date_utc", "campagne", "etiquette", "annonce", "lien", "age_min", "statut", "actif", "direction", "horizon_jours", "volatilite",
           "nom", "vote", "explication", "risque", "etat", "etat_utc", "mode")
MAX_WATCH = timedelta(minutes=50)
NEWS_EVERY = timedelta(minutes=4, seconds=30)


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
           *((r[k] or "") if r["status"] != "aucun signal" else "" for k in ("nom_actif", "vote", "explication", "risque", "etat", "etat_utc")), r["mode"] or "")


def export_history(path: Path = HISTORY) -> int:
    """Add new analyses to the public history and update the state of past ones. Past lines are never removed."""
    lines, changed = [], not path.exists()
    if path.exists():
        with path.open(encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            lines = [{c: r.get(c) or "" for c in COLUMNS} for r in reader]
            changed = tuple(reader.fieldnames or ()) != COLUMNS  # columns were added
    known = {(r["date_utc"], r["annonce"], r["lien"]): r for r in lines}
    added = 0
    for r in lanceur.query(
        """SELECT s.*, n.url, n.theme FROM signals s LEFT JOIN news_items n ON n.item_uid = s.event_uid
           WHERE s.is_test = 0 ORDER BY s.id"""
    ):
        line = dict(zip(COLUMNS, public_row(r)))
        old = known.get((line["date_utc"], line["annonce"], line["lien"]))
        if old is None:
            lines.append(line)
            added += 1
        elif old["etat"] != suivi.CANCELLED and old["etat"] != line["etat"]:  # cancelled is final
            old.update(etat=line["etat"], etat_utc=line["etat_utc"])
            changed = True
    if added or changed:
        path.parent.mkdir(exist_ok=True)
        with path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, COLUMNS)
            writer.writeheader()
            writer.writerows(lines)
    return added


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


def record_test(row: dict) -> None:
    """Keep the TEST signal in the encrypted database (is_test = 1), so that it is followed like a real one."""
    conn = get_connection(lanceur.DB_PATH)
    try:
        init_db(conn)
        insert_signal(conn, {k: v for k, v in row.items() if k not in ("id", "outcome_status")} | {"is_test": 1, "campagne": "TEST"})
    finally:
        conn.close()


def export_test(path: Path = TEST_FILE) -> None:
    """The TEST card of the site. The first real signal removes it for good."""
    if lanceur.tests_over():
        return path.unlink(missing_ok=True)
    rows = lanceur.query("SELECT *, '' AS url, '' AS theme FROM signals WHERE is_test = 1 AND campagne = 'TEST' ORDER BY id DESC LIMIT 1")
    if not rows:
        return
    line = dict(zip(COLUMNS, public_row(rows[0]))) | {"annonce": "fausse annonce : commande de défense", "lien": ""}
    path.parent.mkdir(exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, COLUMNS)
        writer.writeheader()
        writer.writerow(line)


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


def news_page(now: datetime | None = None) -> None:
    """Read the feeds of the news page, in a process of its own: a slow site can never hold a signal back for long."""
    try:
        read_at = datetime.fromisoformat(json.loads((etat.BASE / "data/actualite.json").read_text(encoding="utf-8"))["releve_utc"])
    except (OSError, ValueError, KeyError):
        read_at = None
    if read_at and timedelta(0) <= (now or datetime.now(timezone.utc)) - read_at < NEWS_EVERY:
        return
    t0 = time.monotonic()
    try:
        ok = subprocess.run([sys.executable, "actu.py"], cwd=etat.BASE, capture_output=True, timeout=45).returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        ok = False
    print(f"page actualité : {'à jour' if ok else 'en échec, ancienne version gardée'} ({time.monotonic() - t0:.0f} s)", flush=True)


def one_pass(kind: str, state: str) -> str:
    start, t0 = datetime.now(timezone.utc).replace(microsecond=0).isoformat(), time.monotonic()
    lanceur.one_pass(kind)
    summary(start, time.monotonic() - t0)
    followed, cancelled, unread = suivi.follow()
    if followed or unread:
        print(f"suivi : {followed} signal(aux), {cancelled} annulé(s), {unread} cours en échec", flush=True)
    try:
        checked, unread = verification.check()
        if checked or unread:
            print(f"vérification du sens : {checked} faite(s), {unread} cours en échec", flush=True)
    except Exception as exc:  # retried at the next run; must never delay a notification
        print(f"vérification du sens en échec : {type(exc).__name__}", flush=True)
    sent, failed = notifications.notify_new()
    if sent or failed:
        print(f"notifications : {sent} envoyée(s), {failed} en échec", flush=True)
    try:
        systeme.write()
    except Exception as exc:  # the block on the site must never stop the monitoring
        print(f"relevé du système en échec : {type(exc).__name__}", flush=True)
    news_page()
    # Save at once: a later failure must not lose this run.
    state = etat.save(state)
    export_history()
    export_test()
    export_upcoming()
    verification.export()
    publish_history()
    return state


def main() -> int:
    if "true" in (os.getenv("TEST_ANNONCE"), os.getenv("TEST_NOTIFICATION")) and lanceur.tests_over():
        print("un vrai signal existe : plus aucun essai ni notification TEST")
        return 0
    if os.getenv("TEST_ANNONCE") == "true":
        import essai_annonce
        state = etat.restore()  # first: the AI calls of the TEST count in the real quotas
        code = essai_annonce.main(notify=os.getenv("TEST_NOTIFICATION") == "true")
        if essai_annonce.SIGNALS.get("us"):
            record_test(essai_annonce.SIGNALS["us"])
            etat.save(state)
            export_test()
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
