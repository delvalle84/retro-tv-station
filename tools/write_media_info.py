"""Preview what the program-notes writer would send to Claude (no API call, nothing billed).

    python3 tools/write_media_info.py /opt/retrotv/data/station.db --sample 20

The real runs happen inside the station, which holds the API key:
    curl -X POST http://retrotv.local/api/director/info -H 'Content-Type: application/json' -d '{"sample": 20}'
    curl http://retrotv.local/api/director/info        # progress, the notes written, and the cost
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from station.director.media_info import PER_REQUEST, SYSTEM, describe, remaining, select_items  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("db")
    ap.add_argument("--sample", type=int)
    ap.add_argument("--limit", type=int, default=50)
    args = ap.parse_args()
    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    rows = select_items(conn, args.sample, args.limit)
    print(SYSTEM, "\n")
    print(json.dumps([describe(r) for r in rows[:PER_REQUEST]], indent=1, ensure_ascii=False))
    print(f"\n{len(rows)} titles in {-(-len(rows) // PER_REQUEST)} requests; {remaining(conn)} programs have no info yet")
    return 0


if __name__ == "__main__":
    sys.exit(main())
