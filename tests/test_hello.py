"""Sprint 0 Smoke Test: Hello World & Configuration Verification."""

import pytest
from fastapi.testclient import TestClient
from app.main import app
from app.config import settings


@pytest.fixture
def client():
    """Create a FastAPI TestClient instance."""
    return TestClient(app)


def test_hello_world(client):
    """Verify that root endpoint responds with expected status and payload."""
    response = client.get("/")
    assert response.status_code == 200
    data = response.json()
    assert data["app"] == "RepoChat"
    assert data["status"] == "online"
    assert "version" in data
    assert "config" in data


def test_health_check(client):
    """Verify the health check endpoint returns 200 and healthy status."""
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "healthy"
    assert "env" in data


def test_settings_loaded():
    """Verify that configuration settings load with sensible defaults."""
    assert settings.port == 8000
    assert settings.max_file_size_kb == 200
    assert settings.max_agent_iterations == 8
    assert settings.llm_provider in ["gemini", "groq"]
