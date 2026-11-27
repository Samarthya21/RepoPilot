"""Repository indexing state store supporting Redis with SQLite fallback."""

import json
import logging
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.config import settings

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class BaseStateStore:
    """Abstract interface for storing and querying repository indexing progress."""

    def set_status(
        self,
        repo_id: str,
        state: str,
        progress: int,
        files_done: int,
        files_total: int,
        chunks_total: int = 0,
        error: Optional[str] = None,
    ) -> None:
        raise NotImplementedError

    def get_status(self, repo_id: str) -> dict[str, Any]:
        raise NotImplementedError


class RedisStateStore(BaseStateStore):
    """Stores indexing state inside Redis hashes."""

    def __init__(self, redis_client):
        self.client = redis_client

    def _key(self, repo_id: str) -> str:
        return f"repo_index_status:{repo_id}"

    def set_status(
        self,
        repo_id: str,
        state: str,
        progress: int,
        files_done: int,
        files_total: int,
        chunks_total: int = 0,
        error: Optional[str] = None,
    ) -> None:
        key = self._key(repo_id)
        payload = {
            "repo_id": repo_id,
            "state": state,
            "progress": str(progress),
            "files_done": str(files_done),
            "files_total": str(files_total),
            "chunks_total": str(chunks_total),
            "error": error or "",
            "updated_at": _now_iso(),
        }
        self.client.hset(key, mapping=payload)

    def get_status(self, repo_id: str) -> dict[str, Any]:
        key = self._key(repo_id)
        data = self.client.hgetall(key)
        if not data:
            return {
                "repo_id": repo_id,
                "state": "not_started",
                "progress": 0,
                "files_done": 0,
                "files_total": 0,
                "chunks_total": 0,
                "error": None,
                "updated_at": _now_iso(),
            }
        return {
            "repo_id": data.get("repo_id", repo_id),
            "state": data.get("state", "not_started"),
            "progress": int(data.get("progress", 0)),
            "files_done": int(data.get("files_done", 0)),
            "files_total": int(data.get("files_total", 0)),
            "chunks_total": int(data.get("chunks_total", 0)),
            "error": data.get("error") if data.get("error") else None,
            "updated_at": data.get("updated_at", _now_iso()),
        }


class SqliteStateStore(BaseStateStore):
    """Zero-dependency local state store using SQLite for Windows or standalone dev."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = db_path or (settings.data_dir / "index_status.db")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_db(self) -> None:
        with self._get_connection() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS index_status (
                    repo_id TEXT PRIMARY KEY,
                    state TEXT NOT NULL,
                    progress INTEGER NOT NULL,
                    files_done INTEGER NOT NULL,
                    files_total INTEGER NOT NULL,
                    chunks_total INTEGER NOT NULL,
                    error TEXT,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def set_status(
        self,
        repo_id: str,
        state: str,
        progress: int,
        files_done: int,
        files_total: int,
        chunks_total: int = 0,
        error: Optional[str] = None,
    ) -> None:
        now = _now_iso()
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO index_status (repo_id, state, progress, files_done, files_total, chunks_total, error, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(repo_id) DO UPDATE SET
                    state=excluded.state,
                    progress=excluded.progress,
                    files_done=excluded.files_done,
                    files_total=excluded.files_total,
                    chunks_total=excluded.chunks_total,
                    error=excluded.error,
                    updated_at=excluded.updated_at
                """,
                (repo_id, state, progress, files_done, files_total, chunks_total, error, now),
            )
            conn.commit()

    def get_status(self, repo_id: str) -> dict[str, Any]:
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT repo_id, state, progress, files_done, files_total, chunks_total, error, updated_at FROM index_status WHERE repo_id = ?",
                (repo_id,),
            )
            row = cursor.fetchone()
            if not row:
                return {
                    "repo_id": repo_id,
                    "state": "not_started",
                    "progress": 0,
                    "files_done": 0,
                    "files_total": 0,
                    "chunks_total": 0,
                    "error": None,
                    "updated_at": _now_iso(),
                }
            return {
                "repo_id": row["repo_id"],
                "state": row["state"],
                "progress": row["progress"],
                "files_done": row["files_done"],
                "files_total": row["files_total"],
                "chunks_total": row["chunks_total"],
                "error": row["error"],
                "updated_at": row["updated_at"],
            }


_STATE_STORE: Optional[BaseStateStore] = None


def get_state_store() -> BaseStateStore:
    """Retrieve or initialize state store instance with automatic Redis or SQLite selection."""
    global _STATE_STORE
    if _STATE_STORE is not None:
        return _STATE_STORE

    # Try connecting to Redis first
    try:
        import redis

        client = redis.from_url(settings.redis_url, socket_timeout=1.0, decode_responses=True)
        client.ping()
        logger.info("Connected to Redis at %s for state store.", settings.redis_url)
        _STATE_STORE = RedisStateStore(client)
        return _STATE_STORE
    except Exception as e:
        logger.info(
            "Redis not reachable (%s). Using local WAL-mode SQLite state store at %s.",
            e,
            settings.data_dir / "index_status.db",
        )
        _STATE_STORE = SqliteStateStore()
        return _STATE_STORE
