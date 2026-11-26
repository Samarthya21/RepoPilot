"""Abstract interface and models for swappable free-tier LLM providers."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class ToolCall:
    """Represents a structured tool invocation requested by the model."""
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class LLMMessage:
    """Represents a message in the conversation history."""
    role: str  # 'system', 'user', 'assistant', or 'tool'
    content: Optional[str] = None
    tool_calls: Optional[list[ToolCall]] = None
    tool_call_id: Optional[str] = None
    name: Optional[str] = None
    raw_parts: Optional[list[Any]] = None


@dataclass
class LLMResponse:
    """Structured response from the LLM provider."""
    content: Optional[str] = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw_parts: Optional[list[Any]] = None


class BaseLLMClient(ABC):
    """Abstract base class for LLM providers (e.g. Gemini, Groq)."""

    @abstractmethod
    def generate_response(
        self,
        messages: list[LLMMessage],
        tools: Optional[list[dict[str, Any]]] = None,
    ) -> LLMResponse:
        """Send messages and available tools to the LLM and return its response."""
        pass
