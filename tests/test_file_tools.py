"""Unit tests for MCP repository tools: get_tree, grep_search, read_file, get_file_outline."""

import pytest
from pathlib import Path
from app.config import settings
from app.mcp_server.tools.tool_tree import get_tree
from app.mcp_server.tools.tool_grep import grep_search
from app.mcp_server.tools.tool_read import read_file
from app.mcp_server.tools.tool_outline import get_file_outline


@pytest.fixture
def repo_env(tmp_path, monkeypatch):
    """Setup a mock repository environment."""
    repos_dir = tmp_path / "repos"
    repo = repos_dir / "test_repo"
    repo.mkdir(parents=True)

    src = repo / "src"
    src.mkdir()

    (repo / "README.md").write_text("# Project Title\n## Overview\n### Details\nSome info.\n")
    (src / "service.py").write_text(
        "class AuthService:\n"
        "    def login(self, username):\n"
        "        pass\n"
        "\n"
        "    def logout(self):\n"
        "        pass\n"
        "\n"
        "def helper_func():\n"
        "    return 42\n"
    )

    # Create file with 80 matches for grep capping test
    lots_of_matches = "\n".join([f"KEYWORD line {i}" for i in range(80)])
    (src / "matches.py").write_text(lots_of_matches)

    monkeypatch.setattr(settings, "repos_dir", repos_dir)
    return repo


def test_get_tree(repo_env):
    """Verify get_tree returns ASCII directory hierarchy."""
    tree = get_tree("test_repo")
    assert "📁 test_repo" in tree
    assert "README.md" in tree
    assert "📁 src" in tree
    assert "service.py" in tree


def test_get_tree_subpath(repo_env):
    """Verify get_tree handles subpath parameter."""
    tree = get_tree("test_repo", subpath="src")
    assert "service.py" in tree
    assert "README.md" not in tree


def test_grep_search(repo_env):
    """Verify grep_search finds exact pattern matches with line numbers."""
    result = grep_search("test_repo", pattern="login")
    assert "src/service.py:2:" in result
    assert "def login" in result


def test_grep_search_capping(repo_env):
    """Verify grep_search caps matches at 50 and appends truncation warning."""
    result = grep_search("test_repo", pattern="KEYWORD", max_results=50)
    lines = [line for line in result.splitlines() if line.startswith("src/matches.py:")]
    assert len(lines) == 50
    assert "[Found 80 matches. Truncated to 50." in result


def test_read_file(repo_env):
    """Verify read_file formats lines with numbers and headers."""
    content = read_file("test_repo", "src/service.py", start_line=1, end_line=3)
    assert "=== File: src/service.py (Lines 1-3 of" in content
    assert "1 | class AuthService:" in content
    assert "2 |     def login(self, username):" in content
    assert "3 |         pass" in content
    assert "[TRUNCATED: Showing lines 1-3 of" in content


def test_read_file_range_clamping(repo_env, monkeypatch):
    """Verify read_file clamps ranges exceeding max_read_lines."""
    monkeypatch.setattr(settings, "max_read_lines", 10)
    content = read_file("test_repo", "src/matches.py", start_line=1, end_line=80)
    assert "Lines 1-10 of 80" in content


def test_read_file_escape_blocked(repo_env):
    """Verify read_file refuses to read outside the repository."""
    result = read_file("test_repo", "../../secrets.txt")
    assert "Path traversal detected" in result or "outside" in result


def test_get_file_outline_python(repo_env):
    """Verify get_file_outline extracts AST classes, methods, and functions."""
    outline = get_file_outline("test_repo", "src/service.py")
    assert "class AuthService" in outline
    assert "def login()" in outline
    assert "def logout()" in outline
    assert "def helper_func()" in outline


def test_get_file_outline_markdown(repo_env):
    """Verify get_file_outline extracts markdown header levels."""
    outline = get_file_outline("test_repo", "README.md")
    assert "# Project Title" in outline
    assert "## Overview" in outline
    assert "### Details" in outline
