"""Suit chaque signal après son émission : stop touché (annulé, définitif) ou limite d'entrée dépassée (trop tard).

Même règle que le Pine Script du site. Les cours et les niveaux restent dans la base chiffrée : seul l'état est publié.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import yfinance as yf

import lanceur
from db import get_connection, init_db
from market_math import is_market_open

CANCELLED, LATE = "annulé", "trop tard"
Bar = tuple[datetime, timedelta, float, float, float]  # start, length, low, high, close


def evaluate(row, bars: list[Bar]) -> tuple[str, datetime] | None:
    """State given by the bars after the signal, with its time; None when there is no price after the signal."""
    up = 1 if row["direction"] == "hausse" else -1
    signal, end = (datetime.fromisoformat(row[k]) for k in ("created_at_utc", "expires_at_utc"))
    last = None
    for start, length, low, high, close in bars:
        if start + length <= signal or start > end:
            continue
        # In the bar already running at the signal, lows and highs may be older than the signal: only its close counts.
        worst = (low if up > 0 else high) if start >= signal else close
        if up * (worst - row["stop_loss"]) <= 0:
            return CANCELLED, max(start, signal)
        last = close, max(start, signal)
    if last is None:
        return None
    return (LATE if up * (last[0] - row["entry_limit"]) > 0 else ""), last[1]


def fetch_bars(symbol: str, period: str = "5d", intervals: tuple[tuple[str, int], ...] = (("1m", 1), ("5m", 5))) -> list[Bar]:
    for interval, minutes in intervals:
        df = yf.Ticker(symbol).history(period=period, interval=interval, auto_adjust=False)
        if df is None or df.empty:
            continue
        df = df.dropna(subset=["Low", "High", "Close"])
        if not df.empty:
            index = df.index.tz_localize("UTC") if df.index.tz is None else df.index.tz_convert("UTC")
            return [(t.to_pydatetime(), timedelta(minutes=minutes), float(lo), float(hi), float(c))
                    for t, lo, hi, c in zip(index, df["Low"], df["High"], df["Close"])]
    raise ValueError("aucun cours")


def is_due(row, now: datetime) -> bool:
    """Prices move only while the market is open; free quotes arrive late, hence the margin after the close."""
    if any(is_market_open(row["symbol"], now - timedelta(minutes=m))[0] for m in (0, 30)):
        return True
    return row["suivi_utc"] is None or now - datetime.fromisoformat(row["suivi_utc"]) > timedelta(hours=6)


def follow(now: datetime | None = None) -> tuple[int, int, int]:
    """Return (followed, newly cancelled, failed symbols). A cancelled signal is never looked at again."""
    now = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    conn = get_connection(lanceur.DB_PATH)
    try:
        init_db(conn)
        rows = [r for r in conn.execute(
            """SELECT * FROM signals WHERE status IN ('signal', 'trop tard') AND COALESCE(etat, '') != ?
                 AND stop_loss IS NOT NULL AND entry_limit IS NOT NULL AND expires_at_utc >= ?""",
            (CANCELLED, (now - timedelta(days=1)).isoformat()),
        ) if is_due(r, now)]
        followed = cancelled = failed = 0
        for symbol in sorted({r["symbol"] for r in rows}):
            try:
                bars = fetch_bars(symbol)
            except Exception:  # retried at the next run, from the signal time: nothing is skipped
                failed += 1
                continue
            for r in (r for r in rows if r["symbol"] == symbol):
                followed += 1
                result = evaluate(r, bars)
                state, at = (r["etat"] or "", None) if result is None else result
                if state == LATE and r["status"] == LATE:
                    state = ""  # already published as too late, for good
                if state != (r["etat"] or ""):
                    cancelled += state == CANCELLED
                    conn.execute("UPDATE signals SET etat = ?, etat_utc = ?, etat_vu_utc = ? WHERE id = ?",
                                 (state, at.isoformat(timespec="seconds"), now.isoformat(), r["id"]))
                conn.execute("UPDATE signals SET suivi_utc = ? WHERE id = ?", (now.isoformat(), r["id"]))
        conn.commit()
        return followed, cancelled, failed
    finally:
        conn.close()
