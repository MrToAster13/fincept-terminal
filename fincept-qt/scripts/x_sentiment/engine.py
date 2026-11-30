"""X.com sentiment ingestion, stance labeling, deterministic scoring, and spot checks.

Implements the diet-bloomberg-terminal Agent 1 contract inside Fincept's
embedded Python layer:
- Account timelines via vendored `x_reader` (fxtwitter, no X account needed)
- Configurable search source (explicit abstain/error when unconfigured; never silent)
- LLM stance labeling (`bull`, `bear`, `neutral`) with schema validation & spend caps
- Deterministic 4h and 1d scoring:
  * classified_count, bull_share = bull / (bull + bear), value = 2 * bull_share - 1
  * confidence = min(1, classified_count / 30) at 4h, / 180 at 1d
  * mention_count, mention_rate, mention_zscore, crowding_flag
  * segment_scores (multi-asset posts), exclude_reject_share, link_only_share
- Ordered abstain reasons: NOT_BUILT, PARSE_FAIL, VENUE_DOWN, STALE, LLM_CAP, NOT_ENOUGH_POSTS
- Weekly spot-check flagging (>15% exclude_reject_share over 7d or manual) & marking
"""

from __future__ import annotations

import json
import math
import os
import random
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from fincept_custom.llm import (
    BudgetCaps,
    CapHit,
    LLMClient,
    LLMError,
    check_budget,
    extract_json_object,
    record_usage,
)
from fincept_custom.storage import iso, parse_iso, save_fixture, utc_now
from x_sentiment import store as xstore
from x_sentiment import x_reader
from x_sentiment.asset_tags import AssetTags, load_asset_tags, tag_post

LLM_JOB = "x_sentiment"
HORIZONS: tuple[str, ...] = ("4h", "1d")
WINDOWS: dict[str, timedelta] = {"4h": timedelta(hours=4), "1d": timedelta(hours=24)}
CONF_DIVISOR: dict[str, int] = {"4h": 30, "1d": 180}
MIN_CLASSIFIED = 5
MIN_CLASSIFIED_TIMELINE = 1
MAX_PENDING_AGE = timedelta(days=7)
TIMELINE_LOOKBACK = timedelta(days=7)
STALE_AFTER = timedelta(minutes=45)
EXCLUDE_FLAG_THRESHOLD = 0.15
STANCES = frozenset({"bull", "bear", "neutral"})

VENUE_OUTCOMES = frozenset({
    "logged_out",
    "banned",
    "blocked",
    "rate_limited",
    "http_error",
    "no_response",
    "not_json",
    "search_unconfigured",
})

_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)

DEFAULT_TIMELINE_ACCOUNTS: tuple[str, ...] = (
    "unusual_whales",
    "KobeissiLetter",
    "WatcherGuru",
    "DeItaone",
    "FirstSquawk",
    "zerohedge",
    "Cointelegraph",
    "jvisserlabs",
)

STANCE_SYSTEM = (
    "You label financial posts from X.com with stance per named asset. "
    "For each post_id, assign 'bull', 'bear', or 'neutral' for each asset listed in its assets array. "
    "Do not invent assets or numbers. Return ONLY a JSON object mapping post_id to {asset: stance}."
)


@dataclass(frozen=True)
class IngestResult:
    key: str
    source: str
    outcome: str
    post_count: int
    kept_count: int
    excluded_count: int
    detail: str | None = None


def iso_week(dt: datetime) -> str:
    y, w, _ = dt.isocalendar()
    return f"{y}-W{w:02d}"


def _is_link_only(text: str) -> bool:
    stripped = _URL_RE.sub("", text).strip()
    return len(stripped) == 0


def _retrying_fetch(url: str) -> tuple[int, bytes]:
    """Retry transient fxtwitter 404/5xx responses up to 3 times."""
    last: tuple[int, bytes] = (0, b"")
    for _ in range(3):
        status, body = x_reader.http_fetch(url)
        last = (status, body)
        if status == 200 or (status not in (404, 500, 502, 503, 504)):
            return status, body
    return last


def ingest_timeline(
    conn: sqlite3.Connection,
    handle: str,
    *,
    tags: dict[str, AssetTags] | None = None,
    count: int = 20,
    fetch: Callable[[str], tuple[int, bytes]] | None = None,
    now: datetime | None = None,
) -> IngestResult:
    """Ingest one public X account timeline via vendored x_reader (no login)."""
    now = now or utc_now()
    tag_map = tags if tags is not None else load_asset_tags()
    clean_handle = handle.lstrip("@").strip()
    key = f"user:{clean_handle.lower()}"
    fetcher = fetch or _retrying_fetch
    cutoff = (now - TIMELINE_LOOKBACK).strftime("%Y-%m-%dT%H:%M:%SZ")

    try:
        posts, problems = x_reader.read_timeline(fetcher, clean_handle, count, cutoff)
    except Exception as exc:
        msg = str(exc)
        outcome = "no_response"
        xstore.record_run(conn, key=key, source="x_reader", outcome=outcome, detail=msg[:300], at=now)
        return IngestResult(key=key, source="x_reader", outcome=outcome, post_count=0, kept_count=0, excluded_count=0, detail=msg)

    if problems and not posts:
        msg = "; ".join(problems)
        if "429" in msg:
            outcome = "rate_limited"
        elif "HTTP" in msg or "404" in msg or "50" in msg:
            outcome = "http_error"
        elif "not JSON" in msg or "response shape" in msg:
            outcome = "not_json"
        else:
            outcome = "no_response"
        xstore.record_run(conn, key=key, source="x_reader", outcome=outcome, detail=msg[:300], at=now)
        return IngestResult(key=key, source="x_reader", outcome=outcome, post_count=0, kept_count=0, excluded_count=0, detail=msg)

    kept = 0
    excluded = 0
    for item in posts:
        if not isinstance(item, dict) or not item.get("id") or "text" not in item:
            save_fixture("x_sentiment", f"timeline_{clean_handle}", json.dumps(posts, default=str))
            xstore.record_run(conn, key=key, source="x_reader", outcome="parse_fail", detail="malformed post item", at=now)
            return IngestResult(key=key, source="x_reader", outcome="parse_fail", post_count=len(posts), kept_count=0, excluded_count=0, detail="malformed post item")

        text = str(item.get("text") or "")
        matched, excl = tag_post(text, tag_map)
        if excl:
            excluded += 1
        if matched:
            kept += 1
            created_raw = item.get("created_at") or item.get("created_timestamp")
            if isinstance(created_raw, (int, float)):
                created_iso = iso(datetime.fromtimestamp(created_raw, tz=now.tzinfo))
            elif isinstance(created_raw, str) and created_raw:
                try:
                    created_iso = iso(parse_iso(created_raw))
                except Exception:
                    created_iso = iso(now)
            else:
                created_iso = iso(now)

            pid = str(item["id"])
            author = str(item.get("author") or clean_handle)
            url = str(item.get("url") or f"https://x.com/{author}/status/{pid}")
            xstore.upsert_post(
                conn,
                post_id=pid,
                key=key,
                source="x_reader",
                author=author,
                created_at=created_iso,
                text=text,
                url=url,
                assets=sorted(matched),
                seen_at=now,
            )

    xstore.record_run(
        conn,
        key=key,
        source="x_reader",
        outcome="ok",
        post_count=len(posts),
        kept_count=kept,
        excluded_count=excluded,
        at=now,
    )
    return IngestResult(key=key, source="x_reader", outcome="ok", post_count=len(posts), kept_count=kept, excluded_count=excluded)


def ingest_search_posts(
    conn: sqlite3.Connection,
    search_key: str,
    raw_posts: list[dict[str, Any]] | None,
    *,
    tags: dict[str, AssetTags] | None = None,
    source: str = "search",
    now: datetime | None = None,
) -> IngestResult:
    """Ingest search-sourced posts for a query group, or record explicit unconfigured/error state."""
    now = now or utc_now()
    tag_map = tags if tags is not None else load_asset_tags()
    if raw_posts is None:
        detail = "X search source is not configured (set FINCEPT_X_SEARCH_SOURCE or supply search feed)"
        xstore.record_run(conn, key=search_key, source=source, outcome="no_secret", detail=detail, at=now)
        return IngestResult(key=search_key, source=source, outcome="no_secret", post_count=0, kept_count=0, excluded_count=0, detail=detail)

    kept = 0
    excluded = 0
    for item in raw_posts:
        if not isinstance(item, dict) or not item.get("id") or "text" not in item:
            save_fixture("x_sentiment", f"search_{search_key}", json.dumps(raw_posts, default=str))
            xstore.record_run(conn, key=search_key, source=source, outcome="parse_fail", detail="malformed search item", at=now)
            return IngestResult(key=search_key, source=source, outcome="parse_fail", post_count=len(raw_posts), kept_count=0, excluded_count=0, detail="malformed search item")
        text = str(item.get("text") or "")
        matched, excl = tag_post(text, tag_map)
        if excl:
            excluded += 1
        if matched:
            kept += 1
            pid = str(item["id"])
            author = str(item.get("author") or "unknown")
            created_iso = str(item.get("created_at") or iso(now))
            url = str(item.get("url") or f"https://x.com/{author}/status/{pid}")
            xstore.upsert_post(
                conn,
                post_id=pid,
                key=search_key,
                source=source,
                author=author,
                created_at=created_iso,
                text=text,
                url=url,
                assets=sorted(matched),
                seen_at=now,
            )

    xstore.record_run(
        conn,
        key=search_key,
        source=source,
        outcome="ok",
        post_count=len(raw_posts),
        kept_count=kept,
        excluded_count=excluded,
        at=now,
    )
    return IngestResult(key=search_key, source=source, outcome="ok", post_count=len(raw_posts), kept_count=kept, excluded_count=excluded)


def classify_pending(
    conn: sqlite3.Connection,
    client: LLMClient,
    *,
    caps: BudgetCaps = BudgetCaps(),
    max_posts: int = 40,
    now: datetime | None = None,
) -> tuple[int, str | None]:
    """Classify newly seen unclassified posts with the LLM. Returns (labeled_count, error_code)."""
    now = now or utc_now()
    pending = xstore.pending_posts(conn, now=now, max_age=MAX_PENDING_AGE)[:max_posts]
    if not pending:
        return 0, None

    if not client.available():
        return 0, "NOT_BUILT"

    try:
        check_budget(conn, caps, now=now)
    except CapHit:
        return 0, "LLM_CAP"

    batch = [
        {
            "post_id": r["post_id"],
            "assets": json.loads(r["assets_json"]),
            "text": r["text"][:500],
        }
        for r in pending
    ]
    user_prompt = "Label stance for each post:\n" + json.dumps(batch, ensure_ascii=False)
    schema = {
        "type": "object",
        "additionalProperties": {
            "type": "object",
            "additionalProperties": {"type": "string", "enum": ["bull", "bear", "neutral"]},
        },
    }

    try:
        reply = client.complete(STANCE_SYSTEM, user_prompt, effort="low", schema=schema)
    except CapHit:
        return 0, "LLM_CAP"
    except LLMError:
        return 0, "LLM_ERROR"

    record_usage(conn, LLM_JOB, reply, now=now)

    try:
        parsed = extract_json_object(reply.text)
    except Exception:
        return 0, "PARSE_FAIL"

    expected_assets = {r["post_id"]: set(json.loads(r["assets_json"])) for r in pending}
    valid_map: dict[str, dict[str, str]] = {}
    for pid, labels in parsed.items():
        if pid not in expected_assets or not isinstance(labels, dict):
            continue
        cleaned: dict[str, str] = {}
        for asset, stance in labels.items():
            if asset in expected_assets[pid] and isinstance(stance, str) and stance.lower() in STANCES:
                cleaned[asset] = stance.lower()
        if cleaned:
            valid_map[pid] = cleaned

    if not valid_map:
        return 0, None

    for r in pending:
        pid = r["post_id"]
        xstore.mark_classified(conn, pid, valid_map.get(pid))
    return len(valid_map), None


def _mention_stats(conn: sqlite3.Connection, key: str, now: datetime) -> tuple[int, float | None, float | None, float | None]:
    """Compute (mention_count, mention_rate, mention_zscore, exclude_reject_share_7d)."""
    runs = xstore.runs_since(conn, key, now - timedelta(days=7))
    ok_runs = [r for r in runs if r["outcome"] == "ok"]
    if not ok_runs:
        return 0, None, None, None
    latest = ok_runs[-1]
    mention_count = int(latest["kept_count"])
    total_hits = sum(int(r["kept_count"]) + int(r["excluded_count"]) for r in ok_runs)
    total_excl = sum(int(r["excluded_count"]) for r in ok_runs)
    exclude_share = (total_excl / total_hits) if total_hits > 0 else None

    counts = [int(r["kept_count"]) for r in ok_runs]
    mean = sum(counts) / len(counts)
    mention_rate = round(mean, 4)
    if len(counts) < 3:
        zscore = None
    else:
        var = sum((c - mean) ** 2 for c in counts) / len(counts)
        sd = math.sqrt(var)
        zscore = round((mention_count - mean) / sd, 4) if sd > 0 else 0.0
    return mention_count, mention_rate, zscore, exclude_share


def evaluate_all(
    conn: sqlite3.Connection,
    *,
    tags: dict[str, AssetTags] | None = None,
    llm_error: str | None = None,
    stale_after: timedelta = STALE_AFTER,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Compute deterministic 4h and 1d signals for all tagged assets and persist them."""
    now = now or utc_now()
    tag_map = tags if tags is not None else load_asset_tags()
    has_pending = bool(xstore.pending_posts(conn, now=now, max_age=MAX_PENDING_AGE))
    recent_24h = xstore.posts_in_window(conn, now - timedelta(hours=24))

    results: list[dict[str, Any]] = []
    for sym, rule in tag_map.items():
        # Prefer asset/group search key if present, else fall back to any timeline run
        run_key = f"search:{rule.group}"
        latest = xstore.latest_run(conn, run_key)
        if latest is None:
            # Check if timeline runs exist (x-reader mode)
            tl_row = conn.execute("SELECT * FROM x_runs WHERE source = 'x_reader' ORDER BY at DESC, id DESC LIMIT 1").fetchone()
            if tl_row is not None:
                latest = tl_row
                run_key = tl_row["key"]

        mention_count, mention_rate, mention_zscore, exclude_share = _mention_stats(conn, run_key, now)

        # Determine source-level abstain precedence
        source_abstain: str | None = None
        if latest is None or latest["outcome"] == "no_secret":
            source_abstain = "NOT_BUILT"
        elif latest["outcome"] == "parse_fail":
            source_abstain = "PARSE_FAIL"
        elif latest["outcome"] in VENUE_OUTCOMES:
            source_abstain = "VENUE_DOWN"
        else:
            good = xstore.latest_good_run(conn, run_key)
            if good is None or (now - parse_iso(good["at"])) > stale_after:
                source_abstain = "STALE"

        if source_abstain is None and has_pending and llm_error in ("NOT_BUILT", "LLM_CAP"):
            source_abstain = llm_error

        for horizon in HORIZONS:
            cutoff = now - WINDOWS[horizon]
            bull = 0
            bear = 0
            neutral = 0
            link_only = 0
            segment_scores: list[dict[str, Any]] = []
            evidence: list[dict[str, Any]] = []

            for post in recent_24h:
                if parse_iso(post["created_at"]) < cutoff:
                    continue
                if not post["stance_json"]:
                    continue
                stances = json.loads(post["stance_json"])
                if sym not in stances:
                    continue
                st = stances[sym]
                if st == "bull":
                    bull += 1
                elif st == "bear":
                    bear += 1
                elif st == "neutral":
                    neutral += 1
                else:
                    continue
                if _is_link_only(post["text"]):
                    link_only += 1
                if len(stances) > 1 and len(segment_scores) < 50:
                    segment_scores.append({
                        "post_id": post["post_id"],
                        "author": post["author"],
                        "created_at": post["created_at"],
                        "stances": stances,
                        "text": post["text"][:200],
                    })
                if len(evidence) < 20:
                    evidence.append({
                        "post_id": post["post_id"],
                        "author": post["author"],
                        "created_at": post["created_at"],
                        "stance": st,
                        "url": post["url"],
                        "text": post["text"][:240],
                    })

            classified_count = bull + bear + neutral
            min_required = MIN_CLASSIFIED_TIMELINE if (latest and latest["source"] == "x_reader") else MIN_CLASSIFIED
            effective_mentions = classified_count if (latest and latest["source"] == "x_reader") else mention_count
            abstain = source_abstain
            if abstain is None and classified_count < min_required:
                abstain = "NOT_ENOUGH_POSTS"

            if abstain is not None:
                value = None
                bull_share = None
                confidence = None
                crowding_flag = False
            else:
                directional = bull + bear
                if directional == 0:
                    bull_share = None
                    value = 0.0
                else:
                    raw_bull_share = bull / directional
                    bull_share = round(raw_bull_share, 4)
                    value = round(2.0 * raw_bull_share - 1.0, 4)
                confidence = round(min(1.0, classified_count / CONF_DIVISOR[horizon]), 4)
                crowding_flag = bool(
                    mention_zscore is not None
                    and mention_zscore >= 2.0
                    and bull_share is not None
                    and (bull_share >= 0.8 or bull_share <= 0.2)
                )

            link_only_share = round(link_only / classified_count, 4) if classified_count > 0 else None
            sig = {
                "asset": sym,
                "horizon": horizon,
                "as_of": iso(now),
                "value": value,
                "bull_share": bull_share,
                "confidence": confidence,
                "classified_count": classified_count,
                "mention_count": effective_mentions,
                "mention_rate": mention_rate,
                "mention_zscore": mention_zscore,
                "crowding_flag": crowding_flag,
                "abstain_reason": abstain,
                "venue_proxy": rule.venue_proxy,
                "extras": {
                    "run_key": run_key,
                    "source": latest["source"] if latest else None,
                    "last_run_at": latest["at"] if latest else None,
                    "last_outcome": latest["outcome"] if latest else None,
                    "exclude_reject_share": round(exclude_share, 4) if exclude_share is not None else None,
                    "link_only_share": link_only_share,
                    "segment_scores": segment_scores,
                    "evidence": evidence,
                    "regime_read_fuel": value,
                    "regime_read_fade": (-value if (crowding_flag and value is not None) else value),
                },
            }
            xstore.save_signal(conn, sig)
            results.append(sig)

        # Auto-flag for weekly spot check if exclude_reject_share > 15%
        if exclude_share is not None and exclude_share > EXCLUDE_FLAG_THRESHOLD:
            flag_asset_for_spot_check(conn, sym, reason="exclude_share", now=now)

    return results


def flag_asset_for_spot_check(
    conn: sqlite3.Connection,
    asset: str,
    *,
    reason: str = "manual",
    limit: int = 20,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or utc_now()
    week = iso_week(now)
    xstore.ensure_tables(conn)
    cutoff = iso(now - timedelta(days=7))
    rows = conn.execute(
        "SELECT post_id, assets_json FROM x_posts WHERE created_at >= ?",
        (cutoff,),
    ).fetchall()
    candidates = [r["post_id"] for r in rows if asset in json.loads(r["assets_json"])]
    existing_count = conn.execute(
        "SELECT COUNT(*) FROM x_spot_checks WHERE asset = ? AND week = ?",
        (asset, week),
    ).fetchone()[0]
    slots = max(0, limit - int(existing_count))
    random.shuffle(candidates)
    queued = 0
    for pid in candidates:
        if queued >= slots:
            break
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO x_spot_checks (asset, week, post_id, flag_reason)
            VALUES (?, ?, ?, ?)
            """,
            (asset, week, pid, reason),
        )
        if cur.rowcount > 0:
            queued += 1
    conn.commit()
    return {"asset": asset, "week": week, "flagged": True, "flag_reason": reason, "queued": queued}


def mark_spot_check(conn: sqlite3.Connection, item_id: int, wrong: bool, *, now: datetime | None = None) -> dict[str, Any]:
    now = now or utc_now()
    xstore.ensure_tables(conn)
    row = conn.execute("SELECT * FROM x_spot_checks WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        raise KeyError(f"spot check {item_id} not found")
    new_val = 1 if wrong else 0
    changed = row["marked_wrong"] != new_val
    if changed:
        conn.execute(
            "UPDATE x_spot_checks SET marked_wrong = ?, checked_at = ? WHERE id = ?",
            (new_val, iso(now), item_id),
        )
        conn.commit()
    updated = conn.execute("SELECT * FROM x_spot_checks WHERE id = ?", (item_id,)).fetchone()
    return {
        "id": updated["id"],
        "asset": updated["asset"],
        "week": updated["week"],
        "post_id": updated["post_id"],
        "marked_wrong": bool(updated["marked_wrong"]),
        "checked_at": updated["checked_at"],
        "changed": changed,
    }


def list_spot_checks(conn: sqlite3.Connection, *, now: datetime | None = None) -> dict[str, Any]:
    now = now or utc_now()
    this_week = iso_week(now)
    last_week = iso_week(now - timedelta(days=7))
    xstore.ensure_tables(conn)
    rows = conn.execute(
        """
        SELECT sc.*, p.author, p.created_at, p.text, p.url
        FROM x_spot_checks sc
        LEFT JOIN x_posts p ON p.post_id = sc.post_id
        WHERE sc.week IN (?, ?)
        ORDER BY sc.week DESC, sc.id DESC
        """,
        (this_week, last_week),
    ).fetchall()
    items = [
        {
            "id": r["id"],
            "asset": r["asset"],
            "week": r["week"],
            "post_id": r["post_id"],
            "flag_reason": r["flag_reason"],
            "author": r["author"],
            "created_at": r["created_at"],
            "text": r["text"],
            "url": r["url"],
            "marked_wrong": None if r["marked_wrong"] is None else bool(r["marked_wrong"]),
            "checked_at": r["checked_at"],
        }
        for r in rows
    ]
    return {"now": iso(now), "week": this_week, "last_week": last_week, "items": items}


def build_summary(conn: sqlite3.Connection, *, tags: dict[str, AssetTags] | None = None, now: datetime | None = None) -> dict[str, Any]:
    now = now or utc_now()
    tag_map = tags if tags is not None else load_asset_tags()
    latest = xstore.latest_signals(conn)
    rows: list[dict[str, Any]] = []
    for sym in tag_map:
        s4 = latest.get((sym, "4h"))
        s1 = latest.get((sym, "1d"))
        rows.append({
            "asset": sym,
            "h4": s4,
            "d1": s1,
        })
    return {
        "as_of": iso(now),
        "rows": rows,
        "spot_checks": list_spot_checks(conn, now=now),
    }


def get_default_accounts() -> list[str]:
    env = os.environ.get("FINCEPT_X_ACCOUNTS", "").strip()
    if env:
        return [a.strip().lstrip("@") for a in env.split(",") if a.strip()]
    return list(DEFAULT_TIMELINE_ACCOUNTS)
