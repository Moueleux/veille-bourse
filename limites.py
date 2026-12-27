"""Garde-fous communs : verrou anti-doublon, pauses demandées par les sources, plafonds quotidiens des IA."""
from __future__ import annotations

import fcntl
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests

DATA_DIR = Path(__file__).resolve().parent / "data"
STATE_PATH = DATA_DIR / "limites.json"

# Free-tier maximums. Groq: read from this account's own response headers (updated at each call).
# Gemini 3.5 Flash-Lite: 500/day reported for free projects; Google shows the exact figure only in AI Studio.
# Mistral: its free mode excludes the API (HTTP 402) as of December 2026; prudent cap if access opens.
DAILY_CAPS = {"gemini": 480, "groq": 100, "mistral": 200}
# Minimum spacing: Gemini 10-15 calls/min; Groq 8,000 tokens/min, about 1,500 per analysis.
MIN_SPACING_SECONDS = {"gemini": 4.0, "groq": 12.0, "mistral": 1.5}
DEFAULT_PAUSE_SECONDS = 900


_guard = threading.RLock()


class LimitReached(RuntimeError):
    pass


def take_lock(name: str, wait_seconds: float = 0) -> Any | None:
    """Exclusive lock, released automatically by macOS when the process ends (even on a crash)."""
    DATA_DIR.mkdir(exist_ok=True)
    handle = open(DATA_DIR / f"{name}.lock", "w")
    deadline = time.monotonic() + wait_seconds
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except BlockingIOError:
            if time.monotonic() >= deadline:
                handle.close()
                return None
            time.sleep(1)


def _load() -> dict[str, Any]:
    try:
        state = json.loads(STATE_PATH.read_text())
    except (OSError, ValueError):
        state = {}
    # Google resets its daily quota at midnight Pacific time; one common day keeps the count simple.
    today = datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d")
    if state.get("day") != today:
        state = {"day": today, "calls": {}, "pauses": state.get("pauses", {}), "caps": state.get("caps", {}), "works": state.get("works", {})}
    return state


def _save(state: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    os.replace(tmp, STATE_PATH)


def _cap(state: dict[str, Any], source: str) -> int | None:
    return state.get("caps", {}).get(source, DAILY_CAPS.get(source))


def set_cap(source: str, value: int) -> None:
    """Record the quota announced by the provider itself."""
    with _guard:
        state = _load()
        if value > 0 and _cap(state, source) != value:
            state.setdefault("caps", {})[source] = value
            _save(state)


def remaining(source: str) -> int:
    state = _load()
    return 0 if why_blocked(source) else max(0, _cap(state, source) - state["calls"].get(source, 0))


def remaining_analyses() -> int:
    """One Gemini sorting call, then at least two of the three AIs for each analysis."""
    second = max(remaining("groq"), remaining("mistral") if works("mistral") else 0)
    return max(0, min(second, remaining("gemini") - 1))


def works(source: str) -> bool:
    """True once the provider has really answered, and it is not paused now."""
    return bool(_load().get("works", {}).get(source)) and not why_blocked(source)


def mark_works(source: str, value: bool) -> None:
    with _guard:
        state = _load()
        if state.setdefault("works", {}).get(source) != value:
            state["works"][source] = value
            _save(state)


def why_blocked(source: str) -> str | None:
    state = _load()
    left = state["pauses"].get(source, 0) - time.time()
    if left > 0:
        return f"{source} en pause encore {int(left // 60) + 1} min (limite atteinte)"
    cap = _cap(state, source)
    if cap is not None and state["calls"].get(source, 0) >= cap:
        return f"{source} : plafond de {cap} appels par jour atteint"
    return None


def use(source: str) -> None:
    """Count one call, or refuse it if the source is paused or capped."""
    reason = why_blocked(source)
    if reason:
        raise LimitReached(reason)
    if source in DAILY_CAPS:
        with _guard:
            state = _load()
            last = state.get("last_call", {}).get(source, 0)
            wait = min(MIN_SPACING_SECONDS[source], last + MIN_SPACING_SECONDS[source] - time.time())
            if wait > 0:
                time.sleep(wait)
            state["calls"][source] = state["calls"].get(source, 0) + 1
            state.setdefault("last_call", {})[source] = time.time()
            _save(state)


def pause(source: str, seconds: float = DEFAULT_PAUSE_SECONDS) -> None:
    with _guard:
        state = _load()
        state["pauses"][source] = time.time() + max(60, seconds)
        _save(state)


def pause_if_rate_limited(source: str, exc: Exception) -> None:
    code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if code != 429:
        return
    # A per-minute limit clears quickly; a daily one does not.
    daily = "perday" in str(exc).lower().replace(" ", "").replace("_", "")
    pause(source, 3600 if daily else 120)


def http_get(source: str, url: str, **kwargs: Any) -> requests.Response:
    """GET that honours 429/503 and Retry-After across runs."""
    use(source)
    resp = requests.get(url, **kwargs)
    if resp.status_code in (429, 503):
        retry = resp.headers.get("Retry-After", "")
        pause(source, float(retry) if retry.isdigit() else DEFAULT_PAUSE_SECONDS)
    return resp
