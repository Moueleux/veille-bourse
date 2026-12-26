from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import yfinance as yf
from ta.volatility import AverageTrueRange

UTC_TZ = timezone.utc
PARIS_TZ = ZoneInfo("Europe/Paris")
NY_TZ = ZoneInfo("America/New_York")

# Maximum allowed age (in minutes) for a quote to be considered fresh.
MAX_QUOTE_AGE_MINUTES: dict[str, int] = {
    "BTC-USD": 15,
    "ETH-USD": 15,
    "NVDA": 15,
    "TTE.PA": 15,
    "GC=F": 30,  # Yahoo free futures feed typically carries ~10-15 min delay
}


def get_max_quote_age_minutes(symbol: str) -> int:
    return MAX_QUOTE_AGE_MINUTES.get(symbol, 15)


def is_market_open(symbol: str, now_utc: datetime | None = None) -> tuple[bool, str]:
    """Check whether the market for the given symbol is currently open."""
    if now_utc is None:
        now_utc = datetime.now(UTC_TZ)
    elif now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=UTC_TZ)
    else:
        now_utc = now_utc.astimezone(UTC_TZ)

    # Crypto trades 24/7
    if symbol in ("BTC-USD", "ETH-USD"):
        return True, "marché crypto 24/7 ouvert"

    # Euronext Paris (Mon-Fri 09:00-17:30 Europe/Paris)
    if symbol == "TTE.PA":
        local = now_utc.astimezone(PARIS_TZ)
        if local.weekday() >= 5:
            return False, "Euronext Paris fermé (week-end)"
        if (local.month, local.day) in ((1, 1), (5, 1), (12, 25), (12, 26)):
            return False, "Euronext Paris fermé (jour férié)"
        if time(9, 0) <= local.time() <= time(17, 30):
            return True, "Euronext Paris ouvert"
        return False, f"Euronext Paris fermé ({local.strftime('%H:%M %Z')}, horaires 09:00-17:30)"

    # US Equities NYSE/NASDAQ (Mon-Fri 09:30-16:00 America/New_York)
    if symbol == "NVDA":
        local = now_utc.astimezone(NY_TZ)
        if local.weekday() >= 5:
            return False, "marché US fermé (week-end)"
        if (local.month, local.day) in ((1, 1), (7, 4), (12, 25)):
            return False, "marché US fermé (jour férié)"
        if time(9, 30) <= local.time() <= time(16, 0):
            return True, "marché US ouvert"
        return False, f"marché US fermé ({local.strftime('%H:%M %Z')}, horaires 09:30-16:00)"

    # COMEX Gold Futures GC=F (Sun 18:00 - Fri 17:00 ET, daily break 17:00-18:00 ET)
    if symbol == "GC=F":
        local = now_utc.astimezone(NY_TZ)
        wd = local.weekday()  # Mon=0 .. Sun=6
        t = local.time()
        if wd == 5:
            return False, "COMEX fermé (samedi)"
        if wd == 6 and t < time(18, 0):
            return False, "COMEX fermé (ouverture dimanche 18:00 ET)"
        if wd == 4 and t >= time(17, 0):
            return False, "COMEX fermé (fin de session vendredi 17:00 ET)"
        if time(17, 0) <= t < time(18, 0):
            return False, "COMEX pause quotidienne (17:00-18:00 ET)"
        return True, "COMEX ouvert"

    return False, f"horaires inconnus pour {symbol}"


def price_before_announcement(quote_df: Any, interval: str, published_at: datetime) -> tuple[float, datetime] | None:
    """Close of the last bar entirely finished at the announcement time, with that bar's end time."""
    length = timedelta(minutes=5 if interval == "5m" else 1)
    pub = published_at.astimezone(UTC_TZ)
    for ts, close in zip(reversed(quote_df.index), reversed(quote_df["Close"].tolist())):
        start = ts.to_pydatetime()
        start = start.replace(tzinfo=UTC_TZ) if start.tzinfo is None else start.astimezone(UTC_TZ)
        if start + length <= pub:
            return float(close), start + length
    return None


def entry_overshoot_atr(price: float, entry_limit: float, direction: str, atr_daily: float) -> float:
    """How far price is beyond the entry limit, in ATR (> 0 means too late)."""
    beyond = price - entry_limit if direction == "hausse" else entry_limit - price
    return round(beyond / atr_daily, 4)


def fetch_market_snapshot(
    symbol: str, atr_window: int = 14, published_at: datetime | None = None
) -> dict[str, Any]:
    """Fetch fresh intraday quote, daily ATR(14), and 1-10 historical volatility score."""
    now_utc = datetime.now(UTC_TZ)
    market_open, market_reason = is_market_open(symbol, now_utc)
    ticker = yf.Ticker(symbol)

    # 1. Fresh quote (1m fallback 5m)
    quote_df = None
    interval_used = ""
    for period, interval in (("5d", "1m"), ("5d", "5m")):
        df = ticker.history(period=period, interval=interval, auto_adjust=False)
        if df is not None and not df.empty and "Close" in df.columns:
            df = df.dropna(subset=["Close"])
            if not df.empty:
                quote_df = df
                interval_used = interval
                break

    if quote_df is None or quote_df.empty:
        raise ValueError(f"Aucun cours récent disponible pour {symbol}")

    last_idx = quote_df.index[-1]
    price = float(quote_df["Close"].iloc[-1])
    if getattr(last_idx, "tzinfo", None) is None:
        quote_dt_utc = last_idx.to_pydatetime().replace(tzinfo=UTC_TZ)
    else:
        quote_dt_utc = last_idx.to_pydatetime().astimezone(UTC_TZ)
    quote_dt_paris = quote_dt_utc.astimezone(PARIS_TZ)
    quote_age_minutes = round((now_utc - quote_dt_utc).total_seconds() / 60.0, 2)

    before = price_before_announcement(quote_df, interval_used, published_at) if published_at else None

    currency: str | None = None
    try:
        info = ticker.info
        if isinstance(info, dict):
            currency = info.get("currency")
    except Exception:
        currency = None

    # 2. Daily history for ATR(14) and volatility percentile score (1-10)
    daily_df = ticker.history(period="1y", interval="1d", auto_adjust=False)
    if daily_df is None or daily_df.empty:
        raise ValueError(f"Historique journalier introuvable pour {symbol}")

    daily_df = daily_df.dropna(subset=["High", "Low", "Close"]).copy()
    if len(daily_df) < atr_window + 5:
        raise ValueError(f"Historique insuffisant ({len(daily_df)} jours) pour calculer l'ATR de {symbol}")

    # Exclude the current incomplete daily bar if the market is open
    last_bar_date = daily_df.index[-1].date()
    exchange_tz = PARIS_TZ if symbol == "TTE.PA" else (NY_TZ if symbol in ("NVDA", "GC=F") else UTC_TZ)
    if market_open and last_bar_date == now_utc.astimezone(exchange_tz).date() and len(daily_df) > atr_window + 5:
        daily_df = daily_df.iloc[:-1]

    atr_series = AverageTrueRange(
        high=daily_df["High"],
        low=daily_df["Low"],
        close=daily_df["Close"],
        window=atr_window,
    ).average_true_range()
    daily_df["atr"] = atr_series
    daily_df["atr_pct"] = (daily_df["atr"] / daily_df["Close"]) * 100.0
    valid_vol = daily_df["atr_pct"].dropna()

    if valid_vol.empty:
        raise ValueError(f"Impossible de calculer l'ATR journalier pour {symbol}")

    atr_daily = float(daily_df["atr"].dropna().iloc[-1])
    atr_pct = float(valid_vol.iloc[-1])

    # Percentile rank over available historical daily ATR% (up to 1 year)
    rank_count = int((valid_vol <= atr_pct).sum())
    percentile = (rank_count / len(valid_vol)) * 100.0
    volatility_score = max(1, min(10, int(percentile // 10) + 1 if percentile < 100.0 else 10))

    max_age = get_max_quote_age_minutes(symbol)
    is_fresh = quote_age_minutes <= max_age

    return {
        "symbol": symbol,
        "now_utc": now_utc,
        "price": round(price, 6),
        "currency": currency,
        "price_before": round(before[0], 6) if before else None,
        "price_before_time": before[1] if before else None,
        "quote_after_announcement": published_at is not None and quote_dt_utc >= published_at,
        "interval_used": interval_used,
        "quote_time_utc": quote_dt_utc.isoformat(),
        "quote_time_paris": quote_dt_paris.strftime("%Y-%m-%d %H:%M %Z"),
        "quote_age_minutes": quote_age_minutes,
        "max_age_minutes": max_age,
        "is_fresh": is_fresh,
        "market_open": market_open,
        "market_reason": market_reason,
        "atr_daily": round(atr_daily, 6),
        "atr_pct": round(atr_pct, 4),
        "volatility_score": volatility_score,
        "volatility_percentile": round(percentile, 1),
    }


def compute_trade_levels(
    price: float,
    atr_daily: float,
    direction: str,
    horizon_jours: int,
    signal_time_utc: datetime,
    price_before: float,
) -> dict[str, Any]:
    """Entry limit: 0.25 ATR from the price just BEFORE the announcement.

    Stop (0.75 ATR opposite) and target (1.5 ATR) start from the price at signal time.
    """
    if direction == "hausse":
        entry_limit = price_before + 0.25 * atr_daily
        stop_loss = price - 0.75 * atr_daily
        take_profit = price + 1.50 * atr_daily
    elif direction == "baisse":
        entry_limit = price_before - 0.25 * atr_daily
        stop_loss = price + 0.75 * atr_daily
        take_profit = price - 1.50 * atr_daily
    else:
        raise ValueError(f"Direction invalide pour le calcul des prix : {direction!r}")

    expires_utc = signal_time_utc.astimezone(UTC_TZ) + timedelta(days=int(horizon_jours))
    expires_paris = expires_utc.astimezone(PARIS_TZ)

    return {
        "entry_limit": round(entry_limit, 4),
        "stop_loss": round(stop_loss, 4),
        "take_profit": round(take_profit, 4),
        "expires_at_utc": expires_utc.replace(microsecond=0).isoformat(),
        "expires_at_paris": expires_paris.strftime("%Y-%m-%d %H:%M %Z"),
    }
