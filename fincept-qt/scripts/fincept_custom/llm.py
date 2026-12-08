"""Multi-provider LLM client with SQLite spend caps for custom Fincept modules.

Supports:
- `claude_cli`: invokes `claude -p` on a cheap model with no user settings,
  MCP servers or tools, and records the CLI's reported cost
- `anthropic_api`: calls Anthropic Messages API via `ANTHROPIC_API_KEY`
- `openai_compatible`: calls OpenAI, OpenRouter, Groq, DeepSeek, or local Ollama
  via `OPENAI_API_KEY` / `OPENAI_BASE_URL` (or `OLLAMA_HOST`)

All calls check daily and monthly USD spend caps before executing and record
usage into `llm_usage` in the shared custom SQLite database.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from fincept_custom.storage import iso, utc_now


class LLMError(RuntimeError):
    """Raised when an LLM backend fails."""


class CapHit(LLMError):
    """Raised when a daily or monthly USD spend cap blocks a call."""


@dataclass(frozen=True)
class LLMReply:
    text: str
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


@dataclass(frozen=True)
class BudgetCaps:
    day_usd: float = 5.0
    month_usd: float = 50.0


DEFAULT_CLAUDE_CLI_MODEL = "claude-haiku-5-5"
CLAUDE_CLI_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
# Haiku-class list rates (USD per token), used only when the CLI reports no cost.
EST_INPUT_USD = 1.0 / 1_000_000
EST_OUTPUT_USD = 5.0 / 1_000_000


def ensure_usage_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS llm_usage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            at TEXT NOT NULL,
            job TEXT NOT NULL,
            provider TEXT NOT NULL,
            model TEXT NOT NULL,
            input_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0,
            cost_usd REAL NOT NULL DEFAULT 0.0
        )
        """
    )
    conn.commit()


def spend_summary(conn: sqlite3.Connection, now: datetime | None = None, job: str | None = None) -> dict[str, float]:
    ensure_usage_table(conn)
    now = now or utc_now()
    day_prefix = now.strftime("%Y-%m-%d")
    month_prefix = now.strftime("%Y-%m")
    if job:
        day_row = conn.execute(
            "SELECT COALESCE(SUM(cost_usd), 0.0) FROM llm_usage WHERE job = ? AND at LIKE ?",
            (job, f"{day_prefix}%"),
        ).fetchone()
        month_row = conn.execute(
            "SELECT COALESCE(SUM(cost_usd), 0.0) FROM llm_usage WHERE job = ? AND at LIKE ?",
            (job, f"{month_prefix}%"),
        ).fetchone()
    else:
        day_row = conn.execute(
            "SELECT COALESCE(SUM(cost_usd), 0.0) FROM llm_usage WHERE at LIKE ?",
            (f"{day_prefix}%",),
        ).fetchone()
        month_row = conn.execute(
            "SELECT COALESCE(SUM(cost_usd), 0.0) FROM llm_usage WHERE at LIKE ?",
            (f"{month_prefix}%",),
        ).fetchone()
    return {
        "day_usd": round(float(day_row[0]), 6),
        "month_usd": round(float(month_row[0]), 6),
    }


def record_usage(conn: sqlite3.Connection, job: str, reply: LLMReply, now: datetime | None = None) -> None:
    ensure_usage_table(conn)
    conn.execute(
        """
        INSERT INTO llm_usage (at, job, provider, model, input_tokens, output_tokens, cost_usd)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            iso(now or utc_now()),
            job,
            reply.provider,
            reply.model,
            reply.input_tokens,
            reply.output_tokens,
            reply.cost_usd,
        ),
    )
    conn.commit()


def check_budget(conn: sqlite3.Connection, caps: BudgetCaps, now: datetime | None = None) -> dict[str, float]:
    summary = spend_summary(conn, now=now)
    if summary["day_usd"] >= caps.day_usd:
        raise CapHit(f"Daily LLM spend cap reached (${summary['day_usd']:.2f} / ${caps.day_usd:.2f})")
    if summary["month_usd"] >= caps.month_usd:
        raise CapHit(f"Monthly LLM spend cap reached (${summary['month_usd']:.2f} / ${caps.month_usd:.2f})")
    return summary


class LLMClient:
    """Configurable multi-provider LLM client."""

    def __init__(
        self,
        backend: str | None = None,
        model: str | None = None,
        timeout_s: int = 120,
    ) -> None:
        self.backend = (backend or os.environ.get("FINCEPT_LLM_BACKEND") or "auto").strip().lower()
        self.model = model or os.environ.get("FINCEPT_LLM_MODEL") or ""
        self.timeout_s = timeout_s

    def resolve_backend(self) -> str:
        if self.backend != "auto":
            return self.backend
        if os.environ.get("ANTHROPIC_API_KEY"):
            return "anthropic_api"
        if os.environ.get("OPENAI_API_KEY") or os.environ.get("OLLAMA_HOST"):
            return "openai_compatible"
        claude = os.environ.get("FINCEPT_CLAUDE_CLI", "claude")
        if claude.lower() != "off" and shutil.which(claude):
            return "claude_cli"
        return "none"

    def available(self) -> bool:
        b = self.resolve_backend()
        if b == "none":
            return False
        if b == "claude_cli":
            claude = os.environ.get("FINCEPT_CLAUDE_CLI", "claude")
            return claude.lower() != "off" and shutil.which(claude) is not None
        if b == "anthropic_api":
            return bool(os.environ.get("ANTHROPIC_API_KEY"))
        if b == "openai_compatible":
            return bool(os.environ.get("OPENAI_API_KEY") or os.environ.get("OLLAMA_HOST"))
        return False

    def complete(
        self,
        system: str,
        user: str,
        *,
        effort: str = "low",
        schema: dict[str, Any] | None = None,
    ) -> LLMReply:
        backend = self.resolve_backend()
        if backend == "claude_cli":
            return self._call_claude_cli(system, user, schema=schema, effort=effort)
        if backend == "anthropic_api":
            return self._call_anthropic_api(system, user, schema=schema)
        if backend == "openai_compatible":
            return self._call_openai_compatible(system, user, schema=schema)
        raise LLMError("No LLM backend configured (set ANTHROPIC_API_KEY, OPENAI_API_KEY, OLLAMA_HOST, or install claude CLI)")

    def _call_claude_cli(
        self, system: str, user: str, *, schema: dict[str, Any] | None, effort: str
    ) -> LLMReply:
        claude = os.environ.get("FINCEPT_CLAUDE_CLI", "claude")
        if claude.lower() == "off" or not shutil.which(claude):
            raise LLMError("claude CLI not available")
        prompt = f"{system}\n\n{user}"
        if schema is not None:
            prompt += "\n\nRespond ONLY with valid JSON matching this schema:\n" + json.dumps(schema)
        model = self.model or DEFAULT_CLAUDE_CLI_MODEL
        cmd = [
            claude, "-p", prompt,
            "--model", model,
            "--setting-sources", "",
            "--strict-mcp-config",
            "--tools", "",
            "--output-format", "json",
        ]
        if effort in CLAUDE_CLI_EFFORTS:
            cmd.extend(["--effort", effort])
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=self.timeout_s, check=False)
        out = proc.stdout.strip()
        try:
            data = json.loads(out)
        except ValueError:
            data = None
        if not (isinstance(data, dict) and data.get("type") == "result"):
            data = None
        if proc.returncode != 0 or (data is not None and data.get("is_error")):
            detail = proc.stderr.strip() or str((data or {}).get("result") or "")
            raise LLMError(f"claude CLI exited {proc.returncode}: {detail[:300]}")

        if data is None:
            text, usage, cost = out, {}, None
        else:
            text = str(data.get("result") or "").strip()
            usage = data.get("usage") or {}
            cost = data.get("total_cost_usd")
        in_tok = sum(
            int(usage.get(k) or 0)
            for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        )
        out_tok = int(usage.get("output_tokens") or 0)
        if isinstance(cost, bool) or not isinstance(cost, (int, float)) or cost <= 0:
            cost = (
                (in_tok or len(prompt) // 4 or 1) * EST_INPUT_USD
                + (out_tok or len(text) // 4) * EST_OUTPUT_USD
            )
        return LLMReply(
            text=text,
            provider="claude_cli",
            model=model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_usd=float(cost),
        )

    def _call_anthropic_api(self, system: str, user: str, *, schema: dict[str, Any] | None) -> LLMReply:
        api_key = os.environ.get("ANTHROPIC_API_KEY", "")
        if not api_key:
            raise LLMError("ANTHROPIC_API_KEY is not set")
        model = self.model or "claude-sonnet-4-20250514"
        user_content = user
        if schema is not None:
            user_content += "\n\nRespond ONLY with valid JSON matching this schema:\n" + json.dumps(schema)
        body = json.dumps({
            "model": model,
            "max_tokens": 1200,
            "system": system,
            "messages": [{"role": "user", "content": user_content}],
        }).encode("utf-8")
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=body,
            headers={
                "Content-Type": "application/json",
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise LLMError(f"Anthropic HTTP {exc.code}") from exc
        except Exception as exc:
            raise LLMError(f"Anthropic request failed: {exc}") from exc

        blocks = data.get("content") or []
        text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict)).strip()
        usage = data.get("usage") or {}
        in_tok = int(usage.get("input_tokens") or 0)
        out_tok = int(usage.get("output_tokens") or 0)
        # Conservative estimate ($3/M input, $15/M output for Sonnet-class models)
        cost = (in_tok * 3.0 + out_tok * 15.0) / 1_000_000.0
        return LLMReply(text=text, provider="anthropic_api", model=model, input_tokens=in_tok, output_tokens=out_tok, cost_usd=cost)

    def _call_openai_compatible(self, system: str, user: str, *, schema: dict[str, Any] | None) -> LLMReply:
        ollama = os.environ.get("OLLAMA_HOST")
        base_url = os.environ.get("OPENAI_BASE_URL") or (
            f"{ollama.rstrip('/')}/v1" if ollama else "https://api.openai.com/v1"
        )
        api_key = os.environ.get("OPENAI_API_KEY") or ("ollama" if ollama else "")
        model = self.model or ("llama3.1" if ollama else "gpt-4o-mini")
        user_content = user
        if schema is not None:
            user_content += "\n\nRespond ONLY with valid JSON matching this schema:\n" + json.dumps(schema)
        payload: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user_content},
            ],
            "temperature": 0.1,
        }
        if schema is not None:
            payload["response_format"] = {"type": "json_object"}
        req = urllib.request.Request(
            f"{base_url.rstrip('/')}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise LLMError(f"OpenAI-compatible HTTP {exc.code}") from exc
        except Exception as exc:
            raise LLMError(f"OpenAI-compatible request failed: {exc}") from exc

        choices = data.get("choices") or []
        text = ""
        if choices and isinstance(choices[0], dict):
            text = ((choices[0].get("message") or {}).get("content") or "").strip()
        usage = data.get("usage") or {}
        in_tok = int(usage.get("prompt_tokens") or 0)
        out_tok = int(usage.get("completion_tokens") or 0)
        cost = 0.0 if ollama else (in_tok * 0.5 + out_tok * 1.5) / 1_000_000.0
        return LLMReply(text=text, provider="openai_compatible", model=model, input_tokens=in_tok, output_tokens=out_tok, cost_usd=cost)


def extract_json_object(text: str) -> dict[str, Any]:
    """Parse a JSON object from LLM text, tolerating ```json fences."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise ValueError("No JSON object found in LLM output")
    parsed = json.loads(cleaned[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("Expected JSON object")
    return parsed
