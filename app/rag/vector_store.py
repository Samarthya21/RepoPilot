"""Persistent embedded vector database engine using ChromaDB."""

import logging
import re
from pathlib import Path
from typing import Any, Optional

import chromadb
from chromadb.config import Settings as ChromaSettings

from app.config import settings
from app.rag.chunker import CodeChunk
from app.rag.embeddings import BaseEmbeddingEngine, get_embedding_engine

logger = logging.getLogger(__name__)


def sanitize_collection_name(repo_id: str) -> str:
    """Format and sanitize a repo_id into a valid ChromaDB collection name.

    Constraints: 3-63 characters, alphanumeric or underscores or hyphens,
    starts and ends with an alphanumeric character.
    """
    clean = re.sub(r"[^a-zA-Z0-9_\-]", "_", repo_id)
    name = f"repo_{clean}"
    if len(name) > 63:
        name = name[:63]
    # Ensure starts and ends with alphanumeric
    name = name.strip("_-")
    if len(name) < 3:
        name = f"coll_{name}".strip("_-")
    return name


class VectorStore:
    """Persistent embedded vector store managing embeddings across repositories."""

    def __init__(
        self,
        persist_dir: Optional[Path] = None,
        embedding_engine: Optional[BaseEmbeddingEngine] = None,
    ):
        self.persist_dir = persist_dir or settings.vector_db_dir
        self.persist_dir.mkdir(parents=True, exist_ok=True)
        self.embedding_engine = embedding_engine or get_embedding_engine()

        # Initialize persistent ChromaDB client
        self._client = chromadb.PersistentClient(
            path=str(self.persist_dir.resolve()),
            settings=ChromaSettings(anonymized_telemetry=False),
        )

    def get_or_create_collection(self, repo_id: str):
        """Retrieve or create a ChromaDB collection for the given repository."""
        coll_name = sanitize_collection_name(repo_id)
        return self._client.get_or_create_collection(
            name=coll_name,
            metadata={"repo_id": repo_id},
        )

    def upsert_chunks(self, repo_id: str, chunks: list[CodeChunk]) -> int:
        """Embed and upsert code chunks into the repository collection.

        Idempotent: Identical chunk IDs replace previous entries without duplicates.
        """
        if not chunks:
            return 0

        collection = self.get_or_create_collection(repo_id)

        # Batch documents for embedding computation
        embedded_texts = [c.embedded_text for c in chunks]
        embeddings = self.embedding_engine.embed_documents(embedded_texts)

        ids = [c.chunk_id for c in chunks]
        documents = [c.content for c in chunks]
        metadatas = [c.to_metadata() for c in chunks]

        # ChromaDB supports batch upsert
        collection.upsert(
            ids=ids,
            embeddings=embeddings,
            documents=documents,
            metadatas=metadatas,
        )

        logger.info("Upserted %d chunks into collection %s", len(chunks), collection.name)
        return len(chunks)

    def search_similar(
        self,
        repo_id: str,
        query: str,
        top_k: int = 5,
        where_filter: Optional[dict[str, Any]] = None,
    ) -> list[dict[str, Any]]:
        """Perform semantic similarity search against indexed repository code chunks."""
        coll_name = sanitize_collection_name(repo_id)
        try:
            collection = self._client.get_collection(name=coll_name)
        except Exception:
            # Collection does not exist yet (indexing not completed)
            return []

        if collection.count() == 0:
            return []

        query_vector = self.embedding_engine.embed_query(query)

        query_kwargs: dict[str, Any] = {
            "query_embeddings": [query_vector],
            "n_results": min(top_k, collection.count()),
            "include": ["documents", "metadatas", "distances"],
        }
        if where_filter:
            query_kwargs["where"] = where_filter

        results = collection.query(**query_kwargs)

        hits: list[dict[str, Any]] = []
        if not results or not results.get("ids") or not results["ids"][0]:
            return hits

        ids = results["ids"][0]
        documents = results["documents"][0] if results.get("documents") else [""] * len(ids)
        metadatas = results["metadatas"][0] if results.get("metadatas") else [{}] * len(ids)
        distances = results["distances"][0] if results.get("distances") else [0.0] * len(ids)

        for chunk_id, doc, meta, dist in zip(ids, documents, metadatas, distances):
            hits.append(
                {
                    "chunk_id": chunk_id,
                    "repo_id": repo_id,
                    "file_path": meta.get("file_path", "unknown"),
                    "start_line": meta.get("start_line", 1),
                    "end_line": meta.get("end_line", 1),
                    "symbol_name": meta.get("symbol_name", ""),
                    "language": meta.get("language", ""),
                    "content": doc,
                    "distance": float(dist),
                }
            )

        return hits

    def delete_collection(self, repo_id: str) -> bool:
        """Delete an entire repository collection (e.g. on reclone or reset)."""
        coll_name = sanitize_collection_name(repo_id)
        try:
            self._client.delete_collection(name=coll_name)
            logger.info("Deleted vector collection %s", coll_name)
            return True
        except Exception as e:
            logger.warning("Could not delete collection %s: %s", coll_name, e)
            return False

    def count_chunks(self, repo_id: str) -> int:
        """Return the count of indexed chunks for a repository."""
        coll_name = sanitize_collection_name(repo_id)
        try:
            collection = self._client.get_collection(name=coll_name)
            return collection.count()
        except Exception:
            return 0


# Global singleton instance
_VECTOR_STORE: Optional[VectorStore] = None


def get_vector_store() -> VectorStore:
    """Retrieve or initialize the active VectorStore singleton."""
    global _VECTOR_STORE
    if _VECTOR_STORE is None:
        _VECTOR_STORE = VectorStore()
    return _VECTOR_STORE
