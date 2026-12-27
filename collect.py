from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone

from rich.console import Console
from rich.table import Table

import retards
from actualites import collect_news, measure, store_news
from collectors import OFFICIAL_RSS_FEEDS, collect_calendar, collect_quotes, collect_rss, utc_now_iso
from db import (
    DEFAULT_DB_PATH,
    get_connection,
    init_db,
    insert_market_quotes,
    insert_rss_items,
    log_collection_run,
    upsert_calendar_events,
)
from limites import take_lock
from releases import delay_stats, resolve_releases

console = Console()


def _fmt_val(val: float | None, unit: str | None = None) -> str:
    if val is None:
        return "-"
    if unit == "percent":
        return f"{val}%"
    return f"{val}"


def measure_banks(conn, rows: list[dict], errors: list[str], now: datetime) -> None:
    """The technical feed of the ECB (opening hours of its systems) is never analysed: it is not measured either."""
    for code in ("FED", "BCE"):
        feeds = [f["feed_name"] for f in OFFICIAL_RSS_FEEDS if f["institution"] == code and "(MID)" not in f["feed_name"]]
        if not any(e.startswith(name) for e in errors for name in feeds):
            retards.record(conn, code, [(r["item_uid"], datetime.fromisoformat(r["published_at_utc"])) for r in rows
                                        if r["feed_name"] in feeds and r["published_at_utc"]], now)


def run_collection(with_rss: bool = True, with_quotes: bool = True, with_news: bool = True) -> int:
    conn = get_connection(DEFAULT_DB_PATH)
    init_db(conn)

    any_error = False

    # 1. Calendrier économique (US & UE, impact haut ou moyen)
    t0 = utc_now_iso()
    cal = collect_calendar()
    cal_errors = cal["errors"]
    cal_rows = resolve_releases(
        conn, cal["rows"], cal["bq_events"], datetime.now(timezone.utc), smt_ok=cal["smt_ok"], bq_ok=cal["bq_ok"]
    )
    cal_ins, cal_upd, cal_skip = upsert_calendar_events(conn, cal_rows)
    t1 = utc_now_iso()
    cal_status = "ok" if not cal_errors else ("partial" if cal_rows else "error")
    log_collection_run(
        conn, t0, t1, "calendar_showmytrades", cal_status,
        fetched_count=len(cal_rows),
        inserted_count=cal_ins,
        updated_count=cal_upd,
        skipped_count=cal_skip,
        error_message="; ".join(cal_errors) if cal_errors else None,
    )
    if cal_errors:
        any_error = True

    # 2. Flux RSS officiels Fed & BCE
    t0 = utc_now_iso()
    rss_rows, rss_errors = collect_rss() if with_rss else ([], [])
    rss_ins, rss_skip = insert_rss_items(conn, rss_rows)
    if with_rss:
        measure_banks(conn, rss_rows, rss_errors, datetime.now(timezone.utc).replace(microsecond=0))
    t1 = utc_now_iso()
    rss_status = "ok" if not rss_errors else ("partial" if rss_rows else "error")
    if with_rss:
        log_collection_run(
            conn, t0, t1, "rss_fed_bce", rss_status,
            fetched_count=len(rss_rows),
            inserted_count=rss_ins,
            skipped_count=rss_skip,
            error_message="; ".join(rss_errors) if rss_errors else None,
        )
    if rss_errors:
        any_error = True

    # Annonces imprévues (flux officiels + GDELT)
    news_errors: list[str] = []
    if with_news:
        t0 = utc_now_iso()
        given, news_errors = collect_news()
        news_now = datetime.now(timezone.utc).replace(microsecond=0)
        measure(conn, given, news_now)
        news = [i for items in given.values() for i in items if i["theme"]]
        news_new, news_dup = store_news(conn, news, news_now)
        log_collection_run(
            conn, t0, utc_now_iso(), "annonces_imprevues",
            "ok" if not news_errors else ("partial" if given else "error"),
            fetched_count=len(news), inserted_count=news_new, skipped_count=news_dup,
            error_message="; ".join(news_errors) if news_errors else None,
        )
        console.print(f"Annonces imprévues : {news_new} nouvelle(s), {news_dup} doublon(s) — presse : "
                      "The GDELT Project (https://www.gdeltproject.org/)")
        any_error = any_error or bool(news_errors)

    # 3. Cours de marché (yfinance)
    t0 = utc_now_iso()
    q_rows, q_errors = collect_quotes() if with_quotes else ([], [])
    q_ins, q_skip = insert_market_quotes(conn, q_rows)
    t1 = utc_now_iso()
    q_status = "ok" if not q_errors else ("partial" if q_rows else "error")
    if with_quotes:
        log_collection_run(
            conn, t0, t1, "quotes_yfinance", q_status,
            fetched_count=len(q_rows),
            inserted_count=q_ins,
            skipped_count=q_skip,
            error_message="; ".join(q_errors) if q_errors else None,
        )
    if q_errors:
        any_error = True

    # Résumé d'exécution
    summary = Table(title=f"Résumé de collecte ({DEFAULT_DB_PATH.name})")
    summary.add_column("Collecteur")
    summary.add_column("Statut")
    summary.add_column("Récupérés", justify="right")
    summary.add_column("Ajoutés", justify="right")
    summary.add_column("Mis à jour", justify="right")
    summary.add_column("Ignorés (doublons)", justify="right")
    summary.add_row("Calendrier US/UE (ShowMyTrades)", cal_status, str(len(cal_rows)), str(cal_ins), str(cal_upd), str(cal_skip))
    summary.add_row("RSS Fed & BCE", rss_status, str(len(rss_rows)), str(rss_ins), "0", str(rss_skip))
    summary.add_row("Cours yfinance", q_status, str(len(q_rows)), str(q_ins), "0", str(q_skip))
    console.print(summary)

    # Aperçu calendrier
    if cal_rows:
        cal_table = Table(title="Annonces US/UE (ShowMyTrades principal vs biquote)")
        cal_table.add_column("Heure de Paris")
        cal_table.add_column("Zone")
        cal_table.add_column("Impact")
        cal_table.add_column("Annonce")
        cal_table.add_column("Prév. SMT", justify="right")
        cal_table.add_column("Prév. biquote", justify="right")
        cal_table.add_column("Date conf.")
        cal_table.add_column("Statut prév.")
        for r in cal_rows[:18]:
            cal_table.add_row(
                r["event_time_paris"],
                r["country_code"],
                r["importance"],
                r["name"],
                r.get("forecast_raw") or "-",
                r.get("forecast_raw2") or "-",
                r.get("smt_confidence") or "-",
                r.get("forecast_status") or "-",
            )
        console.print(cal_table)

    n_snap = conn.execute("SELECT COUNT(DISTINCT event_uid) FROM forecast_snapshots").fetchone()[0]
    console.print(f"Prévisions enregistrées avant publication : {n_snap} annonce(s)")
    delays = Table(title="Délai d'arrivée du chiffre réel par source (minutes après l'annonce)")
    for col in ("Source", "Chiffres vus", "Arrivée en premier", "Délais mesurés", "Médiane", "Min", "Max"):
        delays.add_column(col, justify="left" if col == "Source" else "right")
    for d in delay_stats(conn):
        delays.add_row(d["source"], *(("-" if d[k] is None else str(d[k])) for k in ("seen", "first", "measured", "median", "min", "max")))
    console.print(delays)

    # Aperçu RSS (dernières entrées par institution)
    rss_preview = conn.execute(
        """
        SELECT institution, published_at_paris, title, feed_name
        FROM rss_items
        ORDER BY COALESCE(published_at_utc, '') DESC
        LIMIT 8
        """
    ).fetchall()
    if rss_preview:
        rss_table = Table(title="Flux RSS Fed & BCE — dernières entrées")
        rss_table.add_column("Inst.")
        rss_table.add_column("Heure de Paris")
        rss_table.add_column("Titre")
        for r in rss_preview:
            rss_table.add_row(r["institution"], r["published_at_paris"] or "-", r["title"][:95])
        console.print(rss_table)

    # Aperçu cours
    if q_rows:
        q_table = Table(title="Cours yfinance")
        q_table.add_column("Symbole")
        q_table.add_column("Cours", justify="right")
        q_table.add_column("Devise")
        q_table.add_column("Intervalle")
        q_table.add_column("Heure de Paris")
        for r in q_rows:
            q_table.add_row(
                r["symbol"],
                f"{r['price']:,.4f}".replace(",", " "),
                r["currency"] or "-",
                r["interval_used"],
                r["quote_time_paris"],
            )
        console.print(q_table)

    for label, errs in (("Calendrier", cal_errors), ("RSS", rss_errors), ("yfinance", q_errors), ("Imprévues", news_errors)):
        for err in errs:
            console.print(f"[red]ERREUR {label}:[/red] {err}")

    conn.close()
    return 1 if any_error else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Collecte calendrier, flux Fed/BCE et cours.")
    parser.add_argument("--sans-rss", action="store_true")
    parser.add_argument("--sans-cours", action="store_true")
    parser.add_argument("--sans-actus", action="store_true")
    args = parser.parse_args()
    lock = take_lock("passage", wait_seconds=60)
    if lock is None:
        console.print("[yellow]Un autre passage est déjà en cours : rien n'est lancé.[/yellow]")
        return 3
    return run_collection(with_rss=not args.sans_rss, with_quotes=not args.sans_cours, with_news=not args.sans_actus)


if __name__ == "__main__":
    sys.exit(main())
