"""Unit tests for the centralized file filtering engine (should_index)."""

import pytest
from pathlib import Path
from app.config import settings
from app.core.file_filter import should_index, is_binary_file, clear_gitignore_cache


@pytest.fixture
def test_repo(tmp_path):
    """Fixture creating a temporary repository structure."""
    repo = tmp_path / "filter_repo"
    repo.mkdir()

    # Create directories
    (repo / ".git").mkdir()
    (repo / "node_modules").mkdir()
    (repo / "src").mkdir()
    (repo / "__pycache__").mkdir()

    # Create gitignore
    (repo / ".gitignore").write_text("ignored_file.py\n*.tmp\n")

    clear_gitignore_cache(repo)
    return repo


def test_ignored_directories(test_repo):
    """Verify files inside denylisted directories are rejected."""
    git_file = test_repo / ".git" / "config"
    git_file.write_text("dummy")
    assert should_index(git_file, test_repo) is False

    node_file = test_repo / "node_modules" / "package.json"
    node_file.write_text("{}")
    assert should_index(node_file, test_repo) is False

    cache_file = test_repo / "__pycache__" / "main.cpython-311.pyc"
    cache_file.write_bytes(b"\x00\x01\x02")
    assert should_index(cache_file, test_repo) is False


def test_allowed_extensions(test_repo):
    """Verify allowed extensions pass and disallowed extensions fail."""
    valid_py = test_repo / "src" / "app.py"
    valid_py.write_text("print(1)")
    assert should_index(valid_py, test_repo) is True

    valid_md = test_repo / "README.md"
    valid_md.write_text("# Readme")
    assert should_index(valid_md, test_repo) is True

    disallowed_bin = test_repo / "src" / "app.exe"
    disallowed_bin.write_bytes(b"MZ\x90\x00")
    assert should_index(disallowed_bin, test_repo) is False


def test_excluded_filenames(test_repo):
    """Verify lockfiles and minified files are excluded."""
    lockfile = test_repo / "package-lock.json"
    lockfile.write_text("{}")
    assert should_index(lockfile, test_repo) is False

    minified = test_repo / "src" / "bundle.min.js"
    minified.write_text("function a(){}")
    assert should_index(minified, test_repo) is False


def test_file_size_cap(test_repo, monkeypatch):
    """Verify files exceeding the maximum size limit are rejected."""
    monkeypatch.setattr(settings, "max_file_size_kb", 5)  # 5 KB cap for test

    small_file = test_repo / "src" / "small.py"
    small_file.write_text("a" * 1024)  # 1 KB
    assert should_index(small_file, test_repo) is True

    large_file = test_repo / "src" / "large.py"
    large_file.write_text("a" * (10 * 1024))  # 10 KB
    assert should_index(large_file, test_repo) is False


def test_binary_detection(test_repo):
    """Verify binary files containing null bytes are detected and rejected."""
    binary_file = test_repo / "src" / "data.dat"
    binary_file.write_bytes(b"hello\x00world")
    assert is_binary_file(binary_file) is True

    text_file = test_repo / "src" / "data.py"
    text_file.write_text("hello world")
    assert is_binary_file(text_file) is False


def test_gitignore_matching(test_repo):
    """Verify .gitignore rules are respected by should_index."""
    ignored = test_repo / "ignored_file.py"
    ignored.write_text("x = 1")
    assert should_index(ignored, test_repo) is False

    tmp_file = test_repo / "src" / "test.tmp"
    tmp_file.write_text("temp data")
    assert should_index(tmp_file, test_repo) is False


def test_extensionless_allowed_filenames(test_repo):
    """Verify standard files without extension like README, LICENSE, Dockerfile are indexed."""
    readme_no_ext = test_repo / "README"
    readme_no_ext.write_text("Hello World!")
    assert should_index(readme_no_ext, test_repo) is True

    license_file = test_repo / "LICENSE"
    license_file.write_text("MIT License")
    assert should_index(license_file, test_repo) is True

    dockerfile = test_repo / "Dockerfile"
    dockerfile.write_text("FROM alpine:latest")
    assert should_index(dockerfile, test_repo) is True

    # An unknown extensionless binary file or random word shouldn't pass
    unknown = test_repo / "random_unknown_file"
    unknown.write_text("random")
    assert should_index(unknown, test_repo) is False
