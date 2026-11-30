"""JSON CLI entrypoint for Fincept PythonRunner -> Fundamental Analysis Agent Council.

Subcommands:
  run --symbol NVDA          Fetch fundamentals, build FactBook, run 4-member council
  latest --symbol NVDA       Return latest stored council run for symbol
  history [--symbol NVDA]    List recent stored council runs + budget summary
  budget                     Return current daily/monthly LLM spend vs caps
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from fincept_custom.llm import BudgetCaps, LLMClient, spend_summary
from fincept_custom.storage import connect
from fundamental_council import collector, council


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fincept Fundamental Analysis Agent Council CLI")
    parser.add_argument("--db", default=None, help="Optional external SQLite path override")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run")
    p_run.add_argument("--symbol", required=True)
    p_run.add_argument("--backend", default=None)
    p_run.add_argument("--model", default=None)

    p_latest = sub.add_parser("latest")
    p_latest.add_argument("--symbol", required=True)

    p_hist = sub.add_parser("history")
    p_hist.add_argument("--symbol", default=None)
    p_hist.add_argument("--limit", type=int, default=30)

    sub.add_parser("budget")

    args = parser.parse_args(argv)
    conn = connect(args.db)
    try:
        caps = BudgetCaps()
        if args.cmd == "run":
            snap = collector.fetch_yfinance(args.symbol)
            client = LLMClient(backend=args.backend, model=args.model)
            out = council.run_council(conn, snap, client, caps=caps)
        elif args.cmd == "latest":
            out = {
                "symbol": args.symbol.upper().strip(),
                "run": council.latest_run(conn, args.symbol),
                "budget": spend_summary(conn),
                "caps": {"day_usd": caps.day_usd, "month_usd": caps.month_usd},
            }
        elif args.cmd == "history":
            out = {
                "runs": council.list_runs(conn, symbol=args.symbol, limit=args.limit),
                "budget": spend_summary(conn),
                "caps": {"day_usd": caps.day_usd, "month_usd": caps.month_usd},
            }
        elif args.cmd == "budget":
            out = {
                "budget": spend_summary(conn),
                "caps": {"day_usd": caps.day_usd, "month_usd": caps.month_usd},
            }
        else:
            print(json.dumps({"error": f"Unknown command {args.cmd}"}))
            return 1

        print(json.dumps(out, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
