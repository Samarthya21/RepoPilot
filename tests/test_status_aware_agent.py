"""Unit and integration tests for status-aware prompt generation and agent tool selection."""

import pytest
from unittest.mock import MagicMock, patch

from app.agent.prompts import build_system_prompt
from app.agent.agent_loop import run_agent_turn, extract_citations
from app.agent.llm_interface import BaseLLMClient, LLMMessage, LLMResponse, ToolCall


def test_build_system_prompt_ready_status():
    """Verify system prompt guides agent to use semantic_search when status is ready."""
    status = {"state": "ready", "progress": 100, "files_done": 10, "files_total": 10}
    prompt = build_system_prompt("my_repo", index_status=status)

    assert "my_repo" in prompt
    assert "READY (100%)" in prompt
    assert "WHEN TO USE `semantic_search`" in prompt
    assert "WHEN TO USE `grep_search`" in prompt
    assert "[relative/path/to/file.ext:start_line-end_line]" in prompt
    assert "<untrusted_repo_content>" in prompt


def test_build_system_prompt_indexing_status():
    """Verify system prompt warns agent not to rely on semantic_search during indexing."""
    status = {"state": "indexing", "progress": 40, "files_done": 4, "files_total": 10}
    prompt = build_system_prompt("my_repo", index_status=status)

    assert "INDEXING IN PROGRESS (40%: 4/10 files processed)" in prompt
    assert "Do NOT rely on `semantic_search`" in prompt
    assert "MUST fall back to `grep_search`" in prompt


def test_build_system_prompt_queued_and_failed_status():
    """Verify system prompt handles queued and failed statuses."""
    queued_prompt = build_system_prompt("my_repo", index_status={"state": "queued"})
    assert "QUEUED" in queued_prompt

    failed_prompt = build_system_prompt("my_repo", index_status={"state": "failed"})
    assert "FAILED" in failed_prompt


class MockStatusAwareLLMClient(BaseLLMClient):
    """Mock LLM client simulating status-aware tool calls."""

    def __init__(self, mode: str = "ready"):
        self.mode = mode
        self.turns = 0
        self.received_system_prompt = ""

    def generate_response(self, messages: list[LLMMessage], tools=None) -> LLMResponse:
        self.turns += 1
        # Capture system prompt
        for m in messages:
            if m.role == "system":
                self.received_system_prompt = m.content

        if self.turns == 1:
            if self.mode == "ready":
                # When ready, agent prefers semantic_search for conceptual question
                return LLMResponse(
                    content="Let me search the vector index for authentication concepts.",
                    tool_calls=[
                        ToolCall(
                            id="call_sem_1",
                            name="semantic_search",
                            arguments={"repo_id": "sample_repo", "query": "how is password hashed?"},
                        )
                    ],
                )
            else:
                # During indexing, agent falls back to grep_search
                return LLMResponse(
                    content="Semantic indexing is still running, falling back to grep_search.",
                    tool_calls=[
                        ToolCall(
                            id="call_grep_1",
                            name="grep_search",
                            arguments={"repo_id": "sample_repo", "pattern": "def hash_password"},
                        )
                    ],
                )

        return LLMResponse(
            content="Password hashing is implemented in `[src/auth.py:18-25]` using pbkdf2_hmac SHA-256.",
            tool_calls=[],
        )


def test_agent_turn_when_index_ready(monkeypatch):
    """Verify agent invokes semantic_search and produces citation when index is ready."""
    mock_hits = [
        {
            "file_path": "src/auth.py",
            "start_line": 18,
            "end_line": 25,
            "symbol_name": "AuthService.hash_password",
            "distance": 0.2,
            "content": "def hash_password(self, password: str): return sha256(password)",
        }
    ]
    mock_vector = MagicMock()
    mock_vector.search_similar.return_value = mock_hits
    monkeypatch.setattr("app.mcp_server.tools.tool_semantic.get_vector_store", lambda: mock_vector)

    mock_state = MagicMock()
    mock_state.get_status.return_value = {"state": "ready", "progress": 100, "files_done": 3, "files_total": 3}
    monkeypatch.setattr("app.agent.agent_loop.get_state_store", lambda: mock_state)
    monkeypatch.setattr("app.mcp_server.tools.tool_semantic.get_state_store", lambda: mock_state)

    client = MockStatusAwareLLMClient(mode="ready")
    result = run_agent_turn(
        repo_id="sample_repo",
        user_query="How does password hashing work?",
        client=client,
    )

    assert result.iterations == 2
    assert any(t["name"] == "semantic_search" for t in result.tools_called)
    assert "[src/auth.py:18-25]" in result.citations
    assert "READY (100%)" in client.received_system_prompt


def test_agent_turn_during_indexing(monkeypatch):
    """Verify agent receives indexing warning in prompt and falls back to grep_search."""
    mock_state = MagicMock()
    mock_state.get_status.return_value = {"state": "indexing", "progress": 30, "files_done": 1, "files_total": 3}
    monkeypatch.setattr("app.agent.agent_loop.get_state_store", lambda: mock_state)

    client = MockStatusAwareLLMClient(mode="indexing")
    result = run_agent_turn(
        repo_id="sample_repo",
        user_query="Where is password hashing defined?",
        client=client,
    )

    assert result.iterations == 2
    assert any(t["name"] == "grep_search" for t in result.tools_called)
    assert "[src/auth.py:18-25]" in result.citations
    assert "INDEXING IN PROGRESS" in client.received_system_prompt
