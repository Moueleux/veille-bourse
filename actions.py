"""Vérifie qu'un symbole choisi par les IA est une vraie grande ou moyenne action américaine ou française, assez échangée.

Le cours lui-même (fraîcheur, marché ouvert) est contrôlé à chaque signal par market_math.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import yfinance as yf

CACHE = Path(__file__).resolve().parent / "data" / "actions.json"
CACHE_SECONDS = 7 * 86400
FIXED = {"BTC-USD": "Bitcoin", "ETH-USD": "Ether", "GC=F": "Or"}
SYMBOL = re.compile(r"^(?:[A-Z]{1,5}(?:-[A-Z])?|[A-Z0-9]{1,6}\.PA)$")
US_EXCHANGES = {"NMS", "NGM", "NCM", "NYQ", "ASE"}
# Usual mid-cap floors, and a median daily traded amount that makes the quote meaningful.
FLOORS = {"US": (2e9, 10e6), "FR": (1e9, 2e6)}
_GENERIC = set("inc corp corporation company companies co plc sa se nv n v s a ltd limited group groupe holding holdings the "
               "and of new class common stock incorporated international technologies societe".split())


class Refused(Exception):
    """The symbol is not acceptable; the reason is recorded with the analysis."""


def normalize(symbol: str) -> str:
    """BRK.B -> BRK-B ; accepted fixed assets and AUCUN are returned unchanged."""
    s = str(symbol).strip().upper().lstrip("$")
    s = re.sub(r"^([A-Z]{1,5})\.([AB])$", r"\1-\2", s)
    if s in FIXED or s == "AUCUN" or SYMBOL.match(s):
        return s
    raise ValueError(f"symbole invalide : {s[:20]!r}")


def _words(name: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", str(name).lower().replace("&", " ")) if w not in _GENERIC and len(w) > 1}


def same_company(official: list[str], claimed: list[str]) -> bool:
    known = set().union(*(_words(n) for n in official if n))
    return any(_words(n) & known for n in claimed if n)


def _fetch(symbol: str) -> dict[str, Any]:
    ticker = yf.Ticker(symbol)
    info = ticker.info or {}
    if not info.get("quoteType"):
        return {}
    days = ticker.history(period="2mo", interval="1d", auto_adjust=False).dropna(subset=["Close", "Volume"]).tail(21)
    return {
        **{k: info.get(k) for k in ("quoteType", "exchange", "country", "longName", "shortName", "marketCap")},
        "traded": float((days["Close"] * days["Volume"]).median()) if len(days) >= 10 else 0.0,
    }


def lookup(symbol: str) -> dict[str, Any]:
    try:
        cache = json.loads(CACHE.read_text())
    except (OSError, ValueError):
        cache = {}
    known = cache.get(symbol)
    if known and time.time() - known["at"] < CACHE_SECONDS:
        return known
    data = _fetch(symbol)
    if data:
        cache[symbol] = data = {**data, "at": time.time()}
        CACHE.parent.mkdir(exist_ok=True)
        CACHE.write_text(json.dumps(cache))
    return data


def verify(symbol: str, claimed_names: list[str]) -> tuple[str | None, str]:
    """Return (official name, "") when accepted, otherwise (None, reason)."""
    if symbol in FIXED:
        return FIXED[symbol], ""
    data = lookup(symbol)
    if not data:
        return None, f"symbole {symbol} introuvable"
    name = data.get("longName") or data.get("shortName") or symbol
    if data.get("quoteType") != "EQUITY":
        return None, f"{symbol} n'est pas une action"
    if symbol.endswith(".PA"):
        market = "FR" if data.get("exchange") == "PAR" else None
    else:
        market = "US" if data.get("exchange") in US_EXCHANGES and data.get("country") == "United States" else None
    if market is None:
        return None, f"{symbol} n'est pas une action américaine ou française"
    if not same_company([data.get("longName"), data.get("shortName")], claimed_names):
        return None, f"{symbol} correspond à une autre société ({name})"
    cap, traded = FLOORS[market]
    if (data.get("marketCap") or 0) < cap:
        return None, f"{name} est trop petite"
    if (data.get("traded") or 0) < traded:
        return None, f"{name} n'est pas assez échangée"
    short = re.sub(r"(?i)[\s,]+(?:incorporated|inc|corporation|corp|company|co|plc|s\.?a|s\.?e|n\.?v|ltd|société anonyme)\.?$", "", name).strip()
    return short or name, ""
