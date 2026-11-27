"""Local, zero-cost embedding engine powered by FastEmbed (CPU)."""

import logging
from abc import ABC, abstractmethod
from typing import Optional

from app.config import settings

logger = logging.getLogger(__name__)


class BaseEmbeddingEngine(ABC):
    """Abstract interface for swappable embedding providers."""

    @abstractmethod
    def embed_documents(self, texts: list[str], batch_size: int = 32) -> list[list[float]]:
        """Generate vector embeddings for a list of document strings."""
        pass

    @abstractmethod
    def embed_query(self, query: str) -> list[float]:
        """Generate a single vector embedding for a search query string."""
        pass

    @property
    @abstractmethod
    def dimension(self) -> int:
        """The dimensionality of the produced embedding vectors."""
        pass


class FastEmbedEngine(BaseEmbeddingEngine):
    """Local, lightweight ONNX-based embedding engine using FastEmbed.

    Runs 100% on laptop CPU with zero cloud dependencies and zero API costs.
    Default model: BAAI/bge-small-en-v1.5 (384 dimensions).
    """

    def __init__(self, model_name: Optional[str] = None):
        self.model_name = model_name or settings.embedding_model
        self._model = None
        self._dimension = 384  # Standard for bge-small-en-v1.5

    def _get_model(self):
        """Lazy load the FastEmbed model to keep startup fast."""
        if self._model is None:
            from fastembed import TextEmbedding

            logger.info("Initializing FastEmbed model: %s", self.model_name)
            self._model = TextEmbedding(model_name=self.model_name)
        return self._model

    def embed_documents(self, texts: list[str], batch_size: int = 32) -> list[list[float]]:
        """Compute embeddings for a collection of text chunks."""
        if not texts:
            return []

        model = self._get_model()
        # FastEmbed model.embed returns a generator of numpy arrays
        embeddings_gen = model.embed(texts, batch_size=batch_size)
        results = [vec.tolist() for vec in embeddings_gen]
        if results and self._dimension != len(results[0]):
            self._dimension = len(results[0])
        return results

    def embed_query(self, query: str) -> list[float]:
        """Compute an embedding for a single query."""
        if not query or not query.strip():
            return [0.0] * self._dimension

        results = self.embed_documents([query])
        return results[0] if results else [0.0] * self._dimension

    @property
    def dimension(self) -> int:
        return self._dimension


# Singleton engine instance
_EMBEDDING_ENGINE: Optional[BaseEmbeddingEngine] = None


def get_embedding_engine() -> BaseEmbeddingEngine:
    """Retrieve or initialize the active embedding engine singleton."""
    global _EMBEDDING_ENGINE
    if _EMBEDDING_ENGINE is None:
        _EMBEDDING_ENGINE = FastEmbedEngine()
    return _EMBEDDING_ENGINE
