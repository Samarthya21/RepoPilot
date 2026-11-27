"""Unit tests for persistent ChromaDB vector store and embeddings."""

import pytest
from pathlib import Path

from app.rag.chunker import CodeChunk, generate_chunk_id
from app.rag.embeddings import FastEmbedEngine
from app.rag.vector_store import VectorStore, sanitize_collection_name


def test_sanitize_collection_name():
    """Verify collection name sanitization complies with ChromaDB constraints."""
    assert sanitize_collection_name("octocat_Hello-World") == "repo_octocat_Hello-World"
    assert sanitize_collection_name("a.b.c") == "repo_a_b_c"
    assert sanitize_collection_name("user/repo") == "repo_user_repo"


def test_vector_store_upsert_and_similarity_search(tmp_path):
    """Verify VectorStore embeds, indexes, and returns relevant code hits."""
    persist_dir = tmp_path / "chroma_test"
    engine = FastEmbedEngine()
    store = VectorStore(persist_dir=persist_dir, embedding_engine=engine)

    # Create test chunks
    c1_content = "def calculate_tax(income: float) -> float:\n    return income * 0.2"
    c1 = CodeChunk(
        chunk_id=generate_chunk_id("test_repo", "tax.py", 1, 2, c1_content),
        repo_id="test_repo",
        file_path="tax.py",
        start_line=1,
        end_line=2,
        language="python",
        symbol_name="calculate_tax",
        content=c1_content,
        embedded_text=f"File: tax.py | Symbol: calculate_tax\n{c1_content}",
    )

    c2_content = "def authenticate_user(token: str) -> bool:\n    return token == 'secret'"
    c2 = CodeChunk(
        chunk_id=generate_chunk_id("test_repo", "auth.py", 10, 11, c2_content),
        repo_id="test_repo",
        file_path="auth.py",
        start_line=10,
        end_line=11,
        language="python",
        symbol_name="authenticate_user",
        content=c2_content,
        embedded_text=f"File: auth.py | Symbol: authenticate_user\n{c2_content}",
    )

    upserted = store.upsert_chunks("test_repo", [c1, c2])
    assert upserted == 2
    assert store.count_chunks("test_repo") == 2

    # Idempotent upsert of the same chunks should not increase count
    store.upsert_chunks("test_repo", [c1])
    assert store.count_chunks("test_repo") == 2

    # Semantic search for auth
    hits = store.search_similar("test_repo", "verify credentials and token", top_k=1)
    assert len(hits) == 1
    assert hits[0]["file_path"] == "auth.py"
    assert hits[0]["symbol_name"] == "authenticate_user"
    assert hits[0]["start_line"] == 10

    # Semantic search for tax
    tax_hits = store.search_similar("test_repo", "compute taxation rate", top_k=1)
    assert len(tax_hits) == 1
    assert tax_hits[0]["file_path"] == "tax.py"
    assert tax_hits[0]["symbol_name"] == "calculate_tax"

    # Cleanup
    assert store.delete_collection("test_repo") is True
    assert store.count_chunks("test_repo") == 0
