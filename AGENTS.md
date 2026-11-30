# AGENTS.md — Fincept Terminal Fork (`MrToAster13/fincept-terminal`)

Repo mechanics for agents working on this fork of [Fincept-Corporation/FinceptTerminal](https://github.com/Fincept-Corporation/FinceptTerminal) (AGPL-3.0).

## Purpose & Custom Modules

This repository preserves all stock Fincept Terminal features (C++20/Qt6 native UI, 50+ screens, 100+ data connectors, 18 QuantLib modules, 16+ brokers, MCP) and adds two first-class custom subsystems ported and adapted from `diet-bloomberg-terminal`:

1. **X.com Sentiment Analysis**
   - Embedded Python engine: `fincept-qt/scripts/x_sentiment/` (CLI entrypoint: `fincept-qt/scripts/x_sentiment/cli.py`)
   - Native Qt6 screen: `fincept-qt/src/screens/x_sentiment/` (route id: `"x_sentiment"`)
2. **Fundamental Analysis Agent Council**
   - Embedded Python engine: `fincept-qt/scripts/fundamental_council/` (CLI entrypoint: `fincept-qt/scripts/fundamental_council/cli.py`)
   - Native Qt6 screen: `fincept-qt/src/screens/fundamental_council/` (route id: `"fundamental_council"`)
3. **Shared Custom Infrastructure**
   - `fincept-qt/scripts/fincept_custom/`: external SQLite storage (`storage.py`), multi-provider LLM client with spend caps (`llm.py`), deterministic `FactBook` (`facts.py`), and anti-hallucination prose number checker (`numbers.py`).

## Upstream Sync

`upstream` points to `https://github.com/Fincept-Corporation/FinceptTerminal.git`. Keep custom Python code under `fincept-qt/scripts/{fincept_custom,x_sentiment,fundamental_council}` and custom Qt6 screens under `fincept-qt/src/screens/{x_sentiment,fundamental_council}` to minimize merge conflicts:

```bash
git fetch upstream
git merge upstream/main
```

## Build & Test

### Python Custom Modules (fast, no Qt required)

```bash
pytest -q fincept-qt/scripts/tests/test_custom_*.py
```

Or with `uv`:

```bash
uv run --with pytest pytest -q fincept-qt/scripts/tests/test_custom_*.py
```

### Native C++20 / Qt 6.8.3 Build

Requires Qt 6.8.3 (`qtcharts`, `qtwebsockets`, `qtmultimedia`), CMake 3.27+, Ninja, and GCC >= 12.3 / MSVC 19.40+ / Clang 15+.

Native Linux/macOS:
```bash
cd fincept-qt
cmake -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_PREFIX_PATH="$QT_PREFIX"
cmake --build build --parallel
```

Docker build (works on any host with Docker, matching upstream `Dockerfile`):
```bash
docker build -t fincept/terminal:custom .
```

## Rules

- **No runtime data or secrets in git.** Custom SQLite databases (`fincept_custom.sqlite`, WAL mode) and parse-failure fixtures live outside the repo under `FINCEPT_CUSTOM_DATA` (default `%LOCALAPPDATA%\fincept-terminal\custom` on Windows or `~/.local/share/fincept-terminal/custom` on Linux/macOS). `fincept_custom.storage` refuses any path inside the git repository.
- **AGPL-3.0 compliance.** Preserve `LICENSE` and upstream attribution in all distributions.
- **Deterministic math & verified prose.** All sentiment metrics and fundamental `FactBook` values are computed in code; LLM prose must pass `fincept_custom.numbers.check_prose` or fall back to `facts_only`.
- **Tickets** live in Elijah's Obsidian vault under `Tickets/`, project `Trading`, written via `Tickets/_tools/ticket.py`.
