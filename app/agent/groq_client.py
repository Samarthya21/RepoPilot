"""Groq API client alternative supporting fast open-weight models."""

import json
import logging
from typing import Any, Optional
from groq import Groq
from tenacity import retry, stop_after_attempt, wait_random_exponential, retry_if_exception

from app.config import settings
from app.agent.llm_interface import BaseLLMClient, LLMMessage, LLMResponse, ToolCall
from app.core.exceptions import LLMProviderError, RateLimitExceededError

logger = logging.getLogger(__name__)


def _is_groq_rate_limit(exception: BaseException) -> bool:
    """Detect Groq HTTP 429 or temporary overload errors for exponential backoff."""
    if isinstance(exception, RateLimitExceededError):
        return True
    status_code = getattr(exception, "status_code", None)
    err_str = str(exception).lower()
    return status_code in (429, 503) or "rate limit" in err_str or "429" in err_str


class GroqClient(BaseLLMClient):
    """Groq API client supporting fast inference with function calling."""

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        self.api_key = api_key or settings.groq_api_key
        if not self.api_key or self.api_key == "your_groq_api_key_here":
            raise LLMProviderError(
                "Groq API key is not configured. Please set GROQ_API_KEY in your .env file "
                "(get a free key at https://console.groq.com/)."
            )
        self.model_name = model or settings.groq_model
        self.client = Groq(api_key=self.api_key)

    @retry(
        wait=wait_random_exponential(multiplier=1.5, min=2, max=30),
        stop=stop_after_attempt(5),
        retry=retry_if_exception(_is_groq_rate_limit),
        reraise=True,
    )
    def generate_response(
        self,
        messages: list[LLMMessage],
        tools: Optional[list[dict[str, Any]]] = None,
    ) -> LLMResponse:
        """Execute a conversation turn with Groq."""
        groq_messages: list[dict[str, Any]] = []

        for msg in messages:
            if msg.role == "tool":
                groq_messages.append(
                    {
                        "role": "tool",
                        "content": msg.content or "",
                        "tool_call_id": msg.tool_call_id or "call_unknown",
                    }
                )
            elif msg.role == "assistant" and msg.tool_calls:
                groq_messages.append(
                    {
                        "role": "assistant",
                        "content": msg.content or "",
                        "tool_calls": [
                            {
                                "id": tc.id,
                                "type": "function",
                                "function": {
                                    "name": tc.name,
                                    "arguments": json.dumps(tc.arguments),
                                },
                            }
                            for tc in msg.tool_calls
                        ],
                    }
                )
            else:
                groq_messages.append(
                    {
                        "role": msg.role,
                        "content": msg.content or "",
                    }
                )

        groq_tools = None
        if tools:
            groq_tools = [
                {
                    "type": "function",
                    "function": {
                        "name": t["name"],
                        "description": t["description"],
                        "parameters": t.get("parameters", {}),
                    },
                }
                for t in tools
            ]

        try:
            response = self.client.chat.completions.create(
                model=self.model_name,
                messages=groq_messages,
                tools=groq_tools,
            )
        except Exception as e:
            if _is_groq_rate_limit(e):
                logger.warning("Groq rate limit hit (%s). Retrying...", e)
                raise RateLimitExceededError(f"Groq free-tier rate limit reached: {e}") from e
            raise LLMProviderError(f"Groq API error: {e}") from e

        choice = response.choices[0]
        msg = choice.message

        tool_calls: list[ToolCall] = []
        if msg.tool_calls:
            for tc in msg.tool_calls:
                try:
                    args = json.loads(tc.function.arguments)
                except Exception:
                    args = {}
                tool_calls.append(
                    ToolCall(
                        id=tc.id,
                        name=tc.function.name,
                        arguments=args,
                    )
                )

        return LLMResponse(content=msg.content, tool_calls=tool_calls)
