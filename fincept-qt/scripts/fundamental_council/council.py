"""4-member Fundamental Analysis Agent Council with anti-hallucination verification.

Members:
1. value_quality   — Balance sheet durability, cash flow, and valuation discipline
2. growth_catalyst — Revenue trajectory, margins, EPS, and consensus upside
3. skeptic         — Adversarial risk check; returns verdict in
                     ('supported', 'unclear', 'overfit_or_fragile')
4. reviewer        — Concise plain-language bottom line + 'watch' trigger

Every member receives only code-computed `FactBook` lines (`F1..Fn`). Every
response is validated against `fincept_custom.numbers.check_prose` and
`unknown_cites`; any failure degrades cleanly to `facts_only` with the exact
rejection reason recorded.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from fincept_custom.facts import Fact, render_facts
from fincept_custom.llm import (
    BudgetCaps,
    CapHit,
    LLMClient,
    LLMError,
    check_budget,
    extract_json_object,
    record_usage,
    spend_summary,
)
from fincept_custom.numbers import NUMBER_WORDS, check_prose, unknown_cites
from fincept_custom.storage import iso, utc_now
from fundamental_council.collector import FundamentalSnapshot
from fundamental_council.factbook import build_factbook

LLM_JOB = "fundamental_council"
SKEPTIC_VERDICTS = ("supported", "unclear", "overfit_or_fragile")

_NUMBER_RULES = (
    "Strict number rules (enforced by code; any violation rejects your output):\n"
    "- Every number you write MUST appear in one of the facts below. Copy it verbatim.\n"
    "- Never compute, round, add, subtract, or derive a new number.\n"
    "- Never spell out numbers or fractions as words. Banned words include: "
    + ", ".join(NUMBER_WORDS[:20])
    + ", half, quarter, double, triple, million, billion.\n"
    "- Do NOT write fact IDs like F1 inside your prose; list cited IDs only in the `cites` JSON array.\n"
)

MEMBER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "text": {"type": "string"},
        "cites": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["text", "cites"],
    "additionalProperties": False,
}

SKEPTIC_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": list(SKEPTIC_VERDICTS)},
        "text": {"type": "string"},
        "cites": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["verdict", "text", "cites"],
    "additionalProperties": False,
}

REVIEWER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "text": {"type": "string"},
        "watch": {"type": "string"},
        "cites": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["text", "watch", "cites"],
    "additionalProperties": False,
}

VALUE_SYSTEM = (
    "You are the Value & Quality Analyst on a Fundamental Analysis Agent Council. "
    "Evaluate valuation multiples, balance-sheet resilience, and cash-flow quality in at most 4 short sentences. "
    "No investment advice.\n\n" + _NUMBER_RULES
)

GROWTH_SYSTEM = (
    "You are the Growth & Catalyst Analyst on a Fundamental Analysis Agent Council. "
    "Evaluate revenue growth, margin profile, EPS trajectory, and analyst consensus in at most 4 short sentences. "
    "No investment advice.\n\n" + _NUMBER_RULES
)

SKEPTIC_SYSTEM = (
    "You are the Adversarial Skeptic on a Fundamental Analysis Agent Council. "
    "Challenge the bull and value theses using only the facts below, highlighting valuation stretch, "
    "margin fragility, leverage, or missing data. Return a verdict: 'supported', 'unclear', or 'overfit_or_fragile'. "
    "At most 4 short sentences.\n\n" + _NUMBER_RULES
)

REVIEWER_SYSTEM = (
    "You are the Synthesis Reviewer on a Fundamental Analysis Agent Council. "
    "Write a plain-language 2-3 sentence bottom line synthesizing the facts and council views, "
    "plus a concise `watch` line stating what metric or event would change the view.\n\n" + _NUMBER_RULES
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS fundamental_council_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    as_of TEXT NOT NULL,
    status TEXT NOT NULL,
    skeptic_verdict TEXT,
    facts_only_summary TEXT NOT NULL,
    facts_json TEXT NOT NULL,
    members_json TEXT NOT NULL,
    total_cost_usd REAL NOT NULL DEFAULT 0.0,
    detail TEXT
);

CREATE INDEX IF NOT EXISTS idx_fc_runs_symbol_asof ON fundamental_council_runs(symbol, as_of);
"""


def ensure_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_SQL)
    conn.commit()


@dataclass(frozen=True)
class MemberOutput:
    role: str
    status: str  # ok | facts_only | llm_cap | error
    text: str
    cites: tuple[str, ...] = ()
    verdict: str | None = None
    watch: str | None = None
    problem: str | None = None
    cost_usd: float = 0.0

    def as_json(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "status": self.status,
            "text": self.text,
            "cites": list(self.cites),
            "verdict": self.verdict,
            "watch": self.watch,
            "problem": self.problem,
            "cost_usd": round(self.cost_usd, 6),
        }


def _validate_prose_and_cites(
    text: str,
    cites: Sequence[str],
    facts: Sequence[Fact],
    extra_text: str = "",
) -> str | None:
    bad_cites = unknown_cites(cites, facts)
    if bad_cites:
        return f"unknown fact cites: {', '.join(bad_cites)}"
    chk = check_prose(text, facts)
    if not chk.ok:
        return "number check: " + "; ".join(chk.problems)
    if extra_text:
        chk2 = check_prose(extra_text, facts)
        if not chk2.ok:
            return "watch number check: " + "; ".join(chk2.problems)
    return None


def _run_member(
    conn: sqlite3.Connection,
    client: LLMClient,
    *,
    role: str,
    system: str,
    user: str,
    schema: dict[str, Any],
    facts: Sequence[Fact],
    facts_only_summary: str,
    caps: BudgetCaps,
    now: datetime,
) -> MemberOutput:
    try:
        check_budget(conn, caps, now=now)
    except CapHit as exc:
        return MemberOutput(role=role, status="llm_cap", text=facts_only_summary, problem=str(exc))

    try:
        reply = client.complete(system, user, effort="low", schema=schema)
    except CapHit as exc:
        return MemberOutput(role=role, status="llm_cap", text=facts_only_summary, problem=str(exc))
    except LLMError as exc:
        return MemberOutput(role=role, status="facts_only", text=facts_only_summary, problem=str(exc))

    record_usage(conn, LLM_JOB, reply, now=now)

    try:
        data = extract_json_object(reply.text)
    except Exception as exc:
        return MemberOutput(
            role=role,
            status="facts_only",
            text=facts_only_summary,
            problem=f"invalid JSON: {exc}",
            cost_usd=reply.cost_usd,
        )

    text = str(data.get("text") or "").strip()
    cites_raw = data.get("cites") or []
    cites = tuple(str(c) for c in cites_raw) if isinstance(cites_raw, list) else ()
    verdict = str(data.get("verdict")) if role == "skeptic" and data.get("verdict") is not None else None
    watch = str(data.get("watch") or "").strip() if role == "reviewer" else None

    if not text:
        return MemberOutput(
            role=role,
            status="facts_only",
            text=facts_only_summary,
            problem="empty prose",
            cost_usd=reply.cost_usd,
        )
    if role == "skeptic" and verdict not in SKEPTIC_VERDICTS:
        return MemberOutput(
            role=role,
            status="facts_only",
            text=facts_only_summary,
            problem=f"invalid skeptic verdict {verdict!r}",
            cost_usd=reply.cost_usd,
        )

    problem = _validate_prose_and_cites(text, cites, facts, extra_text=watch or "")
    if problem:
        return MemberOutput(
            role=role,
            status="facts_only",
            text=facts_only_summary,
            cites=cites,
            verdict=verdict,
            watch=watch,
            problem=problem,
            cost_usd=reply.cost_usd,
        )

    return MemberOutput(
        role=role,
        status="ok",
        text=text,
        cites=cites,
        verdict=verdict,
        watch=watch,
        cost_usd=reply.cost_usd,
    )


def run_council(
    conn: sqlite3.Connection,
    snapshot: FundamentalSnapshot,
    client: LLMClient,
    *,
    caps: BudgetCaps = BudgetCaps(),
    now: datetime | None = None,
) -> dict[str, Any]:
    """Execute the 4-member Fundamental Analysis Agent Council and persist the run."""
    now = now or utc_now()
    ensure_tables(conn)
    built = build_factbook(snapshot)
    facts = built.book.facts
    rendered = render_facts(facts)

    if not facts:
        run_payload = _persist_run(
            conn,
            symbol=snapshot.symbol,
            as_of=iso(now),
            status="error",
            skeptic_verdict=None,
            facts_only_summary=built.facts_only_summary,
            facts=built.book.as_json(),
            members=[],
            total_cost=0.0,
            detail="No fundamental facts available to analyze",
        )
        return run_payload

    if not client.available():
        members = [
            MemberOutput(role=r, status="facts_only", text=built.facts_only_summary, problem="no LLM backend available")
            for r in ("value_quality", "growth_catalyst", "skeptic", "reviewer")
        ]
        return _persist_run(
            conn,
            symbol=snapshot.symbol,
            as_of=iso(now),
            status="facts_only",
            skeptic_verdict=None,
            facts_only_summary=built.facts_only_summary,
            facts=built.book.as_json(),
            members=[m.as_json() for m in members],
            total_cost=0.0,
            detail="No LLM backend available; returned deterministic FactBook summary",
        )

    base_user = f"Analyze {snapshot.symbol} ({snapshot.company_name}) using ONLY these facts:\n\n{rendered}"

    m_value = _run_member(
        conn, client, role="value_quality", system=VALUE_SYSTEM, user=base_user,
        schema=MEMBER_SCHEMA, facts=facts, facts_only_summary=built.facts_only_summary, caps=caps, now=now,
    )
    m_growth = _run_member(
        conn, client, role="growth_catalyst", system=GROWTH_SYSTEM, user=base_user,
        schema=MEMBER_SCHEMA, facts=facts, facts_only_summary=built.facts_only_summary, caps=caps, now=now,
    )
    skeptic_user = (
        f"{base_user}\n\n"
        f"Value Analyst view: {m_value.text}\n"
        f"Growth Analyst view: {m_growth.text}\n\n"
        "Critique these views using only the facts above."
    )
    m_skeptic = _run_member(
        conn, client, role="skeptic", system=SKEPTIC_SYSTEM, user=skeptic_user,
        schema=SKEPTIC_SCHEMA, facts=facts, facts_only_summary=built.facts_only_summary, caps=caps, now=now,
    )
    reviewer_user = (
        f"{base_user}\n\n"
        f"Value Analyst: {m_value.text}\n"
        f"Growth Analyst: {m_growth.text}\n"
        f"Skeptic ({m_skeptic.verdict or 'n/a'}): {m_skeptic.text}\n\n"
        "Provide the final bottom line and watch trigger."
    )
    m_reviewer = _run_member(
        conn, client, role="reviewer", system=REVIEWER_SYSTEM, user=reviewer_user,
        schema=REVIEWER_SCHEMA, facts=facts, facts_only_summary=built.facts_only_summary, caps=caps, now=now,
    )

    members = [m_value, m_growth, m_skeptic, m_reviewer]
    total_cost = sum(m.cost_usd for m in members)
    if any(m.status == "llm_cap" for m in members):
        overall = "llm_cap"
    elif all(m.status == "ok" for m in members):
        overall = "ok"
    else:
        overall = "facts_only"

    problems = [f"{m.role}: {m.problem}" for m in members if m.problem]
    return _persist_run(
        conn,
        symbol=snapshot.symbol,
        as_of=iso(now),
        status=overall,
        skeptic_verdict=m_skeptic.verdict if m_skeptic.status == "ok" else None,
        facts_only_summary=built.facts_only_summary,
        facts=built.book.as_json(),
        members=[m.as_json() for m in members],
        total_cost=total_cost,
        detail="; ".join(problems) if problems else None,
    )


def _persist_run(
    conn: sqlite3.Connection,
    *,
    symbol: str,
    as_of: str,
    status: str,
    skeptic_verdict: str | None,
    facts_only_summary: str,
    facts: list[dict[str, Any]],
    members: list[dict[str, Any]],
    total_cost: float,
    detail: str | None,
) -> dict[str, Any]:
    cur = conn.execute(
        """
        INSERT INTO fundamental_council_runs (
            symbol, as_of, status, skeptic_verdict, facts_only_summary,
            facts_json, members_json, total_cost_usd, detail
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            symbol,
            as_of,
            status,
            skeptic_verdict,
            facts_only_summary,
            json.dumps(facts),
            json.dumps(members),
            round(total_cost, 6),
            detail,
        ),
    )
    conn.commit()
    return {
        "id": int(cur.lastrowid),
        "symbol": symbol,
        "as_of": as_of,
        "status": status,
        "skeptic_verdict": skeptic_verdict,
        "facts_only_summary": facts_only_summary,
        "facts": facts,
        "members": members,
        "total_cost_usd": round(total_cost, 6),
        "detail": detail,
        "budget": spend_summary(conn),
    }


def list_runs(conn: sqlite3.Connection, *, symbol: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
    ensure_tables(conn)
    if symbol:
        rows = conn.execute(
            "SELECT * FROM fundamental_council_runs WHERE symbol = ? ORDER BY id DESC LIMIT ?",
            (symbol.upper().strip(), limit),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM fundamental_council_runs ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [_row_to_dict(r) for r in rows]


def latest_run(conn: sqlite3.Connection, symbol: str) -> dict[str, Any] | None:
    runs = list_runs(conn, symbol=symbol, limit=1)
    return runs[0] if runs else None


def _row_to_dict(r: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": r["id"],
        "symbol": r["symbol"],
        "as_of": r["as_of"],
        "status": r["status"],
        "skeptic_verdict": r["skeptic_verdict"],
        "facts_only_summary": r["facts_only_summary"],
        "facts": json.loads(r["facts_json"]),
        "members": json.loads(r["members_json"]),
        "total_cost_usd": r["total_cost_usd"],
        "detail": r["detail"],
    }
