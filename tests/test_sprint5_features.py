"""Tests for Sprint 5 features: commit-SHA caching, repo reset, file preview, and rate-limit/context guards."""

import pytest
from pathlib import Path
from unittest.mock import MagicMock, patch
from fastapi import HTTPException

from app.config import settings
from app.core.exceptions import PathEscapeError, RateLimitExceededError, RepoSecurityError
from app.core.git_service import clone_repository, delete_repository, get_remote_commit_sha
from app.api.routes_repo import (
    RepoCloneRequest,
    load_repository,
    preview_repository_file,
    reset_repository,
)
from app.agent.agent_loop import _trim_context_budget
from app.agent.llm_interface import LLMMessage
from app.agent.groq_client import _is_groq_rate_limit
from app.worker.queue import SqliteJobQueue
from app.worker.state_store import SqliteStateStore


def test_get_remote_commit_sha_parsing():
    """Verify git ls-remote output parsing extracts remote HEAD SHA."""
    mock_res = MagicMock()
    mock_res.returncode = 0
    mock_res.stdout = "7fd1a60b01f91b314f59955a4e4d4e80d8edf11d\tHEAD\n"

    with patch("subprocess.run", return_value=mock_res) as mock_run:
        sha = get_remote_commit_sha("https://github.com/octocat/Hello-World.git")

    assert sha == "7fd1a60b01f91b314f59955a4e4d4e80d8edf11d"
    called_cmd = mock_run.call_args[0][0]
    assert called_cmd[:4] == ["git", "ls-remote", "--", "https://github.com/octocat/Hello-World.git"]


def test_commit_sha_cache_hit_and_invalidation(tmp_path, monkeypatch):
    """Verify unchanged commit SHA returns instant cache hit, while new remote SHA re-clones."""
    repos_dir = tmp_path / "repos"
    repos_dir.mkdir()
    monkeypatch.setattr(settings, "repos_dir", repos_dir)

    existing_repo = repos_dir / "octocat_Hello-World"
    existing_repo.mkdir()
    (existing_repo / "README.md").write_text("# Old Version")

    old_sha = "1111111111111111111111111111111111111111"
    new_sha = "2222222222222222222222222222222222222222"

    # 1. Reload when local SHA == remote SHA -> instant cache hit, no git clone invoked
    with patch("app.core.git_service.get_commit_sha", return_value=old_sha), \
         patch("app.core.git_service.get_remote_commit_sha", return_value=old_sha), \
         patch("subprocess.run") as mock_clone:
        res_cached = clone_repository("https://github.com/octocat/Hello-World")

    mock_clone.assert_not_called()
    assert res_cached["cached"] is True
    assert res_cached["commit_changed"] is False
    assert res_cached["cache_key"] == f"octocat/Hello-World@{old_sha}"

    # 2. Reload when remote SHA changed -> triggers re-clone with new commit
    def fake_clone(cmd, **kwargs):
        target = Path(cmd[-1])
        target.mkdir(parents=True, exist_ok=True)
        (target / "README.md").write_text("# Updated Version")
        m = MagicMock()
        m.returncode = 0
        m.stdout = ""
        m.stderr = ""
        return m

    with patch("app.core.git_service.get_commit_sha", side_effect=[old_sha, new_sha]), \
         patch("app.core.git_service.get_remote_commit_sha", return_value=new_sha), \
         patch("subprocess.run", side_effect=fake_clone) as mock_run:
        res_updated = clone_repository("https://github.com/octocat/Hello-World")

    assert mock_run.called
    assert res_updated["cached"] is False
    assert res_updated["commit_changed"] is True
    assert res_updated["commit_sha"] == new_sha
    assert res_updated["cache_key"] == f"octocat/Hello-World@{new_sha}"


def test_load_repository_skips_reindex_on_matching_sha(tmp_path, monkeypatch):
    """Verify POST /repos handler skips re-enqueueing when SHA and ready index match."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    repos_dir = data_dir / "repos"
    repos_dir.mkdir()
    monkeypatch.setattr(settings, "data_dir", data_dir)
    monkeypatch.setattr(settings, "repos_dir", repos_dir)

    repo_path = repos_dir / "octocat_Hello-World"
    repo_path.mkdir()
    (repo_path / "README.md").write_text("# Cached")

    sha = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    state_store = SqliteStateStore(db_path=data_dir / "index_status.db")
    state_store.set_status(
        repo_id="octocat_Hello-World",
        state="ready",
        progress=100,
        files_done=1,
        files_total=1,
        chunks_total=1,
        commit_sha=sha,
    )
    queue = SqliteJobQueue(db_path=data_dir / "jobs.db")

    monkeypatch.setattr("app.api.routes_repo.get_state_store", lambda: state_store)
    monkeypatch.setattr("app.api.routes_repo.get_queue", lambda: queue)

    with patch("app.core.git_service.get_commit_sha", return_value=sha), \
         patch("app.core.git_service.get_remote_commit_sha", return_value=sha):
        resp = load_repository(RepoCloneRequest(url="https://github.com/octocat/Hello-World"))

    assert resp["cached"] is True
    assert resp["commit_changed"] is False
    assert "skipped re-clone & re-index" in resp["message"]
    assert queue.fetch_next_job() is None


def test_reset_repository_clears_clone_state_and_vectors(tmp_path, monkeypatch):
    """Verify DELETE /repos/{repo_id} cleans disk files, state, queue, and vector collection."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    repos_dir = data_dir / "repos"
    repos_dir.mkdir()
    monkeypatch.setattr(settings, "data_dir", data_dir)
    monkeypatch.setattr(settings, "repos_dir", repos_dir)

    cloned = repos_dir / "temp_repo"
    cloned.mkdir()
    (cloned / "main.py").write_text("print(1)")

    state_store = SqliteStateStore(db_path=data_dir / "index_status.db")
    state_store.set_status("temp_repo", "ready", 100, 1, 1, 2, commit_sha="abc1234")
    queue = SqliteJobQueue(db_path=data_dir / "jobs.db")
    queue.enqueue_index_job("temp_repo")
    mock_vec = MagicMock()

    monkeypatch.setattr("app.api.routes_repo.get_state_store", lambda: state_store)
    monkeypatch.setattr("app.api.routes_repo.get_queue", lambda: queue)
    monkeypatch.setattr("app.api.routes_repo.get_vector_store", lambda: mock_vec)

    res = reset_repository("temp_repo")

    assert res["reset"] is True
    assert res["disk_deleted"] is True
    assert not cloned.exists()
    assert state_store.get_status("temp_repo")["state"] == "not_started"
    assert queue.fetch_next_job() is None
    mock_vec.delete_collection.assert_called_once_with("temp_repo")


def test_delete_repository_preserves_sample_repo(tmp_path, monkeypatch):
    """Verify built-in sample_repo files are preserved on reset."""
    repos_dir = tmp_path / "repos"
    repos_dir.mkdir()
    sample = repos_dir / "sample_repo"
    sample.mkdir()
    (sample / "README.md").write_text("# Sample")
    monkeypatch.setattr(settings, "repos_dir", repos_dir)

    res = delete_repository("sample_repo", preserve_sample=True)
    assert res["disk_deleted"] is False
    assert sample.exists()


def test_preview_repository_file_and_path_traversal(tmp_path, monkeypatch):
    """Verify citation preview returns highlighted bounded lines and blocks escapes."""
    repos_dir = tmp_path / "repos"
    repos_dir.mkdir()
    repo = repos_dir / "sample_repo"
    repo.mkdir()
    (repo / "app.py").write_text("\n".join([f"line_{i}" for i in range(1, 31)]))
    monkeypatch.setattr(settings, "repos_dir", repos_dir)

    snippet = preview_repository_file("sample_repo", path="app.py", start_line=10, end_line=12, context=2)
    assert snippet["file_path"] == "app.py"
    assert snippet["highlight_start"] == 10
    assert snippet["highlight_end"] == 12
    assert snippet["start_line"] == 8
    assert snippet["end_line"] == 14
    assert len(snippet["lines"]) == 7
    assert snippet["lines"][0]["text"] == "line_8"

    # Reject path traversal
    with pytest.raises(HTTPException) as exc:
        preview_repository_file("sample_repo", path="../../.env", start_line=1, end_line=5, context=0)
    assert exc.value.status_code == 400
    assert "Path traversal" in exc.value.detail


def test_trim_context_budget_prunes_oldest_tool_outputs():
    """Verify _trim_context_budget drops oldest tool observations while keeping recent ones."""
    messages = [
        LLMMessage(role="system", content="System prompt"),
        LLMMessage(role="user", content="User question"),
        LLMMessage(role="tool", name="read_file", content="A" * 500),
        LLMMessage(role="tool", name="grep_search", content="B" * 500),
        LLMMessage(role="assistant", content="Thinking"),
        LLMMessage(role="tool", name="semantic_search", content="C" * 300),
    ]

    _trim_context_budget(messages, max_total_chars=600)

    assert "omitted to stay within context budget" in messages[2].content
    assert "omitted to stay within context budget" in messages[3].content
    # Latest 2 messages remain intact
    assert messages[5].content == "C" * 300


def test_groq_rate_limit_detection():
    """Verify Groq rate limit detection catches 429 and RateLimitExceededError."""
    assert _is_groq_rate_limit(RateLimitExceededError("limit")) is True
    err_429 = Exception("Error code: 429 - Too Many Requests")
    assert _is_groq_rate_limit(err_429) is True
    assert _is_groq_rate_limit(ValueError("bad input")) is False
