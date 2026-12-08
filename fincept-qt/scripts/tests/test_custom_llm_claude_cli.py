"""claude_cli backend: cheap model, slim flags, real cost (ELI-1510)."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from fincept_custom.llm import BudgetCaps, CapHit, LLMClient, LLMError, LLMReply, check_budget, record_usage
from fincept_custom.storage import connect, iso
from x_sentiment import engine
from x_sentiment import store as xstore
from x_sentiment.asset_tags import load_asset_tags

FAKE_CLI = """#!{python}
import json, os, sys
with open(os.environ["FAKE_CLAUDE_ARGV"], "w") as f:
    json.dump(sys.argv[1:], f)
sys.stdout.write(open(os.environ["FAKE_CLAUDE_STDOUT"]).read())
sys.exit(int(os.environ.get("FAKE_CLAUDE_RC", "0")))
"""


class FakeClaude:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        script = tmp_path / "claude"
        script.write_text(FAKE_CLI.format(python=sys.executable))
        script.chmod(0o755)
        self.argv_path = tmp_path / "argv.json"
        self.stdout_path = tmp_path / "stdout.txt"
        monkeypatch.setenv("FINCEPT_CLAUDE_CLI", str(script))
        monkeypatch.setenv("FAKE_CLAUDE_ARGV", str(self.argv_path))
        monkeypatch.setenv("FAKE_CLAUDE_STDOUT", str(self.stdout_path))
        monkeypatch.delenv("FINCEPT_LLM_MODEL", raising=False)
        self.reply_json("{}")

    def reply_raw(self, text: str) -> None:
        self.stdout_path.write_text(text)

    def reply_json(self, result: str, **extra) -> None:
        payload = {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": result,
            "total_cost_usd": 0.00074819,
            "usage": {
                "input_tokens": 2,
                "cache_creation_input_tokens": 3685,
                "cache_read_input_tokens": 649,
                "output_tokens": 9,
            },
        }
        payload.update(extra)
        self.reply_raw(json.dumps(payload))

    @property
    def argv(self) -> list[str]:
        return json.loads(self.argv_path.read_text())


def flag_value(argv: list[str], flag: str) -> str:
    assert flag in argv, f"{flag} missing from {argv}"
    return argv[argv.index(flag) + 1]


@pytest.fixture
def cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeClaude:
    return FakeClaude(tmp_path, monkeypatch)


# AC1: explicit cheap model, overridable by FINCEPT_LLM_MODEL
def test_defaults_to_haiku(cli: FakeClaude) -> None:
    reply = LLMClient(backend="claude_cli").complete("sys", "user")
    assert flag_value(cli.argv, "--model") == "claude-haiku-5-5"
    assert reply.model == "claude-haiku-5-5"


def test_env_model_overrides_default(cli: FakeClaude, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FINCEPT_LLM_MODEL", "claude-opus-5-5")
    LLMClient(backend="claude_cli").complete("sys", "user")
    assert flag_value(cli.argv, "--model") == "claude-opus-5-5"


# AC1: no user settings, hooks, MCP servers or tools
def test_slim_flags(cli: FakeClaude) -> None:
    LLMClient(backend="claude_cli").complete("sys", "user")
    argv = cli.argv
    assert flag_value(argv, "--setting-sources") == ""
    assert "--strict-mcp-config" in argv
    assert flag_value(argv, "--tools") == ""
    assert flag_value(argv, "--output-format") == "json"


def test_prompt_still_follows_print_flag(cli: FakeClaude) -> None:
    LLMClient(backend="claude_cli").complete("SYSTEM TEXT", "USER TEXT", schema={"type": "object"})
    prompt = flag_value(cli.argv, "-p")
    assert prompt.startswith("SYSTEM TEXT\n\nUSER TEXT")
    assert "Respond ONLY with valid JSON" in prompt


# AC1: effort passes through
@pytest.mark.parametrize("effort", ["low", "medium", "high"])
def test_effort_passes_through(cli: FakeClaude, effort: str) -> None:
    LLMClient(backend="claude_cli").complete("sys", "user", effort=effort)
    assert flag_value(cli.argv, "--effort") == effort


def test_unknown_effort_is_not_passed(cli: FakeClaude) -> None:
    LLMClient(backend="claude_cli").complete("sys", "user", effort="bogus")
    assert "--effort" not in cli.argv


# AC2: real cost from total_cost_usd, tokens recorded
def test_real_cost_and_tokens_from_json(cli: FakeClaude) -> None:
    cli.reply_json('{"p1": {"BTC": "bull"}}', total_cost_usd=0.0123)
    reply = LLMClient(backend="claude_cli").complete("sys", "user")
    assert reply.text == '{"p1": {"BTC": "bull"}}'
    assert reply.cost_usd == pytest.approx(0.0123)
    assert reply.input_tokens == 2 + 3685 + 649
    assert reply.output_tokens == 9
    assert reply.provider == "claude_cli"


# AC2: fallback estimate when the CLI gives no usable cost
def test_missing_cost_falls_back_to_positive_estimate(cli: FakeClaude) -> None:
    cli.reply_json('{"a": 1}', total_cost_usd=None)
    reply = LLMClient(backend="claude_cli").complete("sys", "user")
    assert reply.text == '{"a": 1}'
    assert reply.cost_usd > 0


def test_zero_cost_falls_back_to_positive_estimate(cli: FakeClaude) -> None:
    cli.reply_json('{"a": 1}', total_cost_usd=0)
    assert LLMClient(backend="claude_cli").complete("sys", "user").cost_usd > 0


def test_non_json_stdout_keeps_text_and_estimates_cost(cli: FakeClaude) -> None:
    cli.reply_raw('{"p1": {"BTC": "bear"}}\n')
    reply = LLMClient(backend="claude_cli").complete("sys", "user")
    assert reply.text == '{"p1": {"BTC": "bear"}}'
    assert reply.cost_usd > 0


def test_cli_error_result_raises(cli: FakeClaude) -> None:
    cli.reply_json("API Error: overloaded", is_error=True, subtype="error_during_execution")
    with pytest.raises(LLMError):
        LLMClient(backend="claude_cli").complete("sys", "user")


# AC2: recorded cost lets the daily cap trip
def test_recorded_cli_cost_trips_daily_cap(cli: FakeClaude, tmp_path: Path) -> None:
    conn = connect(tmp_path / "cap.sqlite")
    now = datetime(2026, 12, 8, 18, 0, tzinfo=timezone.utc)
    caps = BudgetCaps(day_usd=0.01, month_usd=50.0)
    cli.reply_json("{}", total_cost_usd=0.006)
    client = LLMClient(backend="claude_cli")
    check_budget(conn, caps, now=now)
    record_usage(conn, "x_sentiment", client.complete("s", "u"), now=now)
    check_budget(conn, caps, now=now)
    record_usage(conn, "x_sentiment", client.complete("s", "u"), now=now)
    with pytest.raises(CapHit):
        check_budget(conn, caps, now=now)
    conn.close()


# AC3: labels output unchanged versus the plain-text reply the old path parsed
class TextLLM(LLMClient):
    def __init__(self, text: str) -> None:
        super().__init__(backend="fake", model="fake")
        self._text = text

    def available(self) -> bool:
        return True

    def complete(self, system, user, *, effort="low", schema=None) -> LLMReply:
        return LLMReply(text=self._text, provider="fake", model="fake", cost_usd=0.0)


def _labels_after_classify(tmp_path: Path, name: str, client: LLMClient) -> tuple[tuple[int, str | None], list]:
    conn = connect(tmp_path / f"{name}.sqlite")
    now = datetime(2026, 11, 29, 18, 0, tzinfo=timezone.utc)
    tags = {"BTC": load_asset_tags()["BTC"], "ETH": load_asset_tags()["ETH"]}
    raw_posts = [
        {"id": f"p{i}", "text": f"$BTC $ETH move #{i}", "author": "t", "created_at": iso(now - timedelta(minutes=30 + i))}
        for i in range(4)
    ]
    engine.ingest_search_posts(conn, "search:BTC", raw_posts, tags=tags, now=now)
    result = engine.classify_pending(conn, client, caps=BudgetCaps(), now=now)
    rows = conn.execute("SELECT * FROM x_posts ORDER BY post_id").fetchall()
    stored = [{k: r[k] for k in r.keys() if k not in ("classified_at",)} for r in rows]
    conn.close()
    return result, stored


def test_labels_unchanged_through_cli_json(cli: FakeClaude, tmp_path: Path) -> None:
    stances = {
        "p0": {"BTC": "bull", "ETH": "bear"},
        "p1": {"BTC": "NEUTRAL"},
        "p2": {"BTC": "moon", "ETH": "bull"},
        "p9": {"BTC": "bull"},
    }
    model_text = "```json\n" + json.dumps(stances) + "\n```"
    cli.reply_json(model_text)
    via_cli = _labels_after_classify(tmp_path, "cli", LLMClient(backend="claude_cli"))
    via_text = _labels_after_classify(tmp_path, "text", TextLLM(model_text))
    assert via_cli[0] == (3, None)
    assert via_cli == via_text
