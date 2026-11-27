"""Unit tests for AST and fallback code chunking engine."""

import pytest
from pathlib import Path

from app.rag.chunker import (
    CodeChunk,
    chunk_file,
    chunk_markdown,
    chunk_recursive_lines,
    chunk_with_treesitter,
    generate_chunk_id,
)


def test_deterministic_chunk_id():
    """Verify identical chunk inputs produce identical deterministic IDs."""
    id1 = generate_chunk_id("repo1", "src/auth.py", 10, 25, "def login(): pass")
    id2 = generate_chunk_id("repo1", "src/auth.py", 10, 25, "def login(): pass")
    id3 = generate_chunk_id("repo1", "src/auth.py", 10, 26, "def login(): pass")
    id4 = generate_chunk_id("repo1", "src/auth.py", 10, 25, "def logout(): pass")

    assert id1 == id2
    assert len(id1) == 24
    assert id1 != id3
    assert id1 != id4


def test_treesitter_python_classes_and_methods(tmp_path):
    """Verify AST extracts classes and nested methods with hierarchical symbols."""
    code = """import os

class DatabaseManager:
    def __init__(self, uri: str):
        self.uri = uri

    def connect(self):
        return True

def standalone_helper():
    return 42
"""
    repo = tmp_path / "repo"
    repo.mkdir()
    file_p = repo / "db.py"
    file_p.write_text(code)

    chunks = chunk_file(file_p, repo, "repo")
    symbols = [c.symbol_name for c in chunks]

    assert "DatabaseManager.__init__" in symbols
    assert "DatabaseManager.connect" in symbols
    assert "standalone_helper" in symbols

    # Check line numbers
    helper_chunk = next(c for c in chunks if c.symbol_name == "standalone_helper")
    assert helper_chunk.start_line == 10
    assert helper_chunk.end_line == 11
    assert "def standalone_helper" in helper_chunk.content
    assert helper_chunk.embedded_text.startswith("File: db.py | Symbol: standalone_helper")


def test_chunk_markdown_headers():
    """Verify markdown chunking splits on header boundaries with header symbols."""
    md_content = """# Main Title
Welcome to the project.

## Installation
Run pip install.

### Configuration
Set environment variables.

## Usage
Import and call.
"""
    chunks = chunk_markdown(md_content, "test_repo", "README.md")
    assert len(chunks) == 4
    headers = [c.symbol_name for c in chunks]
    assert "# Main Title" in headers
    assert "## Installation" in headers
    assert "### Configuration" in headers
    assert "## Usage" in headers

    install_chunk = next(c for c in chunks if c.symbol_name == "## Installation")
    assert "Run pip install." in install_chunk.content


def test_large_chunk_recursive_splitting():
    """Verify chunks exceeding max_chunk_chars are split with overlap."""
    long_content = "\n".join([f"line_{i} = {i} * 100" for i in range(100)])
    chunks = chunk_recursive_lines(
        long_content,
        "test_repo",
        "long.py",
        language="python",
        max_chunk_chars=500,
        overlap_lines=3,
    )
    assert len(chunks) > 1
    # Check parts nomenclature
    assert "part 1" in chunks[0].symbol_name
    assert "part 2" in chunks[1].symbol_name


def test_chunk_empty_file(tmp_path):
    """Verify empty or whitespace-only files yield zero chunks."""
    repo = tmp_path / "repo"
    repo.mkdir()
    empty_f = repo / "empty.py"
    empty_f.write_text("   \n\n  ")

    chunks = chunk_file(empty_f, repo, "repo")
    assert chunks == []
