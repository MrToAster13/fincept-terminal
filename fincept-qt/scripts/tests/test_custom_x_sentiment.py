"""Offline unit tests for fincept_custom storage/numbers and x_sentiment engine (ELI-1368, ELI-1369)."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from fincept_custom.llm import BudgetCaps, LLMClient, LLMReply
from fincept_custom.storage import PathError, REPO_ROOT, connect, data_dir, iso
from x_sentiment import engine
from x_sentiment.asset_tags import load_asset_tags, tag_post
from x_sentiment import store as xstore


class FakeLLM(LLMClient):
    def __init__(self, responses: list[str], *, avail: bool = True, cost: float = 0.01) -> None:
        super().__init__(backend="fake", model="fake-model")
        self._responses = list(responses)
        self._avail = avail
        self._cost = cost

    def available(self) -> bool:
        return self._avail

    def complete(self, system: str, user: str, *, effort: str = "low", schema=None) -> LLMReply:
        text = self._responses.pop(0) if self._responses else "{}"
        return LLMReply(text=text, provider="fake", model="fake-model", cost_usd=self._cost)


def test_storage_refuses_path_inside_repo() -> None:
    with pytest.raises(PathError):
        data_dir(REPO_ROOT / "runtime_bad")


def test_asset_tagging_matches_and_excludes() -> None:
    tags = load_asset_tags()
    matched, excl = tag_post("$BTC breaking out while digital gold narrative fades", tags)
    assert "BTC" in matched
    assert "MGC" in excl and "GOLD" in excl
    assert "MGC" not in matched and "GOLD" not in matched

    # $U should not match $U.S.
    m2, _ = tag_post("Strong $U.S. dollar today", tags)
    assert "U" not in m2
    m3, _ = tag_post("Watching $U earnings", tags)
    assert "U" in m3


def test_ingest_timeline_with_fake_fetcher(tmp_path: Path) -> None:
    conn = connect(tmp_path / "test.sqlite")
    now = datetime(2026, 11, 29, 18, 0, tzinfo=timezone.utc)
    tags = load_asset_tags()

    fx_payload = {
        "code": 200,
        "results": [
            {
                "id": "1001",
                "text": "Bullish $BTC and $NVDA setup today",
                "author": {"screen_name": "jvisserlabs"},
                "created_timestamp": int((now - timedelta(hours=1)).timestamp()),
                "url": "https://x.com/jvisserlabs/status/1001",
            },
            {
                "id": "1002",
                "text": "Digital gold is not physical gold",
                "author": {"screen_name": "jvisserlabs"},
                "created_timestamp": int((now - timedelta(hours=2)).timestamp()),
                "url": "https://x.com/jvisserlabs/status/1002",
            },
        ],
    }

    def fake_fetch(_url: str) -> tuple[int, bytes]:
        return 200, json.dumps(fx_payload).encode("utf-8")

    res = engine.ingest_timeline(conn, "jvisserlabs", tags=tags, fetch=fake_fetch, now=now)
    assert res.outcome == "ok"
    assert res.kept_count == 1
    assert res.excluded_count >= 1
    rows = xstore.posts_in_window(conn, now - timedelta(hours=24))
    assert len(rows) == 1
    assert json.loads(rows[0]["assets_json"]) == ["BTC", "NVDA"]
    conn.close()


def test_scoring_crowding_and_abstain_precedence(tmp_path: Path) -> None:
    conn = connect(tmp_path / "score.sqlite")
    now = datetime(2026, 11, 29, 18, 0, tzinfo=timezone.utc)
    tags = {"BTC": load_asset_tags()["BTC"]}

    # No runs yet -> NOT_BUILT
    sigs0 = engine.evaluate_all(conn, tags=tags, now=now)
    assert all(s["abstain_reason"] == "NOT_BUILT" and s["value"] is None for s in sigs0)

    # Seed baseline runs for z-score (6 low runs before 6-post surge -> z >= 2.0)
    for i, cnt in enumerate([1, 1, 1, 1, 1, 1]):
        xstore.record_run(
            conn,
            key="search:BTC",
            source="search",
            outcome="ok",
            post_count=cnt,
            kept_count=cnt,
            excluded_count=0,
            at=now - timedelta(minutes=10 * (6 - i)),
        )

    raw_posts = [
        {"id": f"p{i}", "text": f"$BTC rally #{i}", "author": "trader", "created_at": iso(now - timedelta(minutes=30 + i))}
        for i in range(6)
    ]
    res = engine.ingest_search_posts(conn, "search:BTC", raw_posts, tags=tags, now=now)
    assert res.outcome == "ok"

    stances = {f"p{i}": {"BTC": "bull" if i < 5 else "bear"} for i in range(6)}
    client = FakeLLM([json.dumps(stances)])
    labeled, err = engine.classify_pending(conn, client, caps=BudgetCaps(), now=now)
    assert err is None
    assert labeled == 6

    sigs = engine.evaluate_all(conn, tags=tags, now=now)
    h4 = next(s for s in sigs if s["horizon"] == "4h")
    assert h4["abstain_reason"] is None
    assert h4["classified_count"] == 6
    assert h4["bull_share"] == round(5 / 6, 4)
    assert h4["value"] == round(2 * (5 / 6) - 1, 4)
    assert h4["crowding_flag"] is True  # mention_zscore >= 2 and bull_share >= 0.8
    assert h4["extras"]["regime_read_fade"] == -h4["value"]

    # Manual spot check flag + mark wrong
    flagged = engine.flag_asset_for_spot_check(conn, "BTC", reason="manual", now=now)
    assert flagged["queued"] == 6
    sc = engine.list_spot_checks(conn, now=now)
    assert len(sc["items"]) == 6
    marked = engine.mark_spot_check(conn, sc["items"][0]["id"], True, now=now)
    assert marked["marked_wrong"] is True and marked["changed"] is True
    conn.close()


def test_unconfigured_search_records_no_secret(tmp_path: Path) -> None:
    conn = connect(tmp_path / "nosec.sqlite")
    now = datetime(2026, 11, 29, 18, 0, tzinfo=timezone.utc)
    tags = {"BTC": load_asset_tags()["BTC"]}
    res = engine.ingest_search_posts(conn, "search:BTC", None, tags=tags, now=now)
    assert res.outcome == "no_secret"
    sigs = engine.evaluate_all(conn, tags=tags, now=now)
    assert all(s["abstain_reason"] == "NOT_BUILT" for s in sigs)
    conn.close()
