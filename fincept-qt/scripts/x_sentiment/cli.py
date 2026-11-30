"""JSON CLI entrypoint for Fincept PythonRunner -> X.com Sentiment Engine.

Subcommands:
  summary                      Return latest 4h/1d signals + weekly spot checks
  asset --symbol BTC           Return detailed signal, evidence, and segment posts
  refresh [--accounts a,b]     Ingest x-reader timelines, classify pending, evaluate signals
  spot-checks                  List this & last week's spot-check queue
  flag --symbol BTC            Manually flag an asset for this week's spot check
  mark-wrong --id 1 --wrong 1  Mark a queued spot-check post wrong (1) or right (0)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from fincept_custom.llm import BudgetCaps, LLMClient
from fincept_custom.storage import connect
from x_sentiment import engine
from x_sentiment.asset_tags import load_asset_tags


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fincept X.com Sentiment CLI")
    parser.add_argument("--db", default=None, help="Optional external SQLite path override")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("summary")

    p_asset = sub.add_parser("asset")
    p_asset.add_argument("--symbol", required=True)

    p_ref = sub.add_parser("refresh")
    p_ref.add_argument("--accounts", default="", help="Comma-separated X handles for x-reader")
    p_ref.add_argument("--count", type=int, default=20)
    p_ref.add_argument("--skip-llm", action="store_true")

    sub.add_parser("spot-checks")

    p_flag = sub.add_parser("flag")
    p_flag.add_argument("--symbol", required=True)

    p_mark = sub.add_parser("mark-wrong")
    p_mark.add_argument("--id", type=int, required=True)
    p_mark.add_argument("--wrong", type=int, choices=(0, 1), required=True)

    args = parser.parse_args(argv)
    conn = connect(args.db)
    try:
        tags = load_asset_tags()
        if args.cmd == "summary":
            out = engine.build_summary(conn, tags=tags)
        elif args.cmd == "asset":
            sym = args.symbol.upper().strip()
            if sym not in tags:
                print(json.dumps({"error": f"Unknown asset {sym}"}))
                return 1
            summary = engine.build_summary(conn, tags=tags)
            row = next((r for r in summary["rows"] if r["asset"] == sym), None)
            out = {"asset": sym, "row": row}
        elif args.cmd == "refresh":
            accounts = (
                [a.strip().lstrip("@") for a in args.accounts.split(",") if a.strip()]
                if args.accounts
                else engine.get_default_accounts()
            )
            ingest_results = []
            for handle in accounts:
                res = engine.ingest_timeline(conn, handle, tags=tags, count=args.count)
                ingest_results.append({
                    "key": res.key,
                    "source": res.source,
                    "outcome": res.outcome,
                    "post_count": res.post_count,
                    "kept_count": res.kept_count,
                    "excluded_count": res.excluded_count,
                    "detail": res.detail,
                })
            labeled = 0
            llm_err = None
            if not args.skip_llm:
                client = LLMClient()
                labeled, llm_err = engine.classify_pending(conn, client, caps=BudgetCaps())
            engine.evaluate_all(conn, tags=tags, llm_error=llm_err)
            out = {
                "ingested": ingest_results,
                "labeled": labeled,
                "llm_error": llm_err,
                "summary": engine.build_summary(conn, tags=tags),
            }
        elif args.cmd == "spot-checks":
            out = engine.list_spot_checks(conn)
        elif args.cmd == "flag":
            sym = args.symbol.upper().strip()
            if sym not in tags:
                print(json.dumps({"error": f"Unknown asset {sym}"}))
                return 1
            out = engine.flag_asset_for_spot_check(conn, sym, reason="manual")
        elif args.cmd == "mark-wrong":
            out = engine.mark_spot_check(conn, args.id, bool(args.wrong))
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
