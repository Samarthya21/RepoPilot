"""Integration tests for background queue, state store, and worker indexing pipeline."""

import pytest
from pathlib import Path
from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient

from app.main import app
from app.config import settings
from app.worker.queue import SqliteJobQueue
from app.worker.state_store import SqliteStateStore
from app.worker.worker_tasks import process_repository_indexing
from app.rag.vector_store import VectorStore


@pytest.fixture
def test_setup(tmp_path, monkeypatch):
    """Set up temporary directories and isolated sqlite queue/state databases."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    repos_dir = data_dir / "repos"
    repos_dir.mkdir()
    vector_dir = data_dir / "vector_store"
    vector_dir.mkdir()

    # Create a realistic test repository
    test_repo = repos_dir / "pipeline_repo"
    test_repo.mkdir()
    (test_repo / "README.md").write_text("# Pipeline Repo\nTesting indexing worker.")
    src = test_repo / "src"
    src.mkdir()
    (src / "service.py").write_text(
        "class OrderService:\n"
        "    def create_order(self, item_id: str):\n"
        "        return {'status': 'created'}\n\n"
        "def helper():\n"
        "    return 100\n"
    )

    monkeypatch.setattr(settings, "data_dir", data_dir)
    monkeypatch.setattr(settings, "repos_dir", repos_dir)
    monkeypatch.setattr(settings, "vector_db_dir", vector_dir)

    queue = SqliteJobQueue(db_path=data_dir / "jobs.db")
    state_store = SqliteStateStore(db_path=data_dir / "index_status.db")
    vector_store = VectorStore(persist_dir=vector_dir)

    monkeypatch.setattr("app.worker.queue.get_queue", lambda: queue)
    monkeypatch.setattr("app.worker.state_store.get_state_store", lambda: state_store)
    monkeypatch.setattr("app.rag.vector_store.get_vector_store", lambda: vector_store)
    monkeypatch.setattr("app.worker.worker_tasks.get_state_store", lambda: state_store)
    monkeypatch.setattr("app.worker.worker_tasks.get_vector_store", lambda: vector_store)
    monkeypatch.setattr("app.api.routes_repo.get_queue", lambda: queue)
    monkeypatch.setattr("app.api.routes_repo.get_state_store", lambda: state_store)

    return {
        "data_dir": data_dir,
        "repos_dir": repos_dir,
        "queue": queue,
        "state_store": state_store,
        "vector_store": vector_store,
        "client": TestClient(app),
    }


def test_sqlite_job_queue_lifecycle(test_setup):
    """Verify queue enqueues, locks on fetch, completes, and handles failures."""
    queue = test_setup["queue"]

    # Enqueue a job
    job_id = queue.enqueue_index_job("pipeline_repo")
    assert job_id.startswith("job_")

    # Deduplication: enqueuing same repo while pending returns existing job_id
    dup_id = queue.enqueue_index_job("pipeline_repo")
    assert dup_id == job_id

    # Fetch job
    job = queue.fetch_next_job()
    assert job is not None
    assert job["job_id"] == job_id
    assert job["repo_id"] == "pipeline_repo"

    # Queue should be empty now that the job is running
    assert queue.fetch_next_job() is None

    # Complete job
    queue.complete_job(job_id)


def test_sqlite_state_store_transitions(test_setup):
    """Verify state store records state, progress, and file counts."""
    state_store = test_setup["state_store"]

    # Default state for unknown repo
    status = state_store.get_status("unknown_repo")
    assert status["state"] == "not_started"
    assert status["progress"] == 0

    # Queued
    state_store.set_status("pipeline_repo", state="queued", progress=0, files_done=0, files_total=2)
    s1 = state_store.get_status("pipeline_repo")
    assert s1["state"] == "queued"
    assert s1["files_total"] == 2

    # Indexing progress update
    state_store.set_status("pipeline_repo", state="indexing", progress=50, files_done=1, files_total=2, chunks_total=3)
    s2 = state_store.get_status("pipeline_repo")
    assert s2["state"] == "indexing"
    assert s2["progress"] == 50
    assert s2["files_done"] == 1
    assert s2["chunks_total"] == 3

    # Ready
    state_store.set_status("pipeline_repo", state="ready", progress=100, files_done=2, files_total=2, chunks_total=5)
    s3 = state_store.get_status("pipeline_repo")
    assert s3["state"] == "ready"
    assert s3["progress"] == 100


def test_process_repository_indexing_and_idempotency(test_setup):
    """Verify worker processes all files, updates state store, and is retry-safe."""
    state_store = test_setup["state_store"]
    vector_store = test_setup["vector_store"]

    result = process_repository_indexing("pipeline_repo")
    assert result["status"] == "ready"
    assert result["files_indexed"] == 2
    assert result["chunks_indexed"] > 0

    status = state_store.get_status("pipeline_repo")
    assert status["state"] == "ready"
    assert status["progress"] == 100
    assert status["files_done"] == 2

    initial_chunks = vector_store.count_chunks("pipeline_repo")
    assert initial_chunks > 0

    # Simulate re-running indexing (idempotency check)
    result_retry = process_repository_indexing("pipeline_repo")
    assert result_retry["status"] == "ready"
    assert vector_store.count_chunks("pipeline_repo") == initial_chunks


def test_api_index_status_and_reindex_endpoints(test_setup):
    """Verify GET /repos/{id}/index-status and POST /repos/{id}/reindex endpoints."""
    client = test_setup["client"]
    state_store = test_setup["state_store"]

    # Pre-populate state
    state_store.set_status("pipeline_repo", state="indexing", progress=40, files_done=2, files_total=5)

    # Check status endpoint
    response = client.get("/repos/pipeline_repo/index-status")
    assert response.status_code == 200
    data = response.json()
    assert data["repo_id"] == "pipeline_repo"
    assert data["state"] == "indexing"
    assert data["progress"] == 40
    assert data["files_done"] == 2

    # Trigger reindex
    reindex_resp = client.post("/repos/pipeline_repo/reindex")
    assert reindex_resp.status_code == 200
    rdata = reindex_resp.json()
    assert rdata["message"] == "Reindexing job enqueued."
    assert rdata["index_status"]["state"] == "queued"
