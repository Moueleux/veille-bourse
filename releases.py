"""Publication des annonces : prévision figée avant l'heure, premier chiffre réel disponible, délais par source."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import Any

from forecast_verify import (
    _parse_utc,
    canonical_key,
    convert_suffix,
    find_matching_biquote_event,
    parse_smt_number,
)

UTC_TZ = timezone.utc
SMT = "showmytrades"
BIQUOTE = "biquote"

_SUFFIX_TO_MULT = {None: "none", "K": "thousands", "M": "millions", "B": "billions", "T": "trillions"}
_MULT_TO_SUFFIX = {v: k for k, v in _SUFFIX_TO_MULT.items()}

# Fields frozen together: the forecast and its label must describe the same instant.
_FROZEN = (
    "forecast", "forecast_raw", "forecast_updated_at", "forecast_source2", "forecast_value2",
    "forecast_raw2", "forecast_diff", "forecast_status", "forecast_note",
)


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC_TZ).replace(microsecond=0).isoformat()


def _record_forecast(conn: sqlite3.Connection, row: dict[str, Any], now_iso: str, bq_ok: bool = True) -> None:
    """Keep every distinct pre-release forecast, with first and last time it was seen."""
    last = conn.execute(
        "SELECT * FROM forecast_snapshots WHERE event_uid = ? ORDER BY id DESC LIMIT 1", (row["event_uid"],)
    ).fetchone()
    if last is None and row.get("forecast") is None:
        return
    # If biquote is down, keep the label already obtained for the same ShowMyTrades forecast.
    compared = ("forecast_raw", "forecast_value2", "forecast_status") if bq_ok else ("forecast_raw",)
    if last is not None and all(last[k] == row.get(k) for k in compared):
        conn.execute("UPDATE forecast_snapshots SET last_seen_utc = ? WHERE id = ?", (now_iso, last["id"]))
        return
    cols = ("event_uid", "event_time_utc", "first_seen_utc", "last_seen_utc", *_FROZEN)
    vals = (row["event_uid"], row["event_time_utc"], now_iso, now_iso, *(row.get(k) for k in _FROZEN))
    conn.execute(f"INSERT INTO forecast_snapshots ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", vals)


def _apply_frozen_forecast(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    """After release, only the last forecast recorded BEFORE the release counts."""
    snap = conn.execute(
        "SELECT * FROM forecast_snapshots WHERE event_uid = ? AND first_seen_utc < ? ORDER BY id DESC LIMIT 1",
        (row["event_uid"], row["event_time_utc"]),
    ).fetchone()
    if snap is None:
        row["forecast_recorded_at_utc"] = None
        return
    row.update({k: snap[k] for k in _FROZEN})
    row["forecast_recorded_at_utc"] = snap["first_seen_utc"]
    # Actual and previous must stay on the scale of the frozen forecast.
    current = _MULT_TO_SUFFIX.get(row.get("multiplier") or "none")
    target = parse_smt_number(snap["forecast_raw"])[2]
    if target and current and target != current:
        for k in ("actual", "previous"):
            row[k] = convert_suffix(row.get(k), current, target)
        row["multiplier"] = _SUFFIX_TO_MULT[target]


def biquote_actual(row: dict[str, Any], bq_events: list[dict[str, Any]]) -> float | None:
    """biquote actual on the ShowMyTrades scale, or None unless event and unit are certain."""
    match = find_matching_biquote_event(row, bq_events)
    if match is None or match.get("actual") is None:
        return None
    if (match.get("unit") == "percent") != (row.get("unit") == "percent"):
        return None
    bq_mult = str(match.get("multiplier") or "none").lower()
    if bq_mult not in _MULT_TO_SUFFIX:
        return None
    bq_sfx, sfx = _MULT_TO_SUFFIX[bq_mult], _MULT_TO_SUFFIX.get(row.get("multiplier") or "none")

    def scaled(value: Any) -> float | None:
        if value is None:
            return None
        if bq_sfx == sfx:
            return float(value)
        if sfx is None:  # ShowMyTrades gives no scale: ambiguous, do not guess
            return None
        factor = {None: 1.0, "K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}
        return round(float(value) * factor[bq_sfx] / factor[sfx], 6)

    if canonical_key(str(row.get("name") or "")) != canonical_key(str(match.get("name") or "")):
        # Approximate title: the previous figure must also agree before trusting the actual.
        prev, bq_prev = row.get("previous"), scaled(match.get("previous"))
        if prev is None or bq_prev is None or abs(prev - bq_prev) > max(0.02, 0.01 * abs(prev)):
            return None
    return scaled(match["actual"])


def _observe(conn: sqlite3.Connection, row: dict[str, Any], source: str, value: float | None, now: datetime) -> None:
    now_iso = _iso(now)
    conn.execute(
        "INSERT OR IGNORE INTO actual_observations (event_uid, source, event_time_utc) VALUES (?, ?, ?)",
        (row["event_uid"], source, row["event_time_utc"]),
    )
    if value is None:
        conn.execute(
            "UPDATE actual_observations SET last_absent_utc = ? WHERE event_uid = ? AND source = ? AND first_seen_utc IS NULL",
            (now_iso, row["event_uid"], source),
        )
        return
    delay = round((now - _parse_utc(row["event_time_utc"])).total_seconds() / 60.0, 2)
    conn.execute(
        """UPDATE actual_observations SET first_seen_utc = ?, delay_minutes = ?, actual = ?
           WHERE event_uid = ? AND source = ? AND first_seen_utc IS NULL""",
        (now_iso, delay, value, row["event_uid"], source),
    )


def _choose_actual(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    """First authorized source to give the figure wins; ShowMyTrades wins a tie. Never changed afterwards."""
    first = conn.execute(
        """SELECT * FROM actual_observations WHERE event_uid = ? AND first_seen_utc IS NOT NULL
           ORDER BY first_seen_utc, source = 'biquote' LIMIT 1""",
        (row["event_uid"],),
    ).fetchone()
    current, current_raw = row.get("actual"), row.get("actual_raw")
    row.update(actual=None, actual_raw=None, actual_source=None, actual_first_seen_utc=None, actual_delay_minutes=None)
    if first is None:
        return
    # A later revision never replaces the first figure, nor its display.
    raw = current_raw if first["source"] == SMT and current == first["actual"] else None
    if raw is None:
        sfx = _MULT_TO_SUFFIX.get(row.get("multiplier") or "none") or ""
        raw = f"{first['actual']:g}{sfx}{'%' if row.get('unit') == 'percent' else ''}"
    row.update(actual=first["actual"], actual_raw=raw, actual_source=first["source"],
               actual_first_seen_utc=first["first_seen_utc"], actual_delay_minutes=first["delay_minutes"])


def resolve_releases(
    conn: sqlite3.Connection,
    rows: list[dict[str, Any]],
    bq_events: list[dict[str, Any]],
    now: datetime,
    smt_ok: bool = True,
    bq_ok: bool = True,
) -> list[dict[str, Any]]:
    """Complete calendar rows before they are stored. `now` must be taken AFTER the downloads.

    If ShowMyTrades is down, recent stored events are reused so biquote can still supply the actual.
    """
    if not smt_ok:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM calendar_events WHERE source = ? AND event_time_utc BETWEEN ? AND ?",
            (SMT, _iso(now - timedelta(hours=6)), _iso(now)),
        )]
    for row in rows:
        event_dt = _parse_utc(row["event_time_utc"])
        if event_dt is None:
            continue
        if now < event_dt:
            row.update(actual_source=None, actual_first_seen_utc=None, actual_delay_minutes=None,
                       forecast_recorded_at_utc=None)
            if smt_ok:
                _record_forecast(conn, row, _iso(now), bq_ok)
            continue
        _apply_frozen_forecast(conn, row)
        if smt_ok:
            _observe(conn, row, SMT, row.get("actual"), now)
        if bq_ok:
            _observe(conn, row, BIQUOTE, biquote_actual(row, bq_events), now)
        _choose_actual(conn, row)
    conn.commit()
    return rows


MAX_CHECK_GAP_MINUTES = 5


def _is_measured(o: sqlite3.Row) -> bool:
    since = _parse_utc(o["last_absent_utc"] or o["event_time_utc"])
    return (_parse_utc(o["first_seen_utc"]) - since).total_seconds() <= MAX_CHECK_GAP_MINUTES * 60


def delay_stats(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Observed delay per source.

    A delay counts as measured only if the previous check (or the release itself) was at most
    MAX_CHECK_GAP_MINUTES earlier: otherwise it reflects our own absence, not the source.
    """
    out = []
    for source in (SMT, BIQUOTE):
        obs = conn.execute(
            "SELECT * FROM actual_observations WHERE source = ? AND first_seen_utc IS NOT NULL", (source,)
        ).fetchall()
        good = [o["delay_minutes"] for o in obs if _is_measured(o)]
        firsts = conn.execute("SELECT COUNT(*) FROM calendar_events WHERE actual_source = ?", (source,)).fetchone()[0]
        out.append({
            "source": source, "seen": len(obs), "first": firsts, "measured": len(good),
            "median": round(median(good), 1) if good else None,
            "min": min(good) if good else None, "max": max(good) if good else None,
        })
    return out
