from __future__ import annotations

import calendar as cal_mod
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from zoneinfo import ZoneInfo

import feedparser
import yfinance as yf

from limites import http_get
from forecast_verify import (
    convert_suffix,
    cross_check_with_biquote,
    fetch_biquote_events,
    fetch_showmytrades_events,
    parse_smt_number,
)

PARIS_TZ = ZoneInfo("Europe/Paris")
UTC_TZ = timezone.utc

USER_AGENT = "veille-bourse-collector/1.0 (+personal-research)"

BIQUOTE_CALENDAR_URL = "https://api.biquote.io/api/calendar"
CALENDAR_COUNTRIES = ("US", "EU")
CALENDAR_IMPACTS = ("high", "medium")

OFFICIAL_RSS_FEEDS = (
    {
        "institution": "FED",
        "feed_name": "FRB Press Releases (All)",
        "url": "https://www.federalreserve.gov/feeds/press_all.xml",
    },
    {
        "institution": "FED",
        "feed_name": "FRB Monetary Policy",
        "url": "https://www.federalreserve.gov/feeds/press_monetary.xml",
    },
    {
        "institution": "BCE",
        "feed_name": "ECB Press Releases & Speeches",
        "url": "https://www.ecb.europa.eu/rss/press.html",
    },
    {
        "institution": "BCE",
        "feed_name": "ECB Market Information Dissemination (MID)",
        "url": "https://mid.ecb.europa.eu/rss/mid.xml",
    },
)

# Stocks are chosen by the AIs and priced only when a signal is examined.
SYMBOLS = ("BTC-USD", "ETH-USD", "GC=F")


def utc_now_iso() -> str:
    return datetime.now(UTC_TZ).replace(microsecond=0).isoformat()


def _parse_iso_to_utc_paris(iso_str: str) -> tuple[str, str]:
    normalized = iso_str.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC_TZ)
    dt_utc = dt.astimezone(UTC_TZ)
    dt_paris = dt_utc.astimezone(PARIS_TZ)
    return dt_utc.isoformat(), dt_paris.strftime("%Y-%m-%d %H:%M %Z")


def _canonical_rss_link(link: str) -> str:
    # Normalize ECB double slashes (e.g. ecb.europa.eu//press/...)
    return link.strip().replace(".europa.eu//", ".europa.eu/")


def _entry_to_utc_paris(entry: Any) -> tuple[str | None, str | None]:
    parsed_struct = entry.get("published_parsed") or entry.get("updated_parsed")
    if parsed_struct is not None:
        ts = cal_mod.timegm(parsed_struct)
        dt_utc = datetime.fromtimestamp(ts, tz=UTC_TZ)
        dt_paris = dt_utc.astimezone(PARIS_TZ)
        return dt_utc.isoformat(), dt_paris.strftime("%Y-%m-%d %H:%M %Z")

    raw_date = entry.get("published") or entry.get("updated")
    if raw_date:
        try:
            dt = parsedate_to_datetime(raw_date)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC_TZ)
            dt_utc = dt.astimezone(UTC_TZ)
            dt_paris = dt_utc.astimezone(PARIS_TZ)
            return dt_utc.isoformat(), dt_paris.strftime("%Y-%m-%d %H:%M %Z")
        except (TypeError, ValueError):
            pass

    return None, None


def collect_calendar(days_back: int = 1, days_ahead: int = 7) -> dict[str, Any]:
    """Collect US & EU high/medium macro events with ShowMyTrades as PRIMARY source.

    biquote.io is used strictly as a secondary cross-check:
      - concordant -> 'confirmée' (signal allowed, labeled)
      - divergent / absent in biquote -> 'non confirmée' (signal allowed, labeled)
      - missing ShowMyTrades forecast on numeric release -> 'sans_prevision_smt' (no signal)
      - speech / event without figures -> 'sans_chiffre' (AI allowed)

    Returns rows, errors, the raw biquote events (needed for actuals) and whether each source answered.
    """
    fetched_at = utc_now_iso()
    rows_by_uid: dict[str, dict[str, Any]] = {}
    errors: list[str] = []

    smt_events, smt_err = fetch_showmytrades_events(days=max(1, days_ahead))
    if smt_err:
        errors.append(smt_err)

    bq_events, bq_errors = fetch_biquote_events(days_back=days_back, days_ahead=days_ahead + 1)
    errors.extend(bq_errors)

    for item in smt_events:
        cur = str(item.get("currency") or "").upper()
        importance = str(item.get("impact") or "").lower()
        raw_time = item.get("time")
        raw_id = item.get("id")
        if cur not in ("USD", "EUR") or importance not in CALENDAR_IMPACTS:
            continue
        if not raw_time or not raw_id:
            continue

        code = "US" if cur == "USD" else "EU"
        event_utc, event_paris = _parse_iso_to_utc_paris(str(raw_time))
        uid = str(raw_id)

        actual_raw = (item.get("actual") or "").strip() or None
        forecast_raw = (item.get("forecast") or "").strip() or None
        previous_raw = (item.get("previous") or "").strip() or None
        actual_val, actual_unit, actual_sfx = parse_smt_number(actual_raw)
        forecast_val, forecast_unit, forecast_sfx = parse_smt_number(forecast_raw)
        previous_val, previous_unit, previous_sfx = parse_smt_number(previous_raw)

        unit = forecast_unit or actual_unit or previous_unit or "none"
        sfx = forecast_sfx or actual_sfx or previous_sfx
        # Same scale for all three figures, otherwise the surprise is wrong (1.10M vs 990K).
        actual_val = convert_suffix(actual_val, actual_sfx, sfx)
        previous_val = convert_suffix(previous_val, previous_sfx, sfx)
        multiplier = {"K": "thousands", "M": "millions", "B": "billions", "T": "trillions"}.get(sfx or "", "none")

        base_row: dict[str, Any] = {
            "source": "showmytrades",
            "event_uid": uid,
            "country_code": code,
            "currency": cur,
            "name": str(item.get("title") or "").strip(),
            "importance": importance,
            "event_time_utc": event_utc,
            "event_time_paris": event_paris,
            "actual": actual_val,
            "forecast": forecast_val,
            "previous": previous_val,
            "revised_previous": None,
            "actual_raw": actual_raw,
            "forecast_raw": forecast_raw,
            "previous_raw": previous_raw,
            "unit": unit,
            "multiplier": multiplier,
            "source_url": "https://showmytrades.com/tools/economic-calendar",
            "smt_confidence": item.get("confidence"),
            "smt_status": item.get("status"),
            "forecast_updated_at": item.get("forecast_updated_at") or None,
            "fetched_at_utc": fetched_at,
        }
        base_row.update(cross_check_with_biquote(base_row, bq_events))
        rows_by_uid[uid] = base_row

    rows = sorted(rows_by_uid.values(), key=lambda r: (r["event_time_utc"], r["country_code"], r["name"]))
    return {"rows": rows, "errors": errors, "bq_events": bq_events, "smt_ok": smt_err is None, "bq_ok": not bq_errors}


def collect_rss() -> tuple[list[dict[str, Any]], list[str]]:
    """Collect official Fed and ECB RSS feeds."""
    fetched_at = utc_now_iso()
    headers = {"User-Agent": USER_AGENT}
    rows_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    errors: list[str] = []

    for feed_cfg in OFFICIAL_RSS_FEEDS:
        institution = feed_cfg["institution"]
        feed_name = feed_cfg["feed_name"]
        url = feed_cfg["url"]
        try:
            resp = http_get(f"rss {feed_name}", url, headers=headers, timeout=20)
            resp.raise_for_status()
            parsed = feedparser.parse(resp.content)
            if parsed.bozo and not parsed.entries:
                errors.append(f"{feed_name}: flux RSS invalide ({parsed.bozo_exception})")
                continue

            for entry in parsed.entries:
                raw_link = str(entry.get("link") or "").strip()
                link = _canonical_rss_link(raw_link)
                title = str(entry.get("title") or "").strip()
                if not link or not title:
                    continue

                # Use canonical link as primary dedup key so an item appearing in both
                # Fed All and Fed Monetary Policy is stored only once per institution.
                item_uid = link
                pub_utc, pub_paris = _entry_to_utc_paris(entry)
                summary = str(entry.get("summary") or entry.get("description") or "").strip() or None

                key = (institution, item_uid)
                if key not in rows_by_key:
                    rows_by_key[key] = {
                        "institution": institution,
                        "feed_name": feed_name,
                        "feed_url": url,
                        "item_uid": item_uid,
                        "title": title,
                        "link": link,
                        "summary": summary,
                        "published_at_utc": pub_utc,
                        "published_at_paris": pub_paris,
                        "fetched_at_utc": fetched_at,
                    }
        except Exception as exc:
            errors.append(f"{feed_name}: {type(exc).__name__}: {exc}")

    return list(rows_by_key.values()), errors


def collect_quotes(symbols: tuple[str, ...] = SYMBOLS) -> tuple[list[dict[str, Any]], list[str]]:
    """Collect latest quote and exact bar timestamp for each ticker using yfinance."""
    fetched_at = utc_now_iso()
    rows: list[dict[str, Any]] = []
    errors: list[str] = []

    for symbol in symbols:
        try:
            ticker = yf.Ticker(symbol)
            hist = None
            interval_used = ""

            for period, interval in (("5d", "1m"), ("5d", "5m"), ("1mo", "1d")):
                df = ticker.history(period=period, interval=interval, auto_adjust=False)
                if df is not None and not df.empty and "Close" in df.columns:
                    df = df.dropna(subset=["Close"])
                    if not df.empty:
                        hist = df
                        interval_used = interval
                        break

            if hist is None or hist.empty:
                errors.append(f"{symbol}: aucune donnée retournée par yfinance")
                continue

            last_idx = hist.index[-1]
            price = float(hist["Close"].iloc[-1])

            if getattr(last_idx, "tzinfo", None) is None:
                dt_utc = last_idx.to_pydatetime().replace(tzinfo=UTC_TZ)
            else:
                dt_utc = last_idx.to_pydatetime().astimezone(UTC_TZ)
            dt_paris = dt_utc.astimezone(PARIS_TZ)

            currency: str | None = None
            try:
                info = ticker.info
                if isinstance(info, dict):
                    currency = info.get("currency")
            except Exception:
                currency = None

            rows.append(
                {
                    "symbol": symbol,
                    "price": round(price, 6),
                    "currency": currency,
                    "interval_used": interval_used,
                    "quote_time_utc": dt_utc.isoformat(),
                    "quote_time_paris": dt_paris.strftime("%Y-%m-%d %H:%M %Z"),
                    "fetched_at_utc": fetched_at,
                }
            )
        except Exception as exc:
            errors.append(f"{symbol}: {type(exc).__name__}: {exc}")

    return rows, errors
