"""Offline unit tests for Fundamental Analysis Agent Council (ELI-1371)."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from fincept_custom.llm import BudgetCaps, LLMClient, LLMReply
from fincept_custom.storage import connect
from fundamental_council import collector, council, factbook


class FakeCouncilLLM(LLMClient):
    def __init__(self, replies: list[str], *, avail: bool = True, cost: float = 0.02) -> None:
        super().__init__(backend="fake", model="fake-opus")
        self._replies = list(replies)
        self._avail = avail
        self._cost = cost

    def available(self) -> bool:
        return self._avail

    def complete(self, system: str, user: str, *, effort: str = "low", schema=None) -> LLMReply:
        text = self._replies.pop(0) if self._replies else "{}"
        return LLMReply(text=text, provider="fake", model="fake-opus", cost_usd=self._cost)


def _sample_snapshot() -> collector.FundamentalSnapshot:
    return collector.from_yfinance_info(
        "NVDA",
        {
            "shortName": "NVIDIA Corporation",
            "sector": "Technology",
            "currentPrice": 125.9,
            "marketCap": 3_100_000_000_000,
            "revenueGrowth": 0.94,
            "grossMargins": 0.75,
            "operatingMargins": 0.62,
            "profitMargins": 0.55,
            "trailingPE": 48.2,
            "forwardPE": 32.5,
            "enterpriseToEbitda": 41.0,
            "freeCashflow": 60_000_000_000,
            "debtToEquity": 17.5,
            "returnOnEquity": 1.15,
            "trailingEps": 2.61,
            "forwardEps": 3.87,
            "targetMeanPrice": 150.0,
            "numberOfAnalystOpinions": 42,
        },
        now=datetime(2026, 11, 29, 18, 0, tzinfo=timezone.utc),
    )


def test_factbook_deterministic_values() -> None:
    snap = _sample_snapshot()
    built = factbook.build_factbook(snap)
    assert len(built.book.facts) >= 6
    assert built.book.facts[0].id == "F1"
    assert "125.9" in built.facts_only_summary
    assert "94%" in built.facts_only_summary


def test_council_passes_verified_prose_and_persists(tmp_path: Path) -> None:
    conn = connect(tmp_path / "fc.sqlite")
    snap = _sample_snapshot()
    now = datetime(2026, 11, 29, 18, 0, tzinfo=timezone.utc)

    valid_replies = [
        json.dumps({
            "text": "NVDA trades at TTM P/E 48.2 and forward P/E 32.5 with free cash flow $60B and debt-to-equity 0.17.",
            "cites": ["F4", "F5"],
        }),
        json.dumps({
            "text": "Revenue YoY growth is +94% with gross margin 75% and net margin 55%.",
            "cites": ["F2", "F3"],
        }),
        json.dumps({
            "verdict": "unclear",
            "text": "TTM P/E 48.2 and EV/EBITDA 41 leave limited margin of safety if growth slows from +94%.",
            "cites": ["F2", "F4"],
        }),
        json.dumps({
            "text": "Strong profitability at 55% net margin supports growth, while TTM P/E 48.2 keeps valuation risk elevated.",
            "watch": "Watch whether revenue growth stays near +94% and forward EPS reaches $3.87.",
            "cites": ["F2", "F3", "F4", "F6"],
        }),
    ]

    result = council.run_council(conn, snap, FakeCouncilLLM(valid_replies), caps=BudgetCaps(), now=now)
    assert result["status"] == "ok"
    assert result["skeptic_verdict"] == "unclear"
    assert len(result["members"]) == 4
    assert all(m["status"] == "ok" for m in result["members"])

    hist = council.list_runs(conn, symbol="NVDA")
    assert len(hist) == 1
    assert hist[0]["skeptic_verdict"] == "unclear"
    conn.close()


def test_council_rejects_hallucinated_number_and_unknown_cite(tmp_path: Path) -> None:
    conn = connect(tmp_path / "fc_bad.sqlite")
    snap = _sample_snapshot()
    now = datetime(2026, 11, 29, 18, 0, tzinfo=timezone.utc)

    bad_replies = [
        json.dumps({
            "text": "NVDA trades at 99.9x earnings.",  # 99.9 is hallucinated
            "cites": ["F4"],
        }),
        json.dumps({
            "text": "Revenue grew at +94%.",
            "cites": ["F99"],  # unknown cite
        }),
        json.dumps({
            "verdict": "overfit_or_fragile",
            "text": "Valuation is twice as rich as normal.",  # banned number word 'twice'
            "cites": ["F4"],
        }),
        json.dumps({
            "text": "Strong margins at 55%.",
            "watch": "Watch next quarter.",  # banned word 'quarter'
            "cites": ["F3"],
        }),
    ]

    result = council.run_council(conn, snap, FakeCouncilLLM(bad_replies), caps=BudgetCaps(), now=now)
    assert result["status"] == "facts_only"
    assert all(m["status"] == "facts_only" for m in result["members"])
    assert "99.9" in result["members"][0]["problem"]
    assert "F99" in result["members"][1]["problem"]
    assert "twice" in result["members"][2]["problem"]
    assert "quarter" in result["members"][3]["problem"]
    conn.close()


def test_council_enforces_spend_cap(tmp_path: Path) -> None:
    conn = connect(tmp_path / "fc_cap.sqlite")
    snap = _sample_snapshot()
    now = datetime(2026, 11, 29, 18, 0, tzinfo=timezone.utc)

    # Cap at $0.00 -> immediately hits llm_cap
    result = council.run_council(conn, snap, FakeCouncilLLM([]), caps=BudgetCaps(day_usd=0.0, month_usd=0.0), now=now)
    assert result["status"] == "llm_cap"
    assert all(m["status"] == "llm_cap" for m in result["members"])
    conn.close()
