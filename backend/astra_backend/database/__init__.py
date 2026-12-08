"""Persistance locale SQLite."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = 2

_DDL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, path TEXT NOT NULL UNIQUE,
  description TEXT DEFAULT '', base_branch TEXT, test_command TEXT DEFAULT '',
  created_at REAL, updated_at REAL, archived INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS conversations (
  id TEXT PRIMARY KEY, project_id TEXT, title TEXT, kind TEXT DEFAULT 'chat',
  created_at REAL, updated_at REAL
);
CREATE TABLE IF NOT EXISTS agent_sessions (
  conversation_id TEXT, agent TEXT, session_id TEXT, updated_at REAL,
  PRIMARY KEY (conversation_id, agent)
);
CREATE TABLE IF NOT EXISTS messages (
  id TEXT PRIMARY KEY, conversation_id TEXT, role TEXT, agent TEXT, kind TEXT,
  content TEXT, payload TEXT, run_id TEXT, mission_id TEXT, created_at REAL
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, created_at);
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY, conversation_id TEXT, project_id TEXT, mission_id TEXT, task_id TEXT,
  agent TEXT, purpose TEXT, status TEXT, argv TEXT, session_id TEXT, usage TEXT,
  exit_code INTEGER, error TEXT, started_at REAL, ended_at REAL
);
CREATE TABLE IF NOT EXISTS run_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, ts REAL, type TEXT, data TEXT
);
CREATE INDEX IF NOT EXISTS idx_run_events_run ON run_events(run_id, id);
CREATE TABLE IF NOT EXISTS missions (
  id TEXT PRIMARY KEY, project_id TEXT, conversation_id TEXT, objective TEXT,
  state TEXT, paused INTEGER DEFAULT 0, cycle INTEGER DEFAULT 0, max_cycles INTEGER DEFAULT 3,
  branch TEXT, base_branch TEXT, plan TEXT, review TEXT, final_report TEXT, error TEXT,
  merged_sha TEXT, created_at REAL, updated_at REAL
);
CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY, mission_id TEXT, project_id TEXT, seq INTEGER, cycle INTEGER DEFAULT 0,
  title TEXT, request TEXT, status TEXT, assigned_to TEXT, report TEXT, verification TEXT,
  delegation TEXT, created_at REAL, updated_at REAL
);
CREATE TABLE IF NOT EXISTS images (
  id TEXT PRIMARY KEY, project_id TEXT, task_id TEXT, parent_id TEXT, prompt TEXT, model TEXT,
  size TEXT, quality TEXT, path TEXT, usage TEXT, cost_usd REAL, created_at REAL
);
CREATE TABLE IF NOT EXISTS memory_entries (
  id TEXT PRIMARY KEY, scope TEXT, category TEXT, content TEXT, created_at REAL
);
CREATE INDEX IF NOT EXISTS idx_memory_scope ON memory_entries(scope, category);
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, actor TEXT, action TEXT, target TEXT, details TEXT
);
CREATE TABLE IF NOT EXISTS approvals (
  id TEXT PRIMARY KEY, ts REAL, action TEXT, summary TEXT, details TEXT, status TEXT, decided_at REAL
);
"""

_JSON_COLUMNS = {
    "payload", "argv", "usage", "plan", "review", "final_report", "request", "report",
    "verification", "details", "data", "value",
}


def new_id(prefix: str = "") -> str:
    return f"{prefix}{uuid.uuid4().hex[:12]}"


class Database:
    def __init__(self, path: Path | str):
        self.path = str(path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(_DDL)
        self._migrate()
        self._conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),)
        )

    def _migrate(self) -> None:
        """Colonnes ajoutées après la première version : ajoutées aux bases existantes, jamais supprimées."""
        added = {"missions": {"merged_sha": "TEXT"}, "runs": {"model": "TEXT", "effort": "TEXT"}}
        for table, cols in added.items():
            have = {r["name"] for r in self._conn.execute(f"PRAGMA table_info({table})")}
            for col, typ in cols.items():
                if col not in have:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")

    # -- bas niveau ---------------------------------------------------------
    @staticmethod
    def _encode(row: dict[str, Any]) -> dict[str, Any]:
        return {k: (json.dumps(v, ensure_ascii=False) if k in _JSON_COLUMNS and v is not None else v) for k, v in row.items()}

    @staticmethod
    def _decode(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        out = dict(row)
        for k in _JSON_COLUMNS & out.keys():
            if isinstance(out[k], str):
                try:
                    out[k] = json.loads(out[k])
                except ValueError:
                    pass
        return out

    def execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, tuple(params))

    def insert(self, table: str, row: dict[str, Any]) -> dict[str, Any]:
        enc = self._encode(row)
        cols = ", ".join(enc)
        marks = ", ".join("?" for _ in enc)
        self.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", enc.values())
        return row

    def update(self, table: str, key: str, key_value: Any, changes: dict[str, Any]) -> None:
        if not changes:
            return
        enc = self._encode(changes)
        sets = ", ".join(f"{c} = ?" for c in enc)
        self.execute(f"UPDATE {table} SET {sets} WHERE {key} = ?", [*enc.values(), key_value])

    def one(self, sql: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
        with self._lock:
            return self._decode(self._conn.execute(sql, tuple(params)).fetchone())

    def all(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [self._decode(r) for r in self._conn.execute(sql, tuple(params)).fetchall()]

    def get(self, table: str, row_id: Any, key: str = "id") -> dict[str, Any] | None:
        return self.one(f"SELECT * FROM {table} WHERE {key} = ?", (row_id,))

    # -- paramètres ---------------------------------------------------------
    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self.one("SELECT value FROM settings WHERE key = ?", (key,))
        return default if row is None else row["value"]

    def set_setting(self, key: str, value: Any) -> None:
        self.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )

    def all_settings(self) -> dict[str, Any]:
        return {r["key"]: r["value"] for r in self.all("SELECT key, value FROM settings")}

    # -- journal d'audit ----------------------------------------------------
    def audit(self, actor: str, action: str, target: str = "", details: dict[str, Any] | None = None) -> None:
        self.insert("audit_log", {"ts": time.time(), "actor": actor, "action": action, "target": target, "details": details or {}})

    # -- sauvegardes --------------------------------------------------------
    def backup(self, dest_dir: Path, keep: int = 10) -> Path:
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f"astra-{time.strftime('%Y%m%d-%H%M%S')}.sqlite"
        target = sqlite3.connect(str(dest))
        with self._lock:
            self._conn.backup(target)
        target.close()
        backups = sorted(dest_dir.glob("astra-*.sqlite"))
        for old in backups[:-keep]:
            old.unlink(missing_ok=True)
        return dest

    def close(self) -> None:
        with self._lock:
            self._conn.close()
