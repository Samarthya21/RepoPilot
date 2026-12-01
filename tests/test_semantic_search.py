"""Unit tests for semantic_search MCP tool and status-aware handling."""

import pytest
from unittest.mock import MagicMock, patch

from app.mcp_server.tools.tool_semantic import semantic_search
from app.worker.state_store import SqliteStateStore


@pytest.fixture
def test_state_store(tmp_path, monkeypatch):
    """Fixture providing isolated SQLite state store."""
    db_path = tmp_path / "test_status.db"
    store = SqliteStateStore(db_path=db_path)
    monkeypatch.setattr("app.mcp_server.tools.tool_semantic.get_state_store", lambda: store)
    return store


def test_semantic_search_empty_query():
    """Verify empty query returns error message."""
    res = semantic_search("sample_repo", "   ")
    assert "Search query cannot be empty" in res


def test_semantic_search_invalid_repo_id():
    """Verify path traversal in repo_id is rejected."""
    res = semantic_search("../../malicious", "auth logic")
    assert "Security Error" in res


def test_semantic_search_not_started(test_state_store):
    """Verify status-aware graceful response when indexing not started."""
    res = semantic_search("sample_repo", "how does login work?")
    assert "not yet started" in res
    assert "grep_search and read_file" in res


def test_semantic_search_queued(test_state_store):
    """Verify status-aware graceful response when indexing is queued."""
    test_state_store.set_status("sample_repo", state="queued", progress=0, files_done=0, files_total=5)
    res = semantic_search("sample_repo", "how does login work?")
    assert "queued for background indexing" in res
    assert "grep_search, get_tree, and read_file" in res


def test_semantic_search_indexing(test_state_store):
    """Verify status-aware response includes percentage when indexing is in progress."""
    test_state_store.set_status("sample_repo", state="indexing", progress=60, files_done=3, files_total=5)
    res = semantic_search("sample_repo", "how does login work?")
    assert "60% complete" in res
    assert "3/5 files processed" in res
    assert "fall back to grep_search" in res


def test_semantic_search_failed(test_state_store):
    """Verify status-aware response reports failure reason when indexing failed."""
    test_state_store.set_status("sample_repo", state="failed", progress=20, files_done=1, files_total=5, error="Disk full")
    res = semantic_search("sample_repo", "how does login work?")
    assert "failed" in res
    assert "Disk full" in res
    assert "rely on grep_search" in res


def test_semantic_search_ready_with_results(test_state_store, monkeypatch):
    """Verify semantic_search returns citations and code chunks when ready."""
    test_state_store.set_status("sample_repo", state="ready", progress=100, files_done=5, files_total=5)

    mock_hits = [
        {
            "file_path": "src/auth.py",
            "start_line": 15,
            "end_line": 28,
            "symbol_name": "AuthService.hash_password",
            "distance": 0.234,
            "content": "def hash_password(password: str) -> str:\n    return sha256(password)",
        },
        {
            "file_path": "src/auth.py",
            "start_line": 30,
            "end_line": 45,
            "symbol_name": "AuthService.verify_token",
            "distance": 0.345,
            "content": "def verify_token(token: str) -> bool:\n    return True",
        },
    ]

    mock_vector_store = MagicMock()
    mock_vector_store.search_similar.return_value = mock_hits
    monkeypatch.setattr("app.mcp_server.tools.tool_semantic.get_vector_store", lambda: mock_vector_store)

    res = semantic_search("sample_repo", "password hashing algorithm", top_k=2)

    assert "Semantic Search Results" in res
    assert "[src/auth.py:15-28]" in res
    assert "AuthService.hash_password" in res
    assert "[src/auth.py:30-45]" in res
    assert "AuthService.verify_token" in res


def test_semantic_search_ready_empty_results(test_state_store, monkeypatch):
    """Verify helpful guidance when vector search finds 0 matches."""
    test_state_store.set_status("sample_repo", state="ready", progress=100, files_done=5, files_total=5)

    mock_vector_store = MagicMock()
    mock_vector_store.search_similar.return_value = []
    monkeypatch.setattr("app.mcp_server.tools.tool_semantic.get_vector_store", lambda: mock_vector_store)

    res = semantic_search("sample_repo", "quantum entanglement simulation", top_k=5)
    assert "No semantically similar code chunks found" in res
    assert "use grep_search" in res
