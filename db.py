"""Small SQLite persistence layer; all methods are async and serialize writes."""
from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path


SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL,
 channel_id INTEGER UNIQUE, kind TEXT NOT NULL, workdir TEXT NOT NULL, ssh_host TEXT,
 ssh_user TEXT, ssh_port INTEGER, ssh_key TEXT, model TEXT, sandbox TEXT DEFAULT 'workspace-write',
 approval_policy TEXT DEFAULT 'on-request', reasoning_effort TEXT DEFAULT 'medium', goal TEXT,
 idle_minutes INTEGER DEFAULT 30, paused INTEGER DEFAULT 0,
 created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS threads (id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL,
 codex_thread_id TEXT NOT NULL, discord_thread_id INTEGER, title TEXT, is_active INTEGER DEFAULT 1,
 created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS queue (id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, prompt TEXT NOT NULL,
 author_id INTEGER NOT NULL, status TEXT DEFAULT 'pending', created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS audit (id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP,
 project_id INTEGER, actor_id INTEGER, action TEXT, detail TEXT);
"""


class Database:
    def __init__(self, path):
        self.path = Path(path)
        self._lock = asyncio.Lock()
        self.conn = None

    async def open(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        # Migrate databases created before per-project model/goal settings existed.
        columns = {row[1] for row in self.conn.execute("PRAGMA table_info(projects)")}
        if "reasoning_effort" not in columns:
            self.conn.execute("ALTER TABLE projects ADD COLUMN reasoning_effort TEXT DEFAULT 'medium'")
        if "goal" not in columns:
            self.conn.execute("ALTER TABLE projects ADD COLUMN goal TEXT")
        self.conn.commit()
        return self

    async def close(self):
        if self.conn: self.conn.close()

    async def execute(self, sql, args=(), *, many=False):
        async with self._lock:
            cur = self.conn.executemany(sql, args) if many else self.conn.execute(sql, args)
            self.conn.commit()
            return cur.lastrowid

    async def fetchone(self, sql, args=()):
        async with self._lock:
            return self.conn.execute(sql, args).fetchone()

    async def fetchall(self, sql, args=()):
        async with self._lock:
            return self.conn.execute(sql, args).fetchall()

    async def audit(self, project_id, actor_id, action, detail=""):
        await self.execute("INSERT INTO audit(project_id,actor_id,action,detail) VALUES(?,?,?,?)",
                           (project_id, actor_id, action, detail))
