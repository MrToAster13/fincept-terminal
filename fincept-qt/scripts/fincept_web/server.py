"""Live HTTP server for Fincept Terminal Fork (X.com Sentiment & Fundamental Council).

Binds to 127.0.0.1:8792 by default so fleet-hub can reverse-proxy it cleanly
under /apps/fincept-terminal/ behind Tailscale identity. Uses only Python stdlib
for HTTP serving and calls the shared `x_sentiment`, `fundamental_council`, and
`fincept_custom` engines directly.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from fincept_custom.llm import BudgetCaps, LLMClient, spend_summary
from fincept_custom.storage import connect, data_dir, iso, utc_now
from fundamental_council import collector as fc_collector
from fundamental_council import council as fc_council
from x_sentiment import engine as x_engine
from x_sentiment.asset_tags import load_asset_tags

INDEX_HTML_PATH = Path(__file__).resolve().parent / "index.html"
_MARK_RE = re.compile(r"^/api/x/spot-checks/(\d+)/mark$")


def _read_json_body(handler: BaseHTTPRequestHandler, max_bytes: int = 1_048_576) -> dict[str, Any]:
    raw_len = handler.headers.get("Content-Length")
    if not raw_len:
        return {}
    try:
        length = int(raw_len)
    except ValueError as exc:
        raise ValueError("Invalid Content-Length") from exc
    if length < 0 or length > max_bytes:
        raise ValueError("Request body too large")
    if length == 0:
        return {}
    body = handler.rfile.read(length)
    data = json.loads(body.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("JSON body must be an object")
    return data


class FinceptWebHandler(BaseHTTPRequestHandler):
    db_path: str | None = None

    def log_message(self, format: str, *args: Any) -> None:
        sys.stderr.write(f"[fincept-web] {self.address_string()} - {format % args}\n")

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html_bytes: bytes) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(html_bytes)))
        self.end_headers()
        self.wfile.write(html_bytes)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlsplit(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            self._send_html(INDEX_HTML_PATH.read_bytes())
            return

        conn = connect(self.db_path)
        try:
            caps = BudgetCaps()
            if path == "/api/health":
                client = LLMClient()
                self._send_json(HTTPStatus.OK, {
                    "ok": True,
                    "as_of": iso(utc_now()),
                    "python": sys.version.split()[0],
                    "data_dir": str(data_dir()),
                    "llm_backend": client.resolve_backend(),
                    "llm_available": client.available(),
                    "budget": spend_summary(conn),
                    "caps": {"day_usd": caps.day_usd, "month_usd": caps.month_usd},
                })
                return

            if path == "/api/x/summary":
                tags = load_asset_tags()
                summary = x_engine.build_summary(conn, tags=tags)
                summary["default_accounts"] = x_engine.get_default_accounts()
                summary["budget"] = spend_summary(conn)
                summary["caps"] = {"day_usd": caps.day_usd, "month_usd": caps.month_usd}
                self._send_json(HTTPStatus.OK, summary)
                return

            if path == "/api/council/history":
                symbol = (qs.get("symbol") or [None])[0]
                limit_raw = (qs.get("limit") or ["30"])[0]
                limit = max(1, min(100, int(limit_raw)))
                self._send_json(HTTPStatus.OK, {
                    "runs": fc_council.list_runs(conn, symbol=symbol, limit=limit),
                    "budget": spend_summary(conn),
                    "caps": {"day_usd": caps.day_usd, "month_usd": caps.month_usd},
                })
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Not found: {path}"})
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
        finally:
            conn.close()

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlsplit(self.path)
        path = parsed.path
        try:
            body = _read_json_body(self)
        except Exception as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        conn = connect(self.db_path)
        try:
            caps = BudgetCaps()
            if path == "/api/x/refresh":
                tags = load_asset_tags()
                accounts_raw = str(body.get("accounts") or "").strip()
                accounts = (
                    [a.strip().lstrip("@") for a in accounts_raw.split(",") if a.strip()]
                    if accounts_raw
                    else x_engine.get_default_accounts()
                )
                count = max(1, min(100, int(body.get("count") or 20)))
                skip_llm = bool(body.get("skip_llm", False))
                ingested = []
                for handle in accounts:
                    res = x_engine.ingest_timeline(conn, handle, tags=tags, count=count)
                    ingested.append({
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
                if not skip_llm:
                    client = LLMClient()
                    labeled, llm_err = x_engine.classify_pending(conn, client, caps=caps)
                x_engine.evaluate_all(conn, tags=tags, llm_error=llm_err)
                summary = x_engine.build_summary(conn, tags=tags)
                summary["budget"] = spend_summary(conn)
                summary["caps"] = {"day_usd": caps.day_usd, "month_usd": caps.month_usd}
                self._send_json(HTTPStatus.OK, {
                    "ingested": ingested,
                    "labeled": labeled,
                    "llm_error": llm_err,
                    "summary": summary,
                })
                return

            if path == "/api/x/flag":
                tags = load_asset_tags()
                sym = str(body.get("symbol") or "").upper().strip()
                if sym not in tags:
                    self._send_json(HTTPStatus.UNPROCESSABLE_ENTITY, {"error": f"Unknown asset {sym!r}"})
                    return
                res = x_engine.flag_asset_for_spot_check(conn, sym, reason="manual")
                self._send_json(HTTPStatus.OK, res)
                return

            m = _MARK_RE.match(path)
            if m:
                item_id = int(m.group(1))
                wrong = bool(body.get("wrong", True))
                res = x_engine.mark_spot_check(conn, item_id, wrong)
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/council/run":
                sym = str(body.get("symbol") or "").upper().strip()
                if not sym or not re.match(r"^[A-Z0-9.\-^=]{1,20}$", sym):
                    self._send_json(HTTPStatus.UNPROCESSABLE_ENTITY, {"error": "Invalid ticker symbol"})
                    return
                snap = fc_collector.fetch_yfinance(sym)
                client = LLMClient(
                    backend=body.get("backend") or None,
                    model=body.get("model") or None,
                )
                result = fc_council.run_council(conn, snap, client, caps=caps)
                result["caps"] = {"day_usd": caps.day_usd, "month_usd": caps.month_usd}
                self._send_json(HTTPStatus.OK, result)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Not found: {path}"})
        except KeyError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
        finally:
            conn.close()


def _run_background_refresh(db_path: str | None, interval_s: int) -> None:
    """Periodically ingest x-reader timelines and score signals in the background."""
    time.sleep(2)
    while True:
        try:
            conn = connect(db_path)
            try:
                tags = load_asset_tags()
                accounts = x_engine.get_default_accounts()
                for handle in accounts:
                    x_engine.ingest_timeline(conn, handle, tags=tags, count=20)
                client = LLMClient()
                labeled, llm_err = x_engine.classify_pending(conn, client, caps=BudgetCaps())
                x_engine.evaluate_all(conn, tags=tags, llm_error=llm_err)
                sys.stderr.write(
                    f"[fincept-web] auto-refresh complete: {len(accounts)} accounts, {labeled} labeled, llm_err={llm_err}\n"
                )
            finally:
                conn.close()
        except Exception as exc:
            sys.stderr.write(f"[fincept-web] auto-refresh error: {exc}\n")
        time.sleep(max(60, interval_s))


def serve(host: str = "127.0.0.1", port: int = 8792, db_path: str | None = None) -> None:
    FinceptWebHandler.db_path = db_path
    refresh_s = int(os.environ.get("FINCEPT_X_REFRESH_S", "900"))
    if refresh_s > 0:
        t = threading.Thread(target=_run_background_refresh, args=(db_path, refresh_s), daemon=True)
        t.start()
    httpd = ThreadingHTTPServer((host, port), FinceptWebHandler)
    print(f"Fincept Terminal web dashboard listening on http://{host}:{port}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fincept Terminal Web Dashboard Server")
    parser.add_argument("--host", default=os.environ.get("FINCEPT_WEB_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("FINCEPT_WEB_PORT", "8792")))
    parser.add_argument("--db", default=None)
    args = parser.parse_args(argv)
    serve(host=args.host, port=args.port, db_path=args.db)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
