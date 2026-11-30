"""Structured equity fundamentals collector for the Fundamental Analysis Council.

Pulls valuation, growth, profitability, cash-flow, balance-sheet, and analyst
consensus fields using Fincept's Python ecosystem (`yfinance` when installed)
with an injectable fetcher interface so unit tests run completely offline.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from fincept_custom.storage import iso, utc_now


@dataclass(frozen=True)
class FundamentalSnapshot:
    symbol: str
    as_of: str
    source: str
    company_name: str = ""
    sector: str = ""
    price: float | None = None
    market_cap_b: float | None = None
    revenue_yoy_pct: float | None = None
    gross_margin_pct: float | None = None
    operating_margin_pct: float | None = None
    net_margin_pct: float | None = None
    pe_ttm: float | None = None
    pe_forward: float | None = None
    ev_ebitda: float | None = None
    fcf_b: float | None = None
    fcf_yield_pct: float | None = None
    debt_to_equity: float | None = None
    roe_pct: float | None = None
    eps_ttm: float | None = None
    eps_forward: float | None = None
    price_target_avg: float | None = None
    price_target_upside_pct: float | None = None
    analysts_count: int | None = None
    dcf_fair_value: float | None = None
    extras: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "as_of": self.as_of,
            "source": self.source,
            "company_name": self.company_name,
            "sector": self.sector,
            "price": self.price,
            "market_cap_b": self.market_cap_b,
            "revenue_yoy_pct": self.revenue_yoy_pct,
            "gross_margin_pct": self.gross_margin_pct,
            "operating_margin_pct": self.operating_margin_pct,
            "net_margin_pct": self.net_margin_pct,
            "pe_ttm": self.pe_ttm,
            "pe_forward": self.pe_forward,
            "ev_ebitda": self.ev_ebitda,
            "fcf_b": self.fcf_b,
            "fcf_yield_pct": self.fcf_yield_pct,
            "debt_to_equity": self.debt_to_equity,
            "roe_pct": self.roe_pct,
            "eps_ttm": self.eps_ttm,
            "eps_forward": self.eps_forward,
            "price_target_avg": self.price_target_avg,
            "price_target_upside_pct": self.price_target_upside_pct,
            "analysts_count": self.analysts_count,
            "dcf_fair_value": self.dcf_fair_value,
            "extras": self.extras,
        }


def _num(x: Any) -> float | None:
    if x is None or isinstance(x, (bool, str, bytes)):
        return None
    try:
        v = float(x)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def _pct(x: Any) -> float | None:
    v = _num(x)
    return round(v * 100.0, 2) if v is not None else None


def _billions(x: Any) -> float | None:
    v = _num(x)
    return round(v / 1e9, 2) if v is not None else None


def from_yfinance_info(symbol: str, info: dict[str, Any], *, now: datetime | None = None) -> FundamentalSnapshot:
    """Normalize a yfinance Ticker.info dict into a FundamentalSnapshot."""
    now = now or utc_now()
    price = _num(info.get("currentPrice") or info.get("regularMarketPrice"))
    mcap = _num(info.get("marketCap"))
    fcf = _num(info.get("freeCashflow"))
    fcf_yield = round((fcf / mcap) * 100.0, 2) if (fcf is not None and mcap and mcap > 0) else None
    target = _num(info.get("targetMeanPrice"))
    upside = round(((target - price) / price) * 100.0, 2) if (target is not None and price and price > 0) else None
    analysts = info.get("numberOfAnalystOpinions")
    analysts_int = int(analysts) if isinstance(analysts, (int, float)) and analysts >= 0 else None
    dte = _num(info.get("debtToEquity"))
    if dte is not None:
        dte = round(dte / 100.0 if dte > 10 else dte, 2)

    return FundamentalSnapshot(
        symbol=symbol.upper().strip(),
        as_of=iso(now),
        source="yfinance",
        company_name=str(info.get("shortName") or info.get("longName") or symbol.upper()),
        sector=str(info.get("sector") or ""),
        price=round(price, 2) if price is not None else None,
        market_cap_b=_billions(mcap),
        revenue_yoy_pct=_pct(info.get("revenueGrowth")),
        gross_margin_pct=_pct(info.get("grossMargins")),
        operating_margin_pct=_pct(info.get("operatingMargins")),
        net_margin_pct=_pct(info.get("profitMargins")),
        pe_ttm=round(_num(info.get("trailingPE")), 2) if _num(info.get("trailingPE")) is not None else None,
        pe_forward=round(_num(info.get("forwardPE")), 2) if _num(info.get("forwardPE")) is not None else None,
        ev_ebitda=round(_num(info.get("enterpriseToEbitda")), 2) if _num(info.get("enterpriseToEbitda")) is not None else None,
        fcf_b=_billions(fcf),
        fcf_yield_pct=fcf_yield,
        debt_to_equity=dte,
        roe_pct=_pct(info.get("returnOnEquity")),
        eps_ttm=round(_num(info.get("trailingEps")), 2) if _num(info.get("trailingEps")) is not None else None,
        eps_forward=round(_num(info.get("forwardEps")), 2) if _num(info.get("forwardEps")) is not None else None,
        price_target_avg=round(target, 2) if target is not None else None,
        price_target_upside_pct=upside,
        analysts_count=analysts_int,
    )


def fetch_yfinance(symbol: str, *, now: datetime | None = None) -> FundamentalSnapshot:
    """Fetch live fundamentals via Fincept's installed yfinance package."""
    try:
        import yfinance as yf  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError("yfinance is not installed in the active Python environment") from exc
    ticker = yf.Ticker(symbol.upper().strip())
    info = ticker.info or {}
    if not info or (not info.get("regularMarketPrice") and not info.get("currentPrice") and not info.get("marketCap")):
        raise RuntimeError(f"No fundamental data returned by yfinance for {symbol}")
    return from_yfinance_info(symbol, info, now=now)
