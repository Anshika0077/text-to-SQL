"""Logs every question to SQLite. Powers the history list and live metrics."""

import json
import sqlite3
import threading
from pathlib import Path

from app.config import get_settings

_lock = threading.Lock()   # FastAPI runs requests in parallel threads; one writer at a time

_DDL = """
CREATE TABLE IF NOT EXISTS query_log (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at     TEXT DEFAULT (datetime('now')),
    question       TEXT NOT NULL,
    status         TEXT NOT NULL,
    sql            TEXT,
    message        TEXT,
    row_count      INTEGER,
    attempts       INTEGER,
    self_corrected INTEGER,
    total_ms       REAL,
    llm_ms         REAL,
    db_ms          REAL,
    tokens_in      INTEGER,
    tokens_out     INTEGER,
    detail         TEXT
)
"""


def _connect() -> sqlite3.Connection:
    path = Path(get_settings().history_db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row          # rows behave like dicts
    conn.execute(_DDL)
    return conn


def log_result(result: dict) -> int:
    with _lock, _connect() as conn:
        cur = conn.execute(
            """INSERT INTO query_log (question, status, sql, message, row_count, attempts, self_corrected,
                                      total_ms, llm_ms, db_ms, tokens_in, tokens_out, detail)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                result["question"], result["status"], result.get("sql"), result.get("message"),
                result.get("row_count"), len(result.get("attempts", [])), int(bool(result.get("self_corrected"))),
                result["timings_ms"]["total"], result["timings_ms"]["llm"], result["timings_ms"]["db"],
                result["tokens"]["input"], result["tokens"]["output"],
                json.dumps({"attempts": result.get("attempts"), "explanation": result.get("explanation")}),
            ),
        )
        return int(cur.lastrowid)


def recent(limit: int = 20) -> list[dict]:
    with _lock, _connect() as conn:
        rows = conn.execute(
            "SELECT id, created_at, question, status, sql, row_count, attempts, self_corrected, total_ms "
            "FROM query_log ORDER BY id DESC LIMIT ?", (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def metrics() -> dict:
    with _lock, _connect() as conn:
        rows = conn.execute("SELECT status, attempts, self_corrected, total_ms FROM query_log").fetchall()
    total = len(rows)
    if not total:
        return {"total_queries": 0}
    ok = [r for r in rows if r["status"] == "success"]
    latencies = sorted(r["total_ms"] for r in ok) or [0.0]
    p95 = latencies[min(len(latencies) - 1, int(round(0.95 * (len(latencies) - 1))))]
    return {
        "total_queries": total,
        "success_rate": round(len(ok) / total, 3),
        "self_corrected": sum(r["self_corrected"] for r in rows),
        "blocked": sum(r["status"] == "blocked" for r in rows),
        "refused": sum(r["status"] == "refused" for r in rows),
        "failed": sum(r["status"] == "failed" for r in rows),
        "avg_attempts": round(sum(r["attempts"] for r in rows) / total, 2),
        "avg_latency_ms": round(sum(latencies) / len(latencies), 1),
        "p95_latency_ms": round(p95, 1),
    }