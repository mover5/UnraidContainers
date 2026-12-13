"""SQLite storage: audit log (append-only), Docker events, approvals, agent activity."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS audit (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          REAL NOT NULL,
    client      TEXT NOT NULL,
    scope       TEXT NOT NULL,
    tool        TEXT NOT NULL,
    target      TEXT,
    args        TEXT,
    tier        TEXT NOT NULL,
    decision    TEXT NOT NULL,
    approval_id TEXT,
    approver    TEXT,
    backend     TEXT,
    result      TEXT,
    error       TEXT,
    duration_ms INTEGER
);
CREATE INDEX IF NOT EXISTS audit_ts ON audit(ts);
CREATE INDEX IF NOT EXISTS audit_target ON audit(target, tool, decision, ts);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
    BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
    BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;

CREATE TABLE IF NOT EXISTS events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        REAL NOT NULL,
    container TEXT NOT NULL,
    action    TEXT NOT NULL,
    exit_code INTEGER,
    attrs     TEXT
);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS events_container ON events(container, ts);

CREATE TABLE IF NOT EXISTS approvals (
    id          TEXT PRIMARY KEY,
    nonce       TEXT NOT NULL,
    created     REAL NOT NULL,
    expires     REAL NOT NULL,
    client      TEXT NOT NULL,
    tool        TEXT NOT NULL,
    target      TEXT,
    args        TEXT NOT NULL,
    reason      TEXT,
    why_risky   TEXT,
    status      TEXT NOT NULL,      -- pending | approved | denied | expired | executed | failed
    decided_at  REAL,
    decided_by  TEXT,
    result      TEXT,
    error       TEXT
);
CREATE INDEX IF NOT EXISTS approvals_status ON approvals(status, expires);

CREATE TABLE IF NOT EXISTS agent_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         REAL NOT NULL,
    client     TEXT NOT NULL,
    session_id TEXT,
    event      TEXT NOT NULL,
    tool       TEXT,
    summary    TEXT,
    data       TEXT
);
CREATE INDEX IF NOT EXISTS agent_events_session ON agent_events(session_id, ts);
CREATE INDEX IF NOT EXISTS agent_events_ts ON agent_events(ts);
"""


def iso(ts: float | None) -> str:
    if ts is None:
        return ""
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def dumps(value) -> str:
    return json.dumps(value, default=str, ensure_ascii=False)


class Database:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")  # safe with WAL; FULL fsyncs every insert
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(SCHEMA)

    @contextmanager
    def tx(self):
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    def execute(self, sql: str, params: tuple | dict = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    def query(self, sql: str, params: tuple | dict = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def one(self, sql: str, params: tuple | dict = ()) -> dict | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    # -- audit ------------------------------------------------------------------------------------

    def add_audit(self, **row) -> int:
        row.setdefault("ts", time.time())
        for key in ("args", "result"):
            if key in row and not isinstance(row[key], (str, type(None))):
                row[key] = dumps(row[key])
        cols = ", ".join(row)
        marks = ", ".join(f":{c}" for c in row)
        return self.execute(f"INSERT INTO audit ({cols}) VALUES ({marks})", row).lastrowid

    def count_audit(self, *, since: float, tools: tuple[str, ...], decisions: tuple[str, ...],
                    target: str | None = None) -> int:
        sql = (f"SELECT COUNT(*) AS n FROM audit WHERE ts >= ? AND tool IN ({','.join('?' * len(tools))})"
               f" AND decision IN ({','.join('?' * len(decisions))})")
        params: list = [since, *tools, *decisions]
        if target is not None:
            sql += " AND target = ?"
            params.append(target)
        return self.one(sql, tuple(params))["n"]

    # -- events -----------------------------------------------------------------------------------

    def add_event(self, ts: float, container: str, action: str, exit_code: int | None, attrs: dict) -> None:
        self.execute(
            "INSERT INTO events (ts, container, action, exit_code, attrs) VALUES (?, ?, ?, ?, ?)",
            (ts, container, action, exit_code, dumps(attrs)),
        )

    def prune_events(self, older_than: float) -> None:
        self.execute("DELETE FROM events WHERE ts < ?", (older_than,))
        self.execute("DELETE FROM agent_events WHERE ts < ?", (older_than,))
