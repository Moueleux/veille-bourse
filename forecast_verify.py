from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from typing import Any

from limites import DATA_DIR, http_get

UTC_TZ = timezone.utc
SMT_CACHE_PATH = DATA_DIR / "cache_showmytrades.json"
USER_AGENT = "veille-bourse-collector/1.0 (+personal-research)"
SHOWMYTRADES_URL = "https://showmytrades.com/api/public/calendar/v1"
BIQUOTE_CALENDAR_URL = "https://api.biquote.io/api/calendar"

# Explicit synonyms mapping ShowMyTrades titles <-> biquote indicator names.
_ALIASES: dict[str, str] = {
    "core personal consumption expenditure price index mom": "core pce price index mom",
    "core personal consumption expenditure price index yoy": "core pce price index yoy",
    "personal consumption expenditures price index mom": "pce price index mom",
    "personal consumption expenditures price index yoy": "pce price index yoy",
    "gross domestic product annualized": "gdp qoq",
    "gross domestic product price index": "gdp price index qoq",
    "durable goods orders ex transportation": "core durable goods orders mom",
    "durable goods orders": "durable goods orders mom",
    "new home sales mom": "new home sales",
    "new home sales change mom": "new home sales mom",
    "personal spending": "personal spending mom",
    "personal income mom": "personal income mom",
    "cb consumer confidence": "cb consumer confidence index",
    "consumer confidence": "cb consumer confidence index",
    "chicago pmi": "mni chicago business barometer",
    "housing price index mom": "hpi mom",
    "durable goods orders ex defense": "durable goods orders excl defense mom",
    "nondefense capital goods orders ex aircraft": "nondefense capital goods orders excl aircraft mom",
}


def normalize_title(title: str) -> str:
    s = title.lower().strip()
    s = s.replace("m/m", "mom").replace("y/y", "yoy").replace("q/q", "qoq")
    s = re.sub(r"\([^)]*\)", " ", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def canonical_key(title: str) -> str:
    norm = normalize_title(title)
    return normalize_title(_ALIASES.get(norm, norm))


def parse_smt_number(raw: Any) -> tuple[float | None, str | None, str | None]:
    """Parse ShowMyTrades numeric string (e.g. '0.2%', '0.66M', '190K', '101.6').

    Returns (value, unit_hint, suffix). Keeps None for empty strings.
    """
    if raw is None:
        return None, None, None
    s = str(raw).strip()
    if not s or s in ("-", "N/A"):
        return None, None, None
    unit = "percent" if "%" in s else "none"
    s_clean = s.replace(",", "").replace("$", "").replace("€", "").replace("%", "").strip()
    m = re.match(r"^([+-]?\d+(?:\.\d+)?)\s*([kKmMbBtT]?)$", s_clean)
    if not m:
        return None, unit, None
    return float(m.group(1)), unit, (m.group(2).upper() or None)


_SUFFIX_FACTORS = {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}
_MULTIPLIER_FACTORS = {"none": 1.0, "thousands": 1e3, "millions": 1e6, "billions": 1e9, "trillions": 1e12}


def convert_suffix(value: float | None, from_suffix: str | None, to_suffix: str | None) -> float | None:
    """Express a value in another K/M/B/T suffix (e.g. 1.10 'M' -> 1100 'K')."""
    if value is None or from_suffix == to_suffix or from_suffix is None or to_suffix is None:
        return value
    return round(value * _SUFFIX_FACTORS[from_suffix] / _SUFFIX_FACTORS[to_suffix], 6)


def scale_smt_to_biquote(raw_smt: Any, bq_multiplier: str | None) -> float | None:
    """Scale ShowMyTrades value to match biquote's unit/multiplier for fair comparison."""
    val, _, suffix = parse_smt_number(raw_smt)
    if val is None or suffix is None:
        return val
    target = _MULTIPLIER_FACTORS.get((bq_multiplier or "none").lower())
    if target is None:
        return val
    return round(val * _SUFFIX_FACTORS[suffix] / target, 6)


_SPEECH_KEYWORDS = ("speech", "speaks", "statement", "minutes", "press conference")
# Numeric releases whose title nevertheless contains a speech keyword.
_NUMERIC_TITLES = ("budget statement",)


def is_non_numeric_event(title: Any, *figures: Any) -> bool:
    """True only for speeches/communiqués: speech-like title AND no figure at all."""
    low = str(title or "").lower()
    if any(k in low for k in _NUMERIC_TITLES) or any(f is not None for f in figures):
        return False
    return any(k in low for k in _SPEECH_KEYWORDS)


def fetch_showmytrades_events(days: int = 7) -> tuple[list[dict[str, Any]], str | None]:
    """Fetch primary authorized free calendar from ShowMyTrades API v1.

    Conditional request (ETag): an unchanged calendar costs the server nothing, as its docs recommend.
    """
    params = {"currency": "USD,EUR", "impact": "high,medium", "days": max(1, min(30, int(days)))}
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    try:
        cache = json.loads(SMT_CACHE_PATH.read_text())
        if cache["params"] == params:
            headers["If-None-Match"] = cache["etag"]
    except (OSError, ValueError, KeyError):
        cache = None
    try:
        resp = http_get("showmytrades", SHOWMYTRADES_URL, params=params, headers=headers, timeout=20)
        if resp.status_code == 304 and cache:
            return cache["events"], None
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
            return [], "showmytrades: format inattendu"
        events = payload["events"]
        if resp.headers.get("ETag"):
            SMT_CACHE_PATH.parent.mkdir(exist_ok=True)
            SMT_CACHE_PATH.write_text(json.dumps({"params": params, "etag": resp.headers["ETag"], "events": events}))
        return events, None
    except Exception as exc:
        return [], f"showmytrades: {type(exc).__name__}: {exc}"


def fetch_biquote_events(days_back: int = 1, days_ahead: int = 7) -> tuple[list[dict[str, Any]], list[str]]:
    """Fetch secondary authorized free calendar from biquote.io for cross-checking."""
    now_utc = datetime.now(UTC_TZ)
    date_from = (now_utc.date() - timedelta(days=days_back)).isoformat()
    date_to = (now_utc.date() + timedelta(days=days_ahead)).isoformat()
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    all_events: list[dict[str, Any]] = []
    errors: list[str] = []

    for country in ("US", "EU"):
        try:
            resp = http_get(
                "biquote",
                BIQUOTE_CALENDAR_URL,
                params={
                    "countries": country,
                    "from": date_from,
                    "to": date_to,
                    "limit": 500,
                },
                headers=headers,
                timeout=20,
            )
            resp.raise_for_status()
            payload = resp.json()
            if isinstance(payload, list):
                all_events.extend(payload)
            else:
                errors.append(f"biquote ({country}): format inattendu")
        except Exception as exc:
            errors.append(f"biquote ({country}): {type(exc).__name__}: {exc}")

    return all_events, errors


def _parse_utc(iso_str: str) -> datetime | None:
    if not iso_str:
        return None
    s = iso_str.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        return dt.astimezone(UTC_TZ) if dt.tzinfo else dt.replace(tzinfo=UTC_TZ)
    except ValueError:
        return None


def find_matching_biquote_event(
    smt_event: dict[str, Any],
    bq_events: list[dict[str, Any]],
) -> dict[str, Any] | None:
    smt_cur = str(smt_event.get("currency") or "").upper()
    smt_dt = _parse_utc(str(smt_event.get("event_time_utc") or ""))
    if smt_dt is None:
        return None
    smt_title = str(smt_event.get("name") or "")
    if re.search(r"\([A-Z]{2}\)\s*$", smt_title):
        return None  # national figure, e.g. "(ES)": biquote is only queried for US and euro area
    smt_key = canonical_key(smt_title)
    smt_norm = normalize_title(smt_title)

    best_match: dict[str, Any] | None = None
    best_score = 0.0

    for be in bq_events:
        if str(be.get("currency") or "").upper() != smt_cur:
            continue
        be_dt = _parse_utc(str(be.get("time") or ""))
        if be_dt is None:
            continue
        if abs((smt_dt - be_dt).total_seconds()) > 300:
            continue

        be_name = str(be.get("name") or "")
        be_key = canonical_key(be_name)
        be_norm = normalize_title(be_name)

        if smt_key == be_key or smt_norm == be_norm:
            return be

        for token in ("core", "mom", "yoy", "qoq"):
            if (token in smt_norm.split()) != (token in be_norm.split()):
                score = 0.0
                break
        else:
            score = max(
                SequenceMatcher(None, smt_key, be_key).ratio(),
                SequenceMatcher(None, smt_norm, be_norm).ratio(),
            )

        if score >= 0.80 and score > best_score:
            best_score = score
            best_match = be

    return best_match


def cross_check_with_biquote(
    smt_event: dict[str, Any],
    bq_events: list[dict[str, Any]],
) -> dict[str, Any]:
    """Cross-check a PRIMARY ShowMyTrades event against SECONDARY biquote.io.

    Status rules (per user specification):
      - Speeches / events without figure: 'sans_chiffre' (AI allowed)
      - Numeric release WITHOUT ShowMyTrades forecast: 'sans_prevision_smt' (NO signal)
      - ShowMyTrades forecast MATCHES biquote: 'confirmée' (signal allowed, labeled)
      - ShowMyTrades forecast DIVERGES or lacks biquote confirmation: 'non confirmée' (signal allowed, labeled)
    """
    smt_raw = smt_event.get("forecast_raw")
    smt_actual = smt_event.get("actual")
    smt_forecast = smt_event.get("forecast")

    if is_non_numeric_event(smt_event.get("name"), smt_actual, smt_forecast, smt_event.get("previous")):
        return {
            "event_type": "event",
            "forecast_source2": None,
            "forecast_value2": None,
            "forecast_raw2": None,
            "forecast_diff": None,
            "forecast_status": "sans_chiffre",
            "forecast_note": "discours/événement sans prévision chiffrée",
        }

    # Missing primary ShowMyTrades forecast for a numeric indicator -> NO signal
    if smt_forecast is None:
        return {
            "event_type": "indicator",
            "forecast_source2": "biquote",
            "forecast_value2": None,
            "forecast_raw2": None,
            "forecast_diff": None,
            "forecast_status": "sans_prevision_smt",
            "forecast_note": "aucune prévision ShowMyTrades — aucun signal autorisé",
        }

    match = find_matching_biquote_event(smt_event, bq_events)
    if match is None:
        return {
            "event_type": "indicator",
            "forecast_source2": "biquote",
            "forecast_value2": None,
            "forecast_raw2": None,
            "forecast_diff": None,
            "forecast_status": "non confirmée",
            "forecast_note": "aucune correspondance dans biquote",
        }

    bq_forecast = match.get("forecast")
    if bq_forecast is None:
        return {
            "event_type": "indicator",
            "forecast_source2": "biquote",
            "forecast_value2": None,
            "forecast_raw2": None,
            "forecast_diff": None,
            "forecast_status": "non confirmée",
            "forecast_note": "prévision absente dans biquote",
        }

    smt_scaled = scale_smt_to_biquote(smt_raw, match.get("multiplier"))
    if smt_scaled is None:
        smt_scaled = float(smt_forecast)

    diff = round(float(smt_scaled) - float(bq_forecast), 4)
    tol = max(0.02, 0.01 * abs(float(smt_scaled)))
    if abs(diff) <= tol:
        return {
            "event_type": "indicator",
            "forecast_source2": "biquote",
            "forecast_value2": float(bq_forecast),
            "forecast_raw2": str(bq_forecast),
            "forecast_diff": diff,
            "forecast_status": "confirmée",
            "forecast_note": f"concordant (ShowMyTrades={smt_scaled} vs biquote={bq_forecast}, écart {diff:+.4g})",
        }

    return {
        "event_type": "indicator",
        "forecast_source2": "biquote",
        "forecast_value2": float(bq_forecast),
        "forecast_raw2": str(bq_forecast),
        "forecast_diff": diff,
        "forecast_status": "non confirmée",
        "forecast_note": f"divergent (ShowMyTrades={smt_scaled} vs biquote={bq_forecast}, écart {diff:+.4g})",
    }
