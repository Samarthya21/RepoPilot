"""Unit tests for the ReAct agent reasoning loop, citations, and prompt-injection safety."""

import pytest
from pathlib import Path
from app.config import settings
from app.agent.llm_interface import BaseLLMClient, LLMMessage, LLMResponse, ToolCall
from app.agent.agent_loop import run_agent_turn, extract_citations


class MockReActLLMClient(BaseLLMClient):
    """Mock LLM client simulating multi-step tool calls and citation generation."""

    def __init__(self):
        self.call_count = 0

    def generate_response(self, messages: list[LLMMessage], tools=None) -> LLMResponse:
        self.call_count += 1
        if self.call_count == 1:
            # Turn 1: request read_file tool
            return LLMResponse(
                content="I need to inspect the authentication service code.",
                tool_calls=[
                    ToolCall(
                        id="call_read_1",
                        name="read_file",
                        arguments={"file_path": "src/auth.py", "start_line": 1, "end_line": 20},
                    )
                ],
            )
        # Turn 2: synthesize final answer with citation
        return LLMResponse(
            content="AuthService provides password hashing in `[src/auth.py:15-20]` using PBKDF2.",
            tool_calls=[],
        )


def test_extract_citations():
    """Verify regex extraction of bracketed file:line citations."""
    text = (
        "See `[src/auth.py:15-20]` and also refer to `[README.md:5]` or `[app/main.py:102-140]`."
    )
    citations = extract_citations(text)
    assert citations == ["[src/auth.py:15-20]", "[README.md:5]", "[app/main.py:102-140]"]


def test_agent_loop_execution(tmp_path, monkeypatch):
    """Verify the ReAct loop executes tools, records citations, and completes properly."""
    repos_dir = tmp_path / "repos"
    repo = repos_dir / "sample_mock"
    repo.mkdir(parents=True)
    src = repo / "src"
    src.mkdir()
    (src / "auth.py").write_text("class AuthService:\n    def hash_password():\n        pass\n")

    monkeypatch.setattr(settings, "repos_dir", repos_dir)

    tools_logged = []

    def on_tool(name, args):
        tools_logged.append((name, args))

    mock_client = MockReActLLMClient()
    result = run_agent_turn(
        repo_id="sample_mock",
        user_query="How does password hashing work?",
        on_tool_call=on_tool,
        client=mock_client,
    )

    assert result.iterations == 2
    assert len(result.tools_called) == 1
    assert result.tools_called[0]["name"] == "read_file"
    assert len(tools_logged) == 1
    assert result.citations == ["[src/auth.py:15-20]"]
    assert "AuthService provides password hashing" in result.answer


def test_agent_loop_max_iterations_ceiling(tmp_path, monkeypatch):
    """Verify agent loop terminates and forces synthesis when reaching max iterations."""
    repos_dir = tmp_path / "repos"
    repo = repos_dir / "loop_repo"
    repo.mkdir(parents=True)
    (repo / "dummy.txt").write_text("dummy")

    monkeypatch.setattr(settings, "repos_dir", repos_dir)
    monkeypatch.setattr(settings, "max_agent_iterations", 3)

    class InfiniteToolCallingClient(BaseLLMClient):
        def generate_response(self, messages: list[LLMMessage], tools=None) -> LLMResponse:
            if tools is None:
                # Forced final synthesis call
                return LLMResponse(content="Synthesized final answer after limit reached.")
            return LLMResponse(
                content="Keep searching...",
                tool_calls=[ToolCall(id="c", name="get_tree", arguments={})],
            )

    client = InfiniteToolCallingClient()
    result = run_agent_turn(repo_id="loop_repo", user_query="Never ends", client=client)

    assert result.iterations == 3
    assert result.answer == "Synthesized final answer after limit reached."
