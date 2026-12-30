from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from analyzer import (
    GEMINI_MODEL,
    GROQ_MODEL,
    THIRD_MODEL,
    MAX_ANALYSES_PER_RUN,
    MAX_PUBLICATION_AGE_MINUTES,
    PROMPT_VERSION,
    build_analysis_prompt,
    call_gemini_signal,
    call_groq_signal,
    call_third_signal,
    count_votes,
    get_recent_central_bank_headlines,
    prefilter_announcements,
    public_text,
)
from db import (
    DEFAULT_DB_PATH,
    get_analyzed_event_uids,
    get_connection,
    get_signal_stats_by_forecast_status,
    get_too_late_stats,
    init_db,
    insert_signal,
)
import actions
import actualites
from limites import remaining_analyses, take_lock, why_blocked
from market_math import (
    PARIS_TZ,
    compute_trade_levels,
    entry_overshoot_atr,
    fetch_market_snapshot,
    get_max_quote_age_minutes,
    is_market_open,
)

UTC_TZ = timezone.utc
console = Console()
# Every analysis made at full free quota carries this mark; statistics are never mixed with others.
CAMPAGNE = "test quota max"
CALENDAR_RESERVE = 10  # kept for scheduled releases when the daily quota runs low
TRIAL_RESERVE = 30  # trials and studies stop earlier, to leave room for possible signals
NEWS_PER_HOUR, TRIALS_PER_HOUR, STUDIES_PER_HOUR = 12, 4, 3  # spread the free quota over the day
GRAVE_EXTRA = 2  # two more per hour, for grave events only; the daily quotas do not change
COMPANY_THEMES = {"société américaine", "actualité boursière", "grande entreprise"}
LABELS_IMPREVUES = ("imprévue officielle", "imprévue recoupée", "imprévue source unique")


def _now_stamps() -> tuple[datetime, str, str, str]:
    now_utc = datetime.now(UTC_TZ).replace(microsecond=0)
    now_paris = now_utc.astimezone(PARIS_TZ)
    return (
        now_utc,
        now_utc.isoformat(),
        now_paris.strftime("%Y-%m-%d %H:%M %Z"),
        now_paris.strftime("%Y-%m-%d"),
    )


def _fmt_price(val: float | None, currency: str | None) -> str:
    if val is None:
        return "-"
    cur = f" {currency}" if currency else ""
    return f"{val:,.4f}{cur}".replace(",", " ")


def _print_forecast_comparison(conn) -> None:
    rows = conn.execute(
        """
        SELECT event_time_paris, country_code, importance, name,
               actual_raw, actual_source, forecast_raw, forecast_raw2, smt_confidence, forecast_status
        FROM calendar_events
        WHERE source = 'showmytrades'
        ORDER BY event_time_utc ASC
        """
    ).fetchall()
    if not rows:
        return
    tbl = Table(title="Prévisions de la semaine : ShowMyTrades (principal) vs biquote (contrôle)")
    tbl.add_column("Heure de Paris")
    tbl.add_column("Zone")
    tbl.add_column("Annonce")
    tbl.add_column("Réel", justify="right")
    tbl.add_column("Prév. SMT", justify="right")
    tbl.add_column("Prév. biquote", justify="right")
    tbl.add_column("Date conf.")
    tbl.add_column("Étiquette")
    for r in rows:
        stat = r["forecast_status"] or "-"
        if stat == "confirmée":
            stat_fmt = f"[green]{escape(f'[{stat}]')}[/green]"
        elif stat == "non confirmée":
            stat_fmt = f"[yellow]{escape(f'[{stat}]')}[/yellow]"
        elif stat == "sans_prevision_smt":
            stat_fmt = f"[red]{stat}[/red]"
        else:
            stat_fmt = stat
        tbl.add_row(
            r["event_time_paris"],
            r["country_code"],
            r["name"],
            f"{r['actual_raw']} ({r['actual_source']})" if r["actual_raw"] else "-",
            r["forecast_raw"] or "-",
            r["forecast_raw2"] or "-",
            r["smt_confidence"] or "-",
            stat_fmt,
        )
    console.print(tbl)


def _print_separate_stats(conn, is_test: bool) -> None:
    rows = get_signal_stats_by_forecast_status(conn, is_test=is_test, campagne=CAMPAGNE)
    tbl = Table(title=f"Statistiques séparées par étiquette de prévision ({'essai manuel' if is_test else CAMPAGNE})")
    tbl.add_column("Étiquette")
    tbl.add_column("Analyses", justify="right")
    tbl.add_column("Signaux émis", justify="right")
    tbl.add_column("Aucun signal", justify="right")
    tbl.add_column("En attente résultat", justify="right")
    by_status = {str(r["forecast_status"]): r for r in rows}
    # Always show the main categories, even at zero, so they are never mixed up.
    for label in dict.fromkeys(["confirmée", "non confirmée", "sans_chiffre", *LABELS_IMPREVUES, *by_status]):
        r = by_status.get(label, {})
        tbl.add_row(
            label,
            *(str(r.get(k, 0)) for k in ("total_analyses", "signals_emitted", "no_signals", "pending_outcomes")),
        )
    console.print(tbl)

    late = {r["forecast_status"]: r for r in get_too_late_stats(conn, is_test=is_test, campagne=CAMPAGNE)}
    late_tbl = Table(title=f"À part : cas « trop tard » ({'essai manuel' if is_test else CAMPAGNE})")
    late_tbl.add_column("Étiquette")
    late_tbl.add_column("Cas", justify="right")
    late_tbl.add_column("Âge moyen annonce (min)", justify="right")
    late_tbl.add_column("Dépassement moyen (ATR)", justify="right")
    for label in dict.fromkeys(["confirmée", "non confirmée", "sans_chiffre", *LABELS_IMPREVUES, *late]):
        r = late.get(label)
        if r:
            late_tbl.add_row(label, str(r["cases"]), f"{r['avg_age_minutes']:.1f}", f"{r['avg_overshoot_atr']:.2f}")
        else:
            late_tbl.add_row(label, "0", "-", "-")
    console.print(late_tbl)


def choose(conn, candidates: list[dict], quota: int, now: datetime) -> list[dict]:
    """Grave events first, then everything in order, as far as the free quotas allow."""
    left = remaining_analyses()
    news, studies = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(mode = 'étude'), 0) FROM signals WHERE is_test = 0 AND source_kind = 'imprevue' AND created_at_utc >= ?",
        ((now - timedelta(hours=1)).isoformat(),)).fetchone()
    us_open = is_market_open("AAPL", now)[0]
    chosen = []
    for c in candidates:
        if len(chosen) >= quota:
            break
        if c["source_kind"] == "imprevue":
            # Company news cannot give a signal while the exchange is closed: same pace as a trial.
            apart = c["mode"] or (c["event_type"] in COMPANY_THEMES and not us_open)
            if left <= (TRIAL_RESERVE if apart else CALENDAR_RESERVE) or news >= (TRIALS_PER_HOUR + (GRAVE_EXTRA if c.get("grave") else 0) if apart else NEWS_PER_HOUR):
                continue
            if c["mode"] == "étude":
                if studies >= STUDIES_PER_HOUR and not c.get("grave"):
                    continue
                studies += 1
            news += 1
        chosen.append(c)
        left -= 1
    return chosen


def run_analysis(is_test: bool = False, max_events: int = MAX_ANALYSES_PER_RUN) -> int:
    max_events = max(1, min(MAX_ANALYSES_PER_RUN, int(max_events)))
    conn = get_connection(DEFAULT_DB_PATH)
    init_db(conn)

    now_utc, now_utc_iso, now_paris_str, run_date_paris = _now_stamps()
    tag = "[bold yellow]TEST[/bold yellow]" if is_test else "[bold green]LIVE[/bold green]"

    left_today = remaining_analyses()
    quota = min(left_today, max_events)

    console.print(Panel.fit(
        f"Mode: {tag} | Prompt: [cyan]{PROMPT_VERSION}[/cyan] | "
        f"Date Paris: {now_paris_str} | "
        f"Analyses encore possibles aujourd'hui (quotas gratuits): {left_today} "
        f"| Max pub age: {MAX_PUBLICATION_AGE_MINUTES} min",
        title="Analyse IA — annonces prévues et imprévues",
    ))

    _print_forecast_comparison(conn)

    if quota <= 0:
        console.print("[yellow]Quotas gratuits des IA épuisés pour l'instant.[/yellow]")
        conn.close()
        return 0

    # 1. Pré-filtre sans IA : uniquement publiées (chiffre réel OU discours/communiqué),
    # prévisions vérifiées, et âge <= 15 minutes
    excluded_uids = set() if is_test else get_analyzed_event_uids(conn, is_test=False)
    candidates, stats = prefilter_announcements(
        conn,
        now_utc=now_utc,
        excluded_uids=excluded_uids,
        max_candidates=15,
        include_stale_published=False,
    )

    stats_tbl = Table(title="Bilan du filtre strict (sans IA — avant appel Gemini/Groq)")
    stats_tbl.add_column("Catégorie")
    stats_tbl.add_column("Nombre", justify="right")
    stats_tbl.add_row("Ignorées — à venir (non comptées)", str(stats["ignored_upcoming"]))
    stats_tbl.add_row("Ignorées — publiées sans chiffre réel (non envoyées aux IA)", str(stats["ignored_no_actual"]))
    stats_tbl.add_row("Bloquées — sans prévision ShowMyTrades (aucun signal)", str(stats["blocked_no_smt_forecast"]))
    stats_tbl.add_row("Bloquées — prévision non enregistrée avant publication", str(stats["blocked_forecast_not_recorded"]))
    stats_tbl.add_row(f"Bloquées — publiées depuis > {MAX_PUBLICATION_AGE_MINUTES} min (aucun signal)", str(stats["blocked_stale_pub"]))
    stats_tbl.add_row("Ignorées — déjà analysées en live", str(stats["ignored_already_analyzed"]))
    stats_tbl.add_row("[bold]Éligibles à l'analyse[/bold]", f"[bold]{len(candidates)}[/bold]")
    console.print(stats_tbl)

    if is_test:
        selected = [{**c, "mode": ""} for c in candidates if c["publication_age_minutes"] <= MAX_PUBLICATION_AGE_MINUTES][:quota]
    else:
        selected = choose(conn, candidates, quota, now_utc)

    if not selected:
        console.print(
            "[yellow]Aucune annonce éligible actuellement (publiée ≤ 15 min, chiffre réel + prévision ShowMyTrades, "
            "communiqué ou nouvelle imprévue). Aucun signal créé.[/yellow]"
        )
        _print_separate_stats(conn, is_test=is_test)
        conn.close()
        return 0

    # Two AIs at least are needed: otherwise keep the announcement for the next run.
    blocked = why_blocked("gemini") or (why_blocked("groq") and why_blocked("gptoss"))
    if blocked:
        console.print(f"[yellow]Analyse reportée : {blocked}[/yellow]")
        print(f"analyse reportée : {blocked}", file=sys.stderr)
        conn.close()
        return 1

    # 2. Analyse séparée des trois IA avec le MÊME prompt
    headlines = get_recent_central_bank_headlines(conn, limit=8)
    results_table = Table(title=f"Résultats d'analyse ({'TEST' if is_test else 'LIVE'} — {PROMPT_VERSION})")
    results_table.add_column("ID")
    results_table.add_column("Annonce")
    results_table.add_column("Âge pub.")
    results_table.add_column("Prév.")
    results_table.add_column("Gemini")
    results_table.add_column("Qwen")
    results_table.add_column("GPT-OSS")
    results_table.add_column("Verdict")
    results_table.add_column("Détails")

    unanswered = 0
    for ev in selected:
        if ev["origin"] == "SEC":
            try:  # the feed only gives the headings of the report
                ev["summary"] = actualites.sec_text(ev["url"]) or ev["summary"]
            except Exception as exc:
                print(f"texte SEC indisponible : {type(exc).__name__}", file=sys.stderr)
        prompt_text, prompt_sha = build_analysis_prompt(ev, headlines)
        gem_verdict, gem_raw, gem_err = call_gemini_signal(prompt_text)
        groq_verdict, groq_raw, groq_err = call_groq_signal(prompt_text)
        third_verdict, third_raw, third_err = call_third_signal(prompt_text)
        agreeing, vote, consensus_reason = count_votes(
            {"Gemini": (gem_verdict, gem_err), "Qwen": (groq_verdict, groq_err), "GPT-OSS": (third_verdict, third_err)}
        )

        if consensus_reason.startswith("erreur"):
            # Not recorded, so the next run tries again while the announcement is still fresh.
            print(f"analyse à refaire : {consensus_reason}", file=sys.stderr)
            unanswered += 1
            continue

        sig_now, sig_utc, sig_paris, sig_date_paris = _now_stamps()
        # Age at signal time, not at filter time: the AI calls also take time.
        published_at = datetime.fromisoformat(ev["published_at_utc"].replace("Z", "+00:00"))
        ev["publication_age_minutes"] = round((sig_now - published_at).total_seconds() / 60.0, 2)
        record: dict = {
            "created_at_utc": sig_utc,
            "created_at_paris": sig_paris,
            "run_date_paris": sig_date_paris,
            "is_test": is_test,
            "prompt_version": PROMPT_VERSION,
            "prompt_sha256": prompt_sha,
            "prompt_text": prompt_text,
            "calendar_event_id": ev["id"] if ev["source_kind"] == "calendar" else None,
            "source_kind": ev["source_kind"],
            "event_uid": ev["event_uid"],
            "event_name": ev["name"],
            "event_time_paris": ev["event_time_paris"],
            "published_at_utc": ev["published_at_utc"],
            "published_at_paris": ev["published_at_paris"],
            "publication_age_minutes": ev["publication_age_minutes"],
            "country_code": ev["country_code"],
            "importance": ev["importance"],
            "actual": ev["actual"],
            "forecast": ev["forecast"],
            "forecast_source2": ev.get("forecast_source2"),
            "forecast_value2": ev.get("forecast_value2"),
            "forecast_status": ev.get("forecast_status"),
            "forecast_note": ev.get("forecast_note"),
            "forecast_recorded_at_utc": ev.get("forecast_recorded_at_utc"),
            "actual_source": ev.get("actual_source"),
            "actual_delay_minutes": ev.get("actual_delay_minutes"),
            "previous": ev["previous"],
            "surprise_pct": ev["surprise_pct"],
            "gemini_model": GEMINI_MODEL,
            "gemini_raw": gem_raw or gem_err,
            "gemini_actif": gem_verdict.actif if gem_verdict else None,
            "gemini_direction": gem_verdict.direction if gem_verdict else None,
            "gemini_horizon": gem_verdict.horizon_jours if gem_verdict else None,
            "gemini_raisons_json": json.dumps(gem_verdict.raisons, ensure_ascii=False) if gem_verdict else None,
            "groq_model": GROQ_MODEL,
            "groq_raw": groq_raw or groq_err,
            "groq_actif": groq_verdict.actif if groq_verdict else None,
            "groq_direction": groq_verdict.direction if groq_verdict else None,
            "groq_horizon": groq_verdict.horizon_jours if groq_verdict else None,
            "groq_raisons_json": json.dumps(groq_verdict.raisons, ensure_ascii=False) if groq_verdict else None,
            "ia3_model": THIRD_MODEL,
            "ia3_raw": third_raw or third_err,
            "ia3_actif": third_verdict.actif if third_verdict else None,
            "ia3_direction": third_verdict.direction if third_verdict else None,
            "ia3_horizon": third_verdict.horizon_jours if third_verdict else None,
            "ia3_raisons_json": json.dumps(third_verdict.raisons, ensure_ascii=False) if third_verdict else None,
            "vote": vote or None,
            "campagne": CAMPAGNE,
            "mode": ev["mode"],
            "status": "aucun signal",
            "status_reason": consensus_reason,
        }

        detail = consensus_reason
        fstatus = ev.get("forecast_status") or "-"
        label_tag = f"[{fstatus}]" if fstatus in ("confirmée", "non confirmée") or fstatus.startswith("imprévue") else fstatus
        if fstatus == "sans_prevision_smt":
            record["status"] = "aucun signal"
            record["status_reason"] = f"sans prévision ShowMyTrades : {ev.get('forecast_note')}"
            detail = record["status_reason"]
        elif ev["mode"]:
            # Never a signal: the common opinion is only kept to check later whether it was right.
            why = f"source à l'essai ({ev['origin']})" if ev["mode"] == "essai" else "étude hors délai"
            detail = f"{label_tag} {why} : {consensus_reason}"
            if agreeing:
                try:
                    name, refusal = actions.verify(agreeing[0].actif, [v.entreprise for v in agreeing])
                except Exception as exc:
                    name, refusal = None, f"vérification impossible ({type(exc).__name__})"
                if refusal:
                    detail += f" ; action refusée : {refusal}"
                else:
                    record.update(symbol=agreeing[0].actif, direction=agreeing[0].direction,
                                  horizon_jours=int(agreeing[0].horizon_jours), nom_actif=name)
            record["status_reason"] = detail
        elif ev["publication_age_minutes"] > MAX_PUBLICATION_AGE_MINUTES:
            record["status"] = "aucun signal"
            record["status_reason"] = (
                f"publication trop ancienne ({ev['publication_age_minutes']} min > {MAX_PUBLICATION_AGE_MINUTES} min)"
            )
            detail = record["status_reason"]
        elif agreeing:
            symbol = agreeing[0].actif
            direction = agreeing[0].direction
            horizon = int(agreeing[0].horizon_jours)
            try:
                name, refusal = actions.verify(symbol, [v.entreprise for v in agreeing])
                if refusal:
                    raise actions.Refused(refusal)
                record["nom_actif"] = name
                record["explication"] = public_text(
                    [v.explication for v in agreeing], ev["name"],
                    f"Selon {len(agreeing)} IA sur 3, cette annonce peut faire {'monter' if direction == 'hausse' else 'baisser'} : {name}.",
                )
                record["risque"] = public_text(
                    [v.risque for v in agreeing], ev["name"], "Le marché a peut-être déjà réagi, ou l'annonce peut être démentie."
                )
                snap = fetch_market_snapshot(symbol, published_at=published_at)
                record.update(
                    {
                        "symbol": symbol,
                        "direction": direction,
                        "horizon_jours": horizon,
                        "price_at_signal": snap["price"],
                        "currency": snap["currency"],
                        "price_before": snap["price_before"],
                        "quote_time_utc": snap["quote_time_utc"],
                        "quote_time_paris": snap["quote_time_paris"],
                        "quote_age_minutes": snap["quote_age_minutes"],
                        "market_open": snap["market_open"],
                        "atr_daily": snap["atr_daily"],
                        "atr_pct": snap["atr_pct"],
                        "volatility_score": snap["volatility_score"],
                        "volatility_percentile": snap["volatility_percentile"],
                    }
                )
                before_time = snap["price_before_time"]
                if before_time is not None:
                    record["price_before_time_utc"] = before_time.isoformat()
                    record["price_before_time_paris"] = before_time.astimezone(PARIS_TZ).strftime("%Y-%m-%d %H:%M %Z")
                if not snap["market_open"]:
                    record["status"] = "aucun signal"
                    record["status_reason"] = f"{label_tag} marché fermé : {snap['market_reason']}"
                    detail = record["status_reason"]
                elif not snap["is_fresh"]:
                    record["status"] = "aucun signal"
                    record["status_reason"] = (
                        f"{label_tag} cours trop ancien ({snap['quote_age_minutes']} min > {snap['max_age_minutes']} min)"
                    )
                    detail = record["status_reason"]
                elif before_time is None or (
                    (published_at - before_time).total_seconds() / 60.0 > get_max_quote_age_minutes(symbol)
                ):
                    record["status_reason"] = f"{label_tag} pas de cours récent juste avant l'annonce"
                    detail = record["status_reason"]
                elif not snap["quote_after_announcement"]:
                    record["status_reason"] = (
                        f"{label_tag} dernier cours antérieur à l'annonce : impossible de vérifier la limite d'entrée"
                    )
                    detail = record["status_reason"]
                else:
                    levels = compute_trade_levels(
                        price=snap["price"],
                        atr_daily=snap["atr_daily"],
                        direction=direction,
                        horizon_jours=horizon,
                        signal_time_utc=sig_now,
                        price_before=snap["price_before"],
                    )
                    record.update(levels)
                    overshoot = entry_overshoot_atr(snap["price"], levels["entry_limit"], direction, snap["atr_daily"])
                    record["entry_overshoot_atr"] = overshoot
                    too_late = overshoot > 0
                    record["status"] = "trop tard" if too_late else "signal"
                    record["status_reason"] = f"{label_tag} {consensus_reason}, publication ≤ 15 min, marché ouvert et cours frais"
                    if too_late:
                        record["status_reason"] = (
                            f"{label_tag} trop tard : limite d'entrée déjà dépassée de {overshoot:.2f} ATR"
                        )
                    detail = (
                        f"{label_tag} {symbol} {direction} {horizon}j | "
                        f"avant={_fmt_price(snap['price_before'], snap['currency'])} | "
                        f"cours={_fmt_price(snap['price'], snap['currency'])} | "
                        f"entrée={_fmt_price(levels['entry_limit'], snap['currency'])} | "
                        f"stop={_fmt_price(levels['stop_loss'], snap['currency'])} | "
                        f"obj={_fmt_price(levels['take_profit'], snap['currency'])} | "
                        f"vol={snap['volatility_score']}/10 | exp={levels['expires_at_paris']}"
                    )
            except actions.Refused as exc:
                record["status_reason"] = detail = f"{label_tag} action refusée : {exc}"
            except Exception as exc:
                record["status"] = "aucun signal"
                record["status_reason"] = f"{label_tag} erreur données marché ({type(exc).__name__}: {exc})"
                detail = record["status_reason"]

        sig_id = insert_signal(conn, record)
        gem_sum = (
            f"{gem_verdict.actif}/{gem_verdict.direction}/{gem_verdict.horizon_jours}j"
            if gem_verdict
            else f"ERR: {gem_err}"
        )
        groq_sum = (
            f"{groq_verdict.actif}/{groq_verdict.direction}/{groq_verdict.horizon_jours}j"
            if groq_verdict
            else f"ERR: {groq_err}"
        )
        third_sum = f"{third_verdict.actif}/{third_verdict.direction}/{third_verdict.horizon_jours}j" if third_verdict else f"ERR: {third_err}"
        results_table.add_row(
            str(sig_id),
            ev["name"][:34],
            f"{ev['publication_age_minutes']:.1f}m",
            escape(label_tag),
            escape(gem_sum),
            escape(groq_sum),
            escape(third_sum),
            record["status"],
            escape(detail),
        )

    console.print(results_table)
    _print_separate_stats(conn, is_test=is_test)
    conn.close()
    return 1 if unanswered else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyse macro IA corrigée (sans site ni notifications).")
    parser.add_argument("--test", action="store_true", help="Mode TEST (is_test=1, statistiques à part).")
    parser.add_argument("--max-events", type=int, default=MAX_ANALYSES_PER_RUN, help="Max d'annonces par passage (plafond 5).")
    args = parser.parse_args()
    lock = take_lock("passage", wait_seconds=60)
    if lock is None:
        console.print("[yellow]Un autre passage est déjà en cours : rien n'est lancé.[/yellow]")
        return 3
    return run_analysis(is_test=args.test, max_events=args.max_events)


if __name__ == "__main__":
    sys.exit(main())
