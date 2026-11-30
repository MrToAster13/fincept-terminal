"""Deterministic FactBook builder for Fundamental Analysis Agent Council.

Code computes and formats every number; LLMs receive only `F1: ...` lines and
are verified against the exact Decimal values stored here.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from fincept_custom.facts import FactBook
from fundamental_council.collector import FundamentalSnapshot


@dataclass(frozen=True)
class BuiltFactBook:
    symbol: str
    book: FactBook
    facts_only_summary: str


def _fmt(val: float, decimals: int = 2) -> str:
    s = f"{val:.{decimals}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s


def _vals(val: float, decimals: int = 2) -> tuple[Decimal, ...]:
    rounded = Decimal(_fmt(val, decimals))
    raw = Decimal(str(val))
    return (rounded,) if rounded == raw else (rounded, raw)


def build_factbook(snap: FundamentalSnapshot) -> BuiltFactBook:
    book = FactBook()
    clauses: list[str] = []

    if snap.price is not None:
        t = f"{snap.symbol} last price is ${_fmt(snap.price)}"
        if snap.market_cap_b is not None:
            t += f" with market cap ${_fmt(snap.market_cap_b)}B"
            book.add("price_mcap", t, values=_vals(snap.price) + _vals(snap.market_cap_b), source=snap.source)
        else:
            book.add("price", t, values=_vals(snap.price), source=snap.source)
        clauses.append(t)

    if snap.revenue_yoy_pct is not None:
        sign = "+" if snap.revenue_yoy_pct > 0 else ""
        t = f"Revenue YoY growth is {sign}{_fmt(snap.revenue_yoy_pct)}%"
        book.add("revenue_growth", t, values=_vals(snap.revenue_yoy_pct), source=snap.source)
        clauses.append(t)

    margin_parts: list[str] = []
    margin_vals: list[Decimal] = []
    if snap.gross_margin_pct is not None:
        margin_parts.append(f"gross margin {_fmt(snap.gross_margin_pct)}%")
        margin_vals.extend(_vals(snap.gross_margin_pct))
    if snap.operating_margin_pct is not None:
        margin_parts.append(f"operating margin {_fmt(snap.operating_margin_pct)}%")
        margin_vals.extend(_vals(snap.operating_margin_pct))
    if snap.net_margin_pct is not None:
        margin_parts.append(f"net margin {_fmt(snap.net_margin_pct)}%")
        margin_vals.extend(_vals(snap.net_margin_pct))
    if margin_parts:
        t = "Profitability: " + ", ".join(margin_parts)
        book.add("margins", t, values=margin_vals, source=snap.source)
        clauses.append(t)

    val_parts: list[str] = []
    val_nums: list[Decimal] = []
    if snap.pe_ttm is not None:
        if snap.pe_ttm <= 0:
            val_parts.append("no positive TTM P/E (losses)")
        else:
            val_parts.append(f"TTM P/E {_fmt(snap.pe_ttm, 1)}")
            val_nums.extend(_vals(snap.pe_ttm, 1))
    if snap.pe_forward is not None and snap.pe_forward > 0:
        val_parts.append(f"forward P/E {_fmt(snap.pe_forward, 1)}")
        val_nums.extend(_vals(snap.pe_forward, 1))
    if snap.ev_ebitda is not None:
        val_parts.append(f"EV/EBITDA {_fmt(snap.ev_ebitda, 1)}")
        val_nums.extend(_vals(snap.ev_ebitda, 1))
    if val_parts:
        t = "Valuation multiples: " + ", ".join(val_parts)
        book.add("valuation", t, values=val_nums, source=snap.source)
        clauses.append(t)

    cf_parts: list[str] = []
    cf_nums: list[Decimal] = []
    if snap.fcf_b is not None:
        cf_parts.append(f"free cash flow ${_fmt(snap.fcf_b)}B")
        cf_nums.extend(_vals(snap.fcf_b))
    if snap.fcf_yield_pct is not None:
        cf_parts.append(f"FCF yield {_fmt(snap.fcf_yield_pct)}%")
        cf_nums.extend(_vals(snap.fcf_yield_pct))
    if snap.debt_to_equity is not None:
        cf_parts.append(f"debt-to-equity {_fmt(snap.debt_to_equity)}")
        cf_nums.extend(_vals(snap.debt_to_equity))
    if snap.roe_pct is not None:
        cf_parts.append(f"ROE {_fmt(snap.roe_pct)}%")
        cf_nums.extend(_vals(snap.roe_pct))
    if cf_parts:
        t = "Cash flow and balance sheet: " + ", ".join(cf_parts)
        book.add("balance_cashflow", t, values=cf_nums, source=snap.source)
        clauses.append(t)

    eps_parts: list[str] = []
    eps_nums: list[Decimal] = []
    if snap.eps_ttm is not None:
        eps_parts.append(f"TTM EPS ${_fmt(snap.eps_ttm)}")
        eps_nums.extend(_vals(snap.eps_ttm))
    if snap.eps_forward is not None:
        eps_parts.append(f"forward EPS ${_fmt(snap.eps_forward)}")
        eps_nums.extend(_vals(snap.eps_forward))
    if eps_parts:
        t = "Earnings: " + ", ".join(eps_parts)
        book.add("eps", t, values=eps_nums, source=snap.source)
        clauses.append(t)

    if snap.price_target_avg is not None:
        parts = [f"consensus price target ${_fmt(snap.price_target_avg)}"]
        nums = list(_vals(snap.price_target_avg))
        if snap.price_target_upside_pct is not None:
            sign = "+" if snap.price_target_upside_pct > 0 else ""
            parts.append(f"implied upside {sign}{_fmt(snap.price_target_upside_pct)}%")
            nums.extend(_vals(snap.price_target_upside_pct))
        if snap.analysts_count is not None:
            parts.append(f"across {snap.analysts_count} analysts")
            nums.append(Decimal(snap.analysts_count))
        t = "Analyst consensus: " + ", ".join(parts)
        book.add("consensus", t, values=nums, source=snap.source)
        clauses.append(t)

    if snap.dcf_fair_value is not None:
        t = f"DCF fair value estimate is ${_fmt(snap.dcf_fair_value)}"
        book.add("dcf", t, values=_vals(snap.dcf_fair_value), source="quantlib_dcf")
        clauses.append(t)

    summary = "; ".join(clauses) + "." if clauses else f"No fundamental metrics available for {snap.symbol}."
    return BuiltFactBook(symbol=snap.symbol, book=book, facts_only_summary=summary)
