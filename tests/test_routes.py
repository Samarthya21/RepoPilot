"""Integration tests for FastAPI endpoints: /repos, /repos/{id}, and /chat SSE."""

import pytest
from fastapi.testclient import TestClient
from pathlib import Path
from unittest.mock import MagicMock, patch

from app.main import app
from app.config import settings
from app.agent.llm_interface import BaseLLMClient, LLMMessage, LLMResponse, ToolCall


class MockFastAPIChatLLMClient(BaseLLMClient):
    """Mock LLM client for testing chat streaming without calling live external APIs."""

    def __init__(self):
        self.turn = 0

    def generate_response(self, messages: list[LLMMessage], tools=None) -> LLMResponse:
        self.turn += 1
        if self.turn == 1:
            return LLMResponse(
                content="Inspecting README.",
                tool_calls=[
                    ToolCall(
                        id="call_read_1",
                        name="read_file",
                        arguments={"file_path": "README.md", "start_line": 1, "end_line": 10},
                    )
                ],
            )
        return LLMResponse(
            content="SampleAuth project provides authentication in `[src/auth.py:10-25]`.",
            tool_calls=[],
        )


@pytest.fixture
def test_client(tmp_path, monkeypatch):
    """FastAPI TestClient with configured temporary repos directory."""
    repos_dir = tmp_path / "repos"
    repos_dir.mkdir(parents=True, exist_ok=True)
    sample = repos_dir / "sample_repo"
    sample.mkdir()
    (sample / "README.md").write_text("# Sample Auth\nDescription here.")
    src = sample / "src"
    src.mkdir()
    (src / "auth.py").write_text("class AuthService:\n    pass\n")

    monkeypatch.setattr(settings, "repos_dir", repos_dir)
    return TestClient(app)


def test_post_repos_invalid_url(test_client):
    """Verify POST /repos with malformed URL returns HTTP 400."""
    response = test_client.post("/repos", json={"url": "http://insecure.com/repo"})
    assert response.status_code == 400
    assert "Only public GitHub HTTPS repositories are allowed" in response.json()["detail"]


def test_post_repos_valid_clone(test_client):
    """Verify POST /repos with valid GitHub URL returns 200 and unlocks chat."""
    def mock_clone(cmd, **kwargs):
        target_dir = Path(cmd[-1])
        target_dir.mkdir(parents=True, exist_ok=True)
        (target_dir / "README.md").write_text("# Hello World")
        mock_res = MagicMock()
        mock_res.returncode = 0
        mock_res.stdout = "sha123\n"
        return mock_res

    with patch("subprocess.run", side_effect=mock_clone):
        response = test_client.post(
            "/repos",
            json={"url": "https://github.com/octocat/Hello-World"},
        )
    assert response.status_code == 200
    data = response.json()
    assert data["repo_id"] == "octocat_Hello-World"
    assert data["status"] == "ready"
    assert "unlocked" in data["message"].lower() or "ready" in data["message"].lower()


def test_get_repositories(test_client):
    """Verify GET /repos returns list of loaded repositories."""
    response = test_client.get("/repos")
    assert response.status_code == 200
    repos = response.json()
    assert any(r["repo_id"] == "sample_repo" for r in repos)


def test_get_repository_by_id(test_client):
    """Verify GET /repos/{repo_id} returns repository details."""
    response = test_client.get("/repos/sample_repo")
    assert response.status_code == 200
    data = response.json()
    assert data["repo_id"] == "sample_repo"
    assert data["status"] == "ready"


def test_get_repository_not_found(test_client):
    """Verify GET /repos/{nonexistent} returns HTTP 404."""
    response = test_client.get("/repos/unknown_repo")
    assert response.status_code == 404


def test_post_chat_sse_streaming(test_client, monkeypatch):
    """Verify POST /chat streams SSE events (tool_call, answer)."""
    from app.agent import agent_loop

    mock_llm = MockFastAPIChatLLMClient()
    monkeypatch.setattr(agent_loop, "get_llm_client", lambda: mock_llm)

    response = test_client.post(
        "/chat",
        json={
            "repo_id": "sample_repo",
            "message": "What is this repo about?",
        },
    )

    assert response.status_code == 200
    assert "text/event-stream" in response.headers["content-type"]

    content = response.text
    assert "event: tool_call" in content
    assert "event: answer" in content
    assert "read_file" in content
    assert "SampleAuth project provides authentication" in content
    assert "[src/auth.py:10-25]" in content
