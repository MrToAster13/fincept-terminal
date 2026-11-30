"""SQLite persistence for X.com sentiment posts, runs, stances, and spot checks."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from fincept_custom.storage import iso, utc_now


SCHEMA = """
CREATE TABLE IF NOT EXISTS x_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL,
    source TEXT NOT NULL,
    at TEXT NOT NULL,
    outcome TEXT NOT NULL,
    post_count INTEGER NOT NULL DEFAULT 0,
    kept_count INTEGER NOT NULL DEFAULT 0,
    excluded_count INTEGER NOT NULL DEFAULT 0,
    detail TEXT
);

CREATE TABLE IF NOT EXISTS x_posts (
    post_id TEXT PRIMARY KEY,
    key TEXT NOT NULL,
    source TEXT NOT NULL,
    author TEXT NOT NULL,
    created_at TEXT NOT NULL,
    seen_at TEXT NOT NULL,
    text TEXT NOT NULL,
    url TEXT NOT NULL,
    assets_json TEXT NOT NULL,
    stance_json TEXT,
    classified INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS x_signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset TEXT NOT NULL,
    horizon TEXT NOT NULL,
    as_of TEXT NOT NULL,
    value REAL,
    bull_share REAL,
    confidence REAL,
    classified_count INTEGER NOT NULL DEFAULT 0,
    mention_count INTEGER NOT NULL DEFAULT 0,
    mention_rate REAL,
    mention_zscore REAL,
    crowding_flag INTEGER NOT NULL DEFAULT 0,
    abstain_reason TEXT,
    venue_proxy INTEGER NOT NULL DEFAULT 0,
    extras_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS x_spot_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset TEXT NOT NULL,
    week TEXT NOT NULL,
    post_id TEXT NOT NULL,
    flag_reason TEXT NOT NULL,
    marked_wrong INTEGER,
    checked_at TEXT,
    UNIQUE(asset, week, post_id)
);

CREATE INDEX IF NOT EXISTS idx_x_runs_key_at ON x_runs(key, at);
CREATE INDEX IF NOT EXISTS idx_x_posts_created ON x_posts(created_at);
CREATE INDEX IF NOT EXISTS idx_x_signals_asset_horizon ON x_signals(asset, horizon, as_of);
"""


def ensure_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def record_run(
    conn: sqlite3.Connection,
    *,
    key: str,
    source: str,
    outcome: str,
    post_count: int = 0,
    kept_count: int = 0,
    excluded_count: int = 0,
    detail: str | None = None,
    at: datetime | None = None,
) -> int:
    ensure_tables(conn)
    cur = conn.execute(
        """
        INSERT INTO x_runs (key, source, at, outcome, post_count, kept_count, excluded_count, detail)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (key, source, iso(at or utc_now()), outcome, post_count, kept_count, excluded_count, detail),
    )
    conn.commit()
    return int(cur.lastrowid)


def upsert_post(
    conn: sqlite3.Connection,
    *,
    post_id: str,
    key: str,
    source: str,
    author: str,
    created_at: str,
    text: str,
    url: str,
    assets: list[str],
    seen_at: datetime | None = None,
) -> bool:
    """Insert a post if unseen; returns True if newly inserted."""
    ensure_tables(conn)
    existing = conn.execute("SELECT assets_json FROM x_posts WHERE post_id = ?", (post_id,)).fetchone()
    if existing:
        merged = sorted(set(json.loads(existing["assets_json"])) | set(assets))
        conn.execute(
            "UPDATE x_posts SET assets_json = ? WHERE post_id = ?",
            (json.dumps(merged), post_id),
        )
        conn.commit()
        return False
    conn.execute(
        """
        INSERT INTO x_posts (post_id, key, source, author, created_at, seen_at, text, url, assets_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            post_id,
            key,
            source,
            author,
            created_at,
            iso(seen_at or utc_now()),
            text,
            url,
            json.dumps(sorted(set(assets))),
        ),
    )
    conn.commit()
    return True


def mark_classified(
    conn: sqlite3.Connection,
    post_id: str,
    stances: dict[str, str] | None,
) -> None:
    ensure_tables(conn)
    conn.execute(
        "UPDATE x_posts SET stance_json = ?, classified = 1 WHERE post_id = ?",
        (json.dumps(stances) if stances else None, post_id),
    )
    conn.commit()


def pending_posts(conn: sqlite3.Connection, *, now: datetime, max_age: timedelta) -> list[sqlite3.Row]:
    ensure_tables(conn)
    cutoff = iso(now - max_age)
    return list(
        conn.execute(
            """
            SELECT * FROM x_posts
            WHERE classified = 0 AND seen_at >= ?
            ORDER BY created_at DESC
            """,
            (cutoff,),
        ).fetchall()
    )


def latest_run(conn: sqlite3.Connection, key: str) -> sqlite3.Row | None:
    ensure_tables(conn)
    return conn.execute(
        "SELECT * FROM x_runs WHERE key = ? ORDER BY at DESC, id DESC LIMIT 1",
        (key,),
    ).fetchone()


def latest_good_run(conn: sqlite3.Connection, key: str) -> sqlite3.Row | None:
    ensure_tables(conn)
    return conn.execute(
        "SELECT * FROM x_runs WHERE key = ? AND outcome = 'ok' ORDER BY at DESC, id DESC LIMIT 1",
        (key,),
    ).fetchone()


def runs_since(conn: sqlite3.Connection, key: str, since: datetime) -> list[sqlite3.Row]:
    ensure_tables(conn)
    return list(
        conn.execute(
            "SELECT * FROM x_runs WHERE key = ? AND at >= ? ORDER BY at ASC",
            (key, iso(since)),
        ).fetchall()
    )


def posts_in_window(conn: sqlite3.Connection, since: datetime) -> list[sqlite3.Row]:
    ensure_tables(conn)
    return list(
        conn.execute(
            "SELECT * FROM x_posts WHERE created_at >= ? ORDER BY created_at DESC",
            (iso(since),),
        ).fetchall()
    )


def save_signal(conn: sqlite3.Connection, sig: dict[str, Any]) -> None:
    ensure_tables(conn)
    conn.execute(
        """
        INSERT INTO x_signals (
            asset, horizon, as_of, value, bull_share, confidence,
            classified_count, mention_count, mention_rate, mention_zscore,
            crowding_flag, abstain_reason, venue_proxy, extras_json
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            sig["asset"],
            sig["horizon"],
            sig["as_of"],
            sig["value"],
            sig["bull_share"],
            sig["confidence"],
            sig["classified_count"],
            sig["mention_count"],
            sig["mention_rate"],
            sig["mention_zscore"],
            1 if sig["crowding_flag"] else 0,
            sig["abstain_reason"],
            1 if sig["venue_proxy"] else 0,
            json.dumps(sig.get("extras", {})),
        ),
    )
    conn.commit()


def latest_signals(conn: sqlite3.Connection) -> dict[tuple[str, str], dict[str, Any]]:
    ensure_tables(conn)
    rows = conn.execute(
        """
        SELECT s.* FROM x_signals s
        INNER JOIN (
            SELECT asset, horizon, MAX(id) AS max_id
            FROM x_signals
            GROUP BY asset, horizon
        ) latest ON s.id = latest.max_id
        """
    ).fetchall()
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for r in rows:
        out[(r["asset"], r["horizon"])] = {
            "asset": r["asset"],
            "horizon": r["horizon"],
            "as_of": r["as_of"],
            "value": r["value"],
            "bull_share": r["bull_share"],
            "confidence": r["confidence"],
            "classified_count": r["classified_count"],
            "mention_count": r["mention_count"],
            "mention_rate": r["mention_rate"],
            "mention_zscore": r["mention_zscore"],
            "crowding_flag": bool(r["crowding_flag"]),
            "abstain_reason": r["abstain_reason"],
            "venue_proxy": bool(r["venue_proxy"]),
            "extras": json.loads(r["extras_json"]),
        }
    return out
