from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "data" / "veille_bourse.db"


def get_connection(db_path: Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS calendar_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL,
            event_uid TEXT NOT NULL,
            country_code TEXT NOT NULL,
            currency TEXT,
            name TEXT NOT NULL,
            importance TEXT NOT NULL,
            event_type TEXT,
            event_time_utc TEXT NOT NULL,
            event_time_paris TEXT NOT NULL,
            actual REAL,
            forecast REAL,
            previous REAL,
            revised_previous REAL,
            actual_raw TEXT,
            forecast_raw TEXT,
            previous_raw TEXT,
            unit TEXT,
            multiplier TEXT,
            source_url TEXT,
            smt_confidence TEXT,
            smt_status TEXT,
            forecast_updated_at TEXT,
            forecast_source2 TEXT,
            forecast_value2 REAL,
            forecast_raw2 TEXT,
            forecast_diff REAL,
            forecast_status TEXT,
            forecast_note TEXT,
            fetched_at_utc TEXT NOT NULL,
            updated_at_utc TEXT NOT NULL,
            UNIQUE(source, event_uid)
        );

        CREATE INDEX IF NOT EXISTS idx_calendar_time_paris
            ON calendar_events(event_time_paris);

        CREATE TABLE IF NOT EXISTS rss_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            institution TEXT NOT NULL,
            feed_name TEXT NOT NULL,
            feed_url TEXT NOT NULL,
            item_uid TEXT NOT NULL,
            title TEXT NOT NULL,
            link TEXT NOT NULL,
            summary TEXT,
            published_at_utc TEXT,
            published_at_paris TEXT,
            fetched_at_utc TEXT NOT NULL,
            UNIQUE(institution, item_uid)
        );

        CREATE INDEX IF NOT EXISTS idx_rss_published_utc
            ON rss_items(published_at_utc);

        CREATE TABLE IF NOT EXISTS market_quotes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            price REAL NOT NULL,
            currency TEXT,
            interval_used TEXT NOT NULL,
            quote_time_utc TEXT NOT NULL,
            quote_time_paris TEXT NOT NULL,
            fetched_at_utc TEXT NOT NULL,
            UNIQUE(symbol, quote_time_utc)
        );

        CREATE INDEX IF NOT EXISTS idx_quotes_symbol_time
            ON market_quotes(symbol, quote_time_utc);

        CREATE TABLE IF NOT EXISTS collection_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at_utc TEXT NOT NULL,
            finished_at_utc TEXT NOT NULL,
            collector TEXT NOT NULL,
            status TEXT NOT NULL,
            fetched_count INTEGER NOT NULL DEFAULT 0,
            inserted_count INTEGER NOT NULL DEFAULT 0,
            updated_count INTEGER NOT NULL DEFAULT 0,
            skipped_count INTEGER NOT NULL DEFAULT 0,
            error_message TEXT
        );

        CREATE TABLE IF NOT EXISTS triage_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at_utc TEXT NOT NULL,
            created_at_paris TEXT NOT NULL,
            run_date_paris TEXT NOT NULL,
            is_test INTEGER NOT NULL DEFAULT 0,
            prompt_version TEXT NOT NULL,
            model_name TEXT NOT NULL,
            candidates_count INTEGER NOT NULL,
            selected_event_ids_json TEXT NOT NULL,
            rationale_json TEXT NOT NULL,
            error_message TEXT
        );

        CREATE TABLE IF NOT EXISTS signals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at_utc TEXT NOT NULL,
            created_at_paris TEXT NOT NULL,
            run_date_paris TEXT NOT NULL,
            is_test INTEGER NOT NULL DEFAULT 0,
            prompt_version TEXT NOT NULL,
            prompt_sha256 TEXT NOT NULL,
            prompt_text TEXT NOT NULL,
            calendar_event_id INTEGER,
            source_kind TEXT NOT NULL DEFAULT 'calendar',
            event_uid TEXT,
            event_name TEXT NOT NULL,
            event_time_paris TEXT,
            published_at_utc TEXT,
            published_at_paris TEXT,
            publication_age_minutes REAL,
            country_code TEXT,
            importance TEXT,
            actual REAL,
            forecast REAL,
            forecast_source2 TEXT,
            forecast_value2 REAL,
            forecast_status TEXT,
            forecast_note TEXT,
            previous REAL,
            surprise_pct REAL,
            gemini_model TEXT,
            gemini_raw TEXT,
            gemini_actif TEXT,
            gemini_direction TEXT,
            gemini_horizon INTEGER,
            gemini_raisons_json TEXT,
            groq_model TEXT,
            groq_raw TEXT,
            groq_actif TEXT,
            groq_direction TEXT,
            groq_horizon INTEGER,
            groq_raisons_json TEXT,
            status TEXT NOT NULL,
            status_reason TEXT NOT NULL,
            symbol TEXT,
            direction TEXT,
            horizon_jours INTEGER,
            price_at_signal REAL,
            currency TEXT,
            quote_time_utc TEXT,
            quote_time_paris TEXT,
            quote_age_minutes REAL,
            market_open INTEGER,
            atr_daily REAL,
            atr_pct REAL,
            entry_limit REAL,
            stop_loss REAL,
            take_profit REAL,
            volatility_score INTEGER,
            volatility_percentile REAL,
            expires_at_utc TEXT,
            expires_at_paris TEXT,
            outcome_status TEXT NOT NULL DEFAULT 'pending'
        );

        CREATE TABLE IF NOT EXISTS news_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            item_uid TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            url TEXT NOT NULL,
            domain TEXT NOT NULL,
            official INTEGER NOT NULL,
            theme TEXT NOT NULL,
            summary TEXT,
            published_at_utc TEXT NOT NULL,
            first_seen_utc TEXT NOT NULL,
            duplicate_of INTEGER,
            n_sources INTEGER NOT NULL
        );

        -- Forecasts as they stood BEFORE each release (one line per distinct value).
        CREATE TABLE IF NOT EXISTS forecast_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_uid TEXT NOT NULL,
            event_time_utc TEXT NOT NULL,
            first_seen_utc TEXT NOT NULL,
            last_seen_utc TEXT NOT NULL,
            forecast REAL,
            forecast_raw TEXT,
            forecast_updated_at TEXT,
            forecast_source2 TEXT,
            forecast_value2 REAL,
            forecast_raw2 TEXT,
            forecast_diff REAL,
            forecast_status TEXT,
            forecast_note TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_snapshots_uid
            ON forecast_snapshots(event_uid);

        -- When each source first gave the actual figure.
        CREATE TABLE IF NOT EXISTS actual_observations (
            event_uid TEXT NOT NULL,
            source TEXT NOT NULL,
            event_time_utc TEXT NOT NULL,
            last_absent_utc TEXT,
            first_seen_utc TEXT,
            delay_minutes REAL,
            actual REAL,
            PRIMARY KEY (event_uid, source)
        );

        CREATE INDEX IF NOT EXISTS idx_signals_date_test
            ON signals(run_date_paris, is_test);
        """
    )
    conn.commit()
    _migrate_columns(conn)


def _migrate_columns(conn: sqlite3.Connection) -> None:
    """Safely add newly introduced columns on existing SQLite databases."""
    migrations = {
        "calendar_events": [
            ("event_type", "TEXT"),
            ("actual_raw", "TEXT"),
            ("forecast_raw", "TEXT"),
            ("previous_raw", "TEXT"),
            ("smt_confidence", "TEXT"),
            ("smt_status", "TEXT"),
            ("forecast_updated_at", "TEXT"),
            ("forecast_source2", "TEXT"),
            ("forecast_value2", "REAL"),
            ("forecast_raw2", "TEXT"),
            ("forecast_diff", "REAL"),
            ("forecast_status", "TEXT"),
            ("forecast_note", "TEXT"),
            ("forecast_recorded_at_utc", "TEXT"),
            ("actual_source", "TEXT"),
            ("actual_first_seen_utc", "TEXT"),
            ("actual_delay_minutes", "REAL"),
        ],
        "triage_runs": [
            ("unselected_uids_json", "TEXT"),
        ],
        "signals": [
            ("source_kind", "TEXT NOT NULL DEFAULT 'calendar'"),
            ("published_at_utc", "TEXT"),
            ("published_at_paris", "TEXT"),
            ("publication_age_minutes", "REAL"),
            ("forecast_source2", "TEXT"),
            ("forecast_value2", "REAL"),
            ("forecast_status", "TEXT"),
            ("forecast_note", "TEXT"),
            ("forecast_recorded_at_utc", "TEXT"),
            ("actual_source", "TEXT"),
            ("actual_delay_minutes", "REAL"),
            ("price_before", "REAL"),
            ("price_before_time_utc", "TEXT"),
            ("price_before_time_paris", "TEXT"),
            ("entry_overshoot_atr", "REAL"),
            ("campagne", "TEXT NOT NULL DEFAULT 'standard'"),
        ],
    }
    for table, cols in migrations.items():
        existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for col_name, col_type in cols:
            if col_name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_type}")
    conn.commit()


_CALENDAR_COLS = (
    "country_code", "currency", "name", "importance", "event_type", "event_time_utc", "event_time_paris",
    "actual", "forecast", "previous", "revised_previous", "actual_raw", "forecast_raw", "previous_raw",
    "unit", "multiplier", "source_url", "smt_confidence", "smt_status", "forecast_updated_at",
    "forecast_source2", "forecast_value2", "forecast_raw2", "forecast_diff", "forecast_status", "forecast_note",
    "forecast_recorded_at_utc", "actual_source", "actual_first_seen_utc", "actual_delay_minutes",
)


def upsert_calendar_events(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> tuple[int, int, int]:
    """Insert or update calendar events by (source, event_uid).

    Returns (inserted, updated, unchanged).
    """
    inserted = updated = unchanged = 0
    for row in rows:
        key = (row["source"], row["event_uid"])
        values = tuple(row.get(c) for c in _CALENDAR_COLS)
        existing = conn.execute(
            f"SELECT {', '.join(_CALENDAR_COLS)} FROM calendar_events WHERE source = ? AND event_uid = ?", key
        ).fetchone()
        if existing is None:
            cols = ("source", "event_uid", *_CALENDAR_COLS, "fetched_at_utc", "updated_at_utc")
            conn.execute(
                f"INSERT INTO calendar_events ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                (*key, *values, row["fetched_at_utc"], row["fetched_at_utc"]),
            )
            inserted += 1
        elif tuple(existing) != values:
            conn.execute(
                f"UPDATE calendar_events SET {', '.join(f'{c} = ?' for c in _CALENDAR_COLS)}, updated_at_utc = ? "
                "WHERE source = ? AND event_uid = ?",
                (*values, row["fetched_at_utc"], *key),
            )
            updated += 1
        else:
            unchanged += 1
    conn.commit()
    return inserted, updated, unchanged


def insert_rss_items(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> tuple[int, int]:
    """Insert RSS items without duplicates by (institution, item_uid)."""
    inserted = 0
    skipped = 0

    for row in rows:
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO rss_items (
                institution, feed_name, feed_url, item_uid,
                title, link, summary,
                published_at_utc, published_at_paris, fetched_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["institution"],
                row["feed_name"],
                row["feed_url"],
                row["item_uid"],
                row["title"],
                row["link"],
                row["summary"],
                row["published_at_utc"],
                row["published_at_paris"],
                row["fetched_at_utc"],
            ),
        )
        if cursor.rowcount == 1:
            inserted += 1
        else:
            skipped += 1

    conn.commit()
    return inserted, skipped


def insert_market_quotes(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> tuple[int, int]:
    """Insert market quotes without duplicates by (symbol, quote_time_utc)."""
    inserted = 0
    skipped = 0

    for row in rows:
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO market_quotes (
                symbol, price, currency, interval_used,
                quote_time_utc, quote_time_paris, fetched_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["symbol"],
                row["price"],
                row["currency"],
                row["interval_used"],
                row["quote_time_utc"],
                row["quote_time_paris"],
                row["fetched_at_utc"],
            ),
        )
        if cursor.rowcount == 1:
            inserted += 1
        else:
            skipped += 1

    conn.commit()
    return inserted, skipped


def log_collection_run(
    conn: sqlite3.Connection,
    started_at_utc: str,
    finished_at_utc: str,
    collector: str,
    status: str,
    fetched_count: int = 0,
    inserted_count: int = 0,
    updated_count: int = 0,
    skipped_count: int = 0,
    error_message: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO collection_runs (
            started_at_utc, finished_at_utc, collector, status,
            fetched_count, inserted_count, updated_count, skipped_count, error_message
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            started_at_utc,
            finished_at_utc,
            collector,
            status,
            fetched_count,
            inserted_count,
            updated_count,
            skipped_count,
            error_message,
        ),
    )
    conn.commit()


def get_analyzed_event_uids(conn: sqlite3.Connection, is_test: bool = False) -> set[str]:
    rows = conn.execute(
        "SELECT DISTINCT event_uid FROM signals WHERE is_test = ? AND event_uid IS NOT NULL",
        (1 if is_test else 0,),
    ).fetchall()
    return {str(r[0]) for r in rows}


def get_recent_analyzed_names(conn: sqlite3.Connection, now_utc_iso: str) -> list[str]:
    rows = conn.execute(
        "SELECT DISTINCT event_name FROM signals WHERE is_test = 0 AND created_at_utc >= datetime(?, '-1 day') "
        "ORDER BY id DESC LIMIT 40", (now_utc_iso,),
    ).fetchall()
    return [str(r[0]) for r in rows]


def get_unselected_event_uids(conn: sqlite3.Connection) -> set[str]:
    """Announcements Gemini already set aside: never submit them again two minutes later."""
    rows = conn.execute(
        "SELECT unselected_uids_json FROM triage_runs WHERE is_test = 0 AND unselected_uids_json IS NOT NULL "
        "ORDER BY id DESC LIMIT 100"
    ).fetchall()
    return {uid for r in rows for uid in json.loads(r[0])}


def get_signal_stats_by_forecast_status(
    conn: sqlite3.Connection, is_test: bool = False, campagne: str = "standard"
) -> list[dict[str, Any]]:
    """Return separate performance/count statistics for confirmée, non confirmée, sans_chiffre."""
    rows = conn.execute(
        """
        SELECT
            COALESCE(forecast_status, 'inconnu') AS forecast_status,
            COUNT(*) AS total_analyses,
            SUM(CASE WHEN status = 'signal' THEN 1 ELSE 0 END) AS signals_emitted,
            SUM(CASE WHEN status = 'aucun signal' THEN 1 ELSE 0 END) AS no_signals,
            SUM(CASE WHEN status = 'signal' AND outcome_status = 'pending' THEN 1 ELSE 0 END) AS pending_outcomes
        FROM signals
        WHERE is_test = ? AND campagne = ?
        GROUP BY COALESCE(forecast_status, 'inconnu')
        ORDER BY forecast_status ASC
        """,
        (1 if is_test else 0, campagne),
    ).fetchall()
    return [dict(r) for r in rows]


def get_too_late_stats(
    conn: sqlite3.Connection, is_test: bool = False, campagne: str = "standard"
) -> list[dict[str, Any]]:
    """'trop tard' cases, kept apart from signals and from 'aucun signal'."""
    rows = conn.execute(
        """
        SELECT COALESCE(forecast_status, 'inconnu') AS forecast_status,
               COUNT(*) AS cases,
               AVG(publication_age_minutes) AS avg_age_minutes,
               AVG(entry_overshoot_atr) AS avg_overshoot_atr
        FROM signals
        WHERE is_test = ? AND campagne = ? AND status = 'trop tard'
        GROUP BY COALESCE(forecast_status, 'inconnu')
        ORDER BY forecast_status
        """,
        (1 if is_test else 0, campagne),
    ).fetchall()
    return [dict(r) for r in rows]


def insert_triage_run(conn: sqlite3.Connection, row: dict[str, Any]) -> int:
    cursor = conn.execute(
        """
        INSERT INTO triage_runs (
            created_at_utc, created_at_paris, run_date_paris, is_test,
            prompt_version, model_name, candidates_count,
            selected_event_ids_json, rationale_json, error_message, unselected_uids_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            row["created_at_utc"],
            row["created_at_paris"],
            row["run_date_paris"],
            1 if row.get("is_test") else 0,
            row["prompt_version"],
            row["model_name"],
            row["candidates_count"],
            row["selected_event_ids_json"],
            row["rationale_json"],
            row.get("error_message"),
            row.get("unselected_uids_json"),
        ),
    )
    conn.commit()
    return int(cursor.lastrowid)


def insert_signal(conn: sqlite3.Connection, row: dict[str, Any]) -> int:
    cursor = conn.execute(
        """
        INSERT INTO signals (
            created_at_utc, created_at_paris, run_date_paris, is_test,
            prompt_version, prompt_sha256, prompt_text,
            calendar_event_id, source_kind, event_uid, event_name, event_time_paris,
            published_at_utc, published_at_paris, publication_age_minutes,
            country_code, importance, actual, forecast,
            forecast_source2, forecast_value2, forecast_status, forecast_note,
            previous, surprise_pct,
            gemini_model, gemini_raw, gemini_actif, gemini_direction, gemini_horizon, gemini_raisons_json,
            groq_model, groq_raw, groq_actif, groq_direction, groq_horizon, groq_raisons_json,
            status, status_reason,
            symbol, direction, horizon_jours,
            price_at_signal, currency, quote_time_utc, quote_time_paris, quote_age_minutes, market_open,
            atr_daily, atr_pct, entry_limit, stop_loss, take_profit,
            volatility_score, volatility_percentile,
            expires_at_utc, expires_at_paris,
            forecast_recorded_at_utc, actual_source, actual_delay_minutes,
            price_before, price_before_time_utc, price_before_time_paris, entry_overshoot_atr,
            campagne, outcome_status
        ) VALUES (
            ?, ?, ?, ?,
            ?, ?, ?,
            ?, ?, ?, ?, ?,
            ?, ?, ?,
            ?, ?, ?, ?,
            ?, ?, ?, ?,
            ?, ?,
            ?, ?, ?, ?, ?, ?,
            ?, ?, ?, ?, ?, ?,
            ?, ?,
            ?, ?, ?,
            ?, ?, ?, ?, ?, ?,
            ?, ?, ?, ?, ?,
            ?, ?,
            ?, ?,
            ?, ?, ?,
            ?, ?, ?, ?,
            ?, 'pending'
        )
        """,
        (
            row["created_at_utc"],
            row["created_at_paris"],
            row["run_date_paris"],
            1 if row.get("is_test") else 0,
            row["prompt_version"],
            row["prompt_sha256"],
            row["prompt_text"],
            row.get("calendar_event_id"),
            row.get("source_kind", "calendar"),
            row.get("event_uid"),
            row["event_name"],
            row.get("event_time_paris"),
            row.get("published_at_utc"),
            row.get("published_at_paris"),
            row.get("publication_age_minutes"),
            row.get("country_code"),
            row.get("importance"),
            row.get("actual"),
            row.get("forecast"),
            row.get("forecast_source2"),
            row.get("forecast_value2"),
            row.get("forecast_status"),
            row.get("forecast_note"),
            row.get("previous"),
            row.get("surprise_pct"),
            row.get("gemini_model"),
            row.get("gemini_raw"),
            row.get("gemini_actif"),
            row.get("gemini_direction"),
            row.get("gemini_horizon"),
            row.get("gemini_raisons_json"),
            row.get("groq_model"),
            row.get("groq_raw"),
            row.get("groq_actif"),
            row.get("groq_direction"),
            row.get("groq_horizon"),
            row.get("groq_raisons_json"),
            row["status"],
            row["status_reason"],
            row.get("symbol"),
            row.get("direction"),
            row.get("horizon_jours"),
            row.get("price_at_signal"),
            row.get("currency"),
            row.get("quote_time_utc"),
            row.get("quote_time_paris"),
            row.get("quote_age_minutes"),
            None if row.get("market_open") is None else (1 if row["market_open"] else 0),
            row.get("atr_daily"),
            row.get("atr_pct"),
            row.get("entry_limit"),
            row.get("stop_loss"),
            row.get("take_profit"),
            row.get("volatility_score"),
            row.get("volatility_percentile"),
            row.get("expires_at_utc"),
            row.get("expires_at_paris"),
            row.get("forecast_recorded_at_utc"),
            row.get("actual_source"),
            row.get("actual_delay_minutes"),
            row.get("price_before"),
            row.get("price_before_time_utc"),
            row.get("price_before_time_paris"),
            row.get("entry_overshoot_atr"),
            row.get("campagne", "standard"),
        ),
    )
    conn.commit()
    return int(cursor.lastrowid)
