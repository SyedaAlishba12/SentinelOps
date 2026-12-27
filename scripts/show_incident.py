"""Show recorded data and optional Gemini traces for one incident.

Usage:
    python scripts/show_incident.py <incident ID or first 8 characters> [database]
"""
import json
import os
import sqlite3
import sys
from pathlib import Path

if len(sys.argv) < 2:
    sys.exit(__doc__)

wanted = sys.argv[1]
database = Path(sys.argv[2] if len(sys.argv) > 2 else "data/sentinelops.db")

if not database.exists():
    sys.exit(f"No database at {database}")

connection = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
connection.row_factory = sqlite3.Row

try:
    tables = ("incidents", "agent_logs", "approvals", "recovery_logs", "escalations")

    for table in tables:
        exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()

        if not exists:
            print(f"\n===== {table}: table not present =====")
            continue

        columns = {
            row["name"]
            for row in connection.execute(f"PRAGMA table_info({table})")
        }
        if "incident_id" not in columns:
            print(f"\n===== {table}: no incident_id column =====")
            continue

        rows = connection.execute(
            f"SELECT * FROM {table} WHERE incident_id LIKE ?",
            (wanted + "%",),
        ).fetchall()

        print(f"\n===== {table}: {len(rows)} =====")
        for row in rows:
            print(json.dumps(dict(row), indent=2, default=str))
finally:
    connection.close()

trace = Path(os.environ.get("LLM_TRACE_FILE", "data/llm_trace.jsonl"))
if trace.exists():
    print(f"\n===== Gemini calls from {trace}: =====")
    matches = 0
    for line in trace.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if str(entry.get("incident_id") or "").startswith(wanted):
            print(json.dumps(entry, indent=2, default=str))
            matches += 1
    if not matches:
        print("No trace entries found for this incident.")
else:
    print(f"\nNo LLM trace file found at {trace}.")
