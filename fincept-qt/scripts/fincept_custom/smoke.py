"""Embedded Python + SQLite smoke test entrypoint for Fincept's PythonRunner."""

from __future__ import annotations

import json
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from fincept_custom.storage import connect, data_dir, iso, utc_now


def main() -> int:
    try:
        root = data_dir()
        conn = connect()
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS _smoke (id INTEGER PRIMARY KEY, at TEXT NOT NULL)")
            now = iso(utc_now())
            conn.execute("INSERT INTO _smoke (at) VALUES (?)", (now,))
            conn.commit()
            count = conn.execute("SELECT COUNT(*) FROM _smoke").fetchone()[0]
        finally:
            conn.close()
        print(json.dumps({
            "ok": True,
            "python": sys.version.split()[0],
            "data_dir": str(root),
            "smoke_rows": count,
        }))
        return 0
    except Exception as exc:
        print(json.dumps({"error": str(exc)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
