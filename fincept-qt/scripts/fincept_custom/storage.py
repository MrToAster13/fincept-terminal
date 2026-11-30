"""External SQLite storage & path resolution for custom Fincept modules.

Runtime SQLite databases and parse-failure fixtures never live inside the git
repository. `data_dir()` resolves `FINCEPT_CUSTOM_DATA` or the OS user data
folder and refuses any path inside the repository root.
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[3]


class PathError(ValueError):
    """Raised when a configured runtime data path lies inside the repo."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_iso(text: str) -> datetime:
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _is_inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def data_dir(override: str | Path | None = None) -> Path:
    """Return the runtime data directory, refusing any path inside the repo."""
    if override is not None:
        p = Path(override).expanduser()
    elif env := os.environ.get("FINCEPT_CUSTOM_DATA"):
        p = Path(env).expanduser()
    elif os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        p = base / "fincept-terminal" / "custom"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
        p = base / "fincept-terminal" / "custom"

    if _is_inside(p, REPO_ROOT):
        raise PathError(f"Runtime data path {p} must be outside the repository ({REPO_ROOT})")
    p.mkdir(parents=True, exist_ok=True)
    return p


def connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    """Open the custom SQLite database in WAL mode with foreign keys enabled."""
    if db_path is None:
        path = data_dir() / "fincept_custom.sqlite"
    else:
        path = Path(db_path)
        if str(path) != ":memory:" and _is_inside(path, REPO_ROOT):
            raise PathError(f"Database path {path} must be outside the repository ({REPO_ROOT})")
        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def save_fixture(namespace: str, name: str, payload: str, base_dir: Path | None = None) -> Path:
    """Persist a raw parse-failure payload outside the repo for debugging."""
    root = (base_dir or data_dir()) / "fixtures" / namespace
    root.mkdir(parents=True, exist_ok=True)
    stamp = utc_now().strftime("%Y%m%dT%H%M%SZ")
    safe_name = "".join(c if c.isalnum() or c in "-_." else "_" for c in name)
    dest = root / f"{stamp}_{safe_name}.txt"
    dest.write_text(payload, encoding="utf-8", errors="replace")
    return dest
