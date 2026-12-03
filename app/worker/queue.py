"""Background job queue supporting Redis (RQ) with SQLite fallback."""

import logging
import sqlite3
import uuid
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.config import settings

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class BaseQueue(ABC):
    """Abstract queue interface for dispatching and consuming repository indexing jobs."""

    @abstractmethod
    def enqueue_index_job(self, repo_id: str, force_reindex: bool = False) -> str:
        """Enqueue an indexing task for the given repository. Returns job identifier."""
        pass

    @abstractmethod
    def fetch_next_job(self, timeout: float = 2.0) -> Optional[dict[str, Any]]:
        """Fetch and lock the next eligible pending job for processing."""
        pass

    @abstractmethod
    def complete_job(self, job_id: str) -> None:
        """Mark job as successfully finished."""
        pass

    @abstractmethod
    def fail_job(self, job_id: str, error: str) -> None:
        """Mark job as failed with an error message."""
        pass

    def cancel_repo_jobs(self, repo_id: str) -> None:
        """Cancel or remove queued jobs for a given repository."""
        pass


class SqliteJobQueue(BaseQueue):
    """Process-safe transactional job queue using SQLite WAL mode.

    Zero-setup alternative for Windows and standalone local environments.
    """

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = db_path or (settings.data_dir / "jobs.db")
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
                CREATE TABLE IF NOT EXISTS background_jobs (
                    job_id TEXT PRIMARY KEY,
                    repo_id TEXT NOT NULL,
                    force_reindex INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            # Requeue any jobs that were stuck in 'running' state if worker crashed
            conn.execute(
                "UPDATE background_jobs SET status = 'pending' WHERE status = 'running'"
            )
            conn.commit()

    def enqueue_index_job(self, repo_id: str, force_reindex: bool = False) -> str:
        job_id = f"job_{uuid.uuid4().hex[:12]}"
        now = _now_iso()
        with self._get_connection() as conn:
            # Check if there is already a pending or running job for this repo
            cursor = conn.execute(
                "SELECT job_id FROM background_jobs WHERE repo_id = ? AND status IN ('pending', 'running')",
                (repo_id,),
            )
            existing = cursor.fetchone()
            if existing:
                return existing["job_id"]

            conn.execute(
                """
                INSERT INTO background_jobs (job_id, repo_id, force_reindex, status, error, created_at, updated_at)
                VALUES (?, ?, ?, 'pending', NULL, ?, ?)
                """,
                (job_id, repo_id, 1 if force_reindex else 0, now, now),
            )
            conn.commit()
        logger.info("Enqueued indexing job %s for repo '%s'", job_id, repo_id)
        return job_id

    def fetch_next_job(self, timeout: float = 2.0) -> Optional[dict[str, Any]]:
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT job_id, repo_id, force_reindex FROM background_jobs
                WHERE status = 'pending'
                ORDER BY created_at ASC LIMIT 1
                """
            )
            row = cursor.fetchone()
            if not row:
                return None

            job_id = row["job_id"]
            now = _now_iso()
            # Atomically mark as running
            conn.execute(
                "UPDATE background_jobs SET status = 'running', updated_at = ? WHERE job_id = ?",
                (now, job_id),
            )
            conn.commit()

            return {
                "job_id": job_id,
                "repo_id": row["repo_id"],
                "force_reindex": bool(row["force_reindex"]),
            }

    def complete_job(self, job_id: str) -> None:
        now = _now_iso()
        with self._get_connection() as conn:
            conn.execute(
                "UPDATE background_jobs SET status = 'completed', updated_at = ? WHERE job_id = ?",
                (now, job_id),
            )
            conn.commit()
        logger.info("Job %s marked as completed.", job_id)

    def fail_job(self, job_id: str, error: str) -> None:
        now = _now_iso()
        with self._get_connection() as conn:
            conn.execute(
                "UPDATE background_jobs SET status = 'failed', error = ?, updated_at = ? WHERE job_id = ?",
                (error, now, job_id),
            )
            conn.commit()
        logger.warning("Job %s failed: %s", job_id, error)

    def cancel_repo_jobs(self, repo_id: str) -> None:
        with self._get_connection() as conn:
            conn.execute(
                "DELETE FROM background_jobs WHERE repo_id = ?",
                (repo_id,),
            )
            conn.commit()


class RedisRqQueue(BaseQueue):
    """Production Redis Queue with RQ."""

    def __init__(self, redis_client):
        from rq import Queue

        self.client = redis_client
        self.rq_queue = Queue("repo_indexer", connection=redis_client)

    def enqueue_index_job(self, repo_id: str, force_reindex: bool = False) -> str:
        # Import task function dynamically
        from app.worker.worker_tasks import process_repository_indexing

        job = self.rq_queue.enqueue(
            process_repository_indexing,
            args=(repo_id, force_reindex),
            job_timeout=600,
            result_ttl=3600,
        )
        return job.id

    def fetch_next_job(self, timeout: float = 2.0) -> Optional[dict[str, Any]]:
        # In RQ mode, standard RQ worker handles job dequeueing
        return None

    def complete_job(self, job_id: str) -> None:
        pass

    def fail_job(self, job_id: str, error: str) -> None:
        pass


_QUEUE_INSTANCE: Optional[BaseQueue] = None


def get_queue() -> BaseQueue:
    """Retrieve queue instance, connecting to Redis if available, else SQLite fallback."""
    global _QUEUE_INSTANCE
    if _QUEUE_INSTANCE is not None:
        return _QUEUE_INSTANCE

    try:
        import redis

        # Short timeout only for reachability probe; RQ blocking BLPOP requires socket_timeout=None
        probe = redis.from_url(settings.redis_url, socket_connect_timeout=1.0, socket_timeout=1.0)
        probe.ping()
        probe.close()

        client = redis.from_url(settings.redis_url, socket_connect_timeout=2.0, socket_timeout=None)
        logger.info("Connected to Redis at %s for RQ background queue.", settings.redis_url)
        _QUEUE_INSTANCE = RedisRqQueue(client)
        return _QUEUE_INSTANCE
    except Exception as e:
        logger.info(
            "Redis not reachable (%s). Using process-safe SQLite queue at %s.",
            e,
            settings.data_dir / "jobs.db",
        )
        _QUEUE_INSTANCE = SqliteJobQueue()
        return _QUEUE_INSTANCE
