"""Unit tests for path traversal, sandboxing, and security boundary protections."""

import os
import sys
import pytest
from pathlib import Path
from app.config import settings
from app.core.exceptions import InvalidRepoIdError, PathEscapeError
from app.core.security import safe_resolve, validate_repo_id


def test_validate_repo_id_valid():
    """Verify valid repository IDs are accepted."""
    assert validate_repo_id("sample_repo") == "sample_repo"
    assert validate_repo_id("user_repo-123.test") == "user_repo-123.test"


@pytest.mark.parametrize(
    "invalid_id",
    [
        "../escape",
        "..\\escape",
        "repo/sub",
        "repo\\sub",
        "repo\0id",
        "",
        "   ",
        "repo name with spaces",
    ],
)
def test_validate_repo_id_invalid(invalid_id):
    """Verify invalid repository IDs raise InvalidRepoIdError."""
    with pytest.raises(InvalidRepoIdError):
        validate_repo_id(invalid_id)


def test_safe_resolve_valid(tmp_path, monkeypatch):
    """Verify standard relative paths resolve within repository root."""
    repos_dir = tmp_path / "repos"
    repo_root = repos_dir / "my_repo"
    repo_root.mkdir(parents=True)
    test_file = repo_root / "src" / "main.py"
    test_file.parent.mkdir()
    test_file.write_text("print('hello')")

    monkeypatch.setattr(settings, "repos_dir", repos_dir)

    resolved = safe_resolve("my_repo", "src/main.py")
    assert resolved == test_file.resolve()
    assert resolved.is_relative_to(repo_root.resolve())


@pytest.mark.parametrize(
    "escape_path",
    [
        "../outside.txt",
        "../../etc/passwd",
        "..\\..\\Windows\\System32",
        "src/../../outside.txt",
        "/etc/shadow",
        "C:\\Windows\\win.ini",
        "file.py\0hidden.txt",
    ],
)
def test_safe_resolve_path_escapes(tmp_path, monkeypatch, escape_path):
    """Verify path traversal attacks raise PathEscapeError."""
    repos_dir = tmp_path / "repos"
    repo_root = repos_dir / "my_repo"
    repo_root.mkdir(parents=True)

    monkeypatch.setattr(settings, "repos_dir", repos_dir)

    with pytest.raises(PathEscapeError):
        safe_resolve("my_repo", escape_path)


def test_safe_resolve_symlink_escape(tmp_path, monkeypatch):
    """Verify symlinks pointing outside the repository boundary are blocked."""
    repos_dir = tmp_path / "repos"
    repo_root = repos_dir / "my_repo"
    repo_root.mkdir(parents=True)

    # Outside secret file
    secret_dir = tmp_path / "secrets"
    secret_dir.mkdir()
    secret_file = secret_dir / "passwords.txt"
    secret_file.write_text("super_secret")

    # Create symlink inside repo pointing outside
    symlink_file = repo_root / "leak_link.txt"
    try:
        symlink_file.symlink_to(secret_file)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation not permitted in this test environment.")

    monkeypatch.setattr(settings, "repos_dir", repos_dir)

    with pytest.raises(PathEscapeError):
        safe_resolve("my_repo", "leak_link.txt")
