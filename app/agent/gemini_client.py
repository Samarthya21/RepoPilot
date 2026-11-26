"""Google Gemini API client using official google-genai SDK with exponential backoff."""

import logging
from typing import Any, Optional
from google import genai
from google.genai import types, errors
from tenacity import retry, stop_after_attempt, wait_random_exponential, retry_if_exception

from app.config import settings
from app.agent.llm_interface import BaseLLMClient, LLMMessage, LLMResponse, ToolCall
from app.core.exceptions import LLMProviderError, RateLimitExceededError

logger = logging.getLogger(__name__)


def is_rate_limit_error(exception: BaseException) -> bool:
    """Detect if an exception is an HTTP 429 Rate Limit, 503 Unavailable, or temporary server spike."""
    if isinstance(exception, RateLimitExceededError):
        return True
    if isinstance(exception, (errors.ClientError, errors.APIError, errors.ServerError)):
        code = getattr(exception, "code", None)
        err_str = str(exception).upper()
        if code in (429, 503) or "RESOURCE_EXHAUSTED" in err_str or "UNAVAILABLE" in err_str:
            return True
    return False


class GeminiClient(BaseLLMClient):
    """Google Gemini client with function calling and rate-limit backoff."""

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        self.api_key = api_key or settings.gemini_api_key
        if not self.api_key or self.api_key == "your_gemini_api_key_here":
            raise LLMProviderError(
                "Gemini API key is not configured. Please set GEMINI_API_KEY in your .env file "
                "(get a free key at https://aistudio.google.com/)."
            )
        self.model_name = model or settings.gemini_model
        self.client = genai.Client(api_key=self.api_key)

    @retry(
        wait=wait_random_exponential(multiplier=1.5, min=2, max=30),
        stop=stop_after_attempt(5),
        retry=retry_if_exception(is_rate_limit_error),
        reraise=True,
    )
    def _call_generate_content(
        self,
        contents: list[Any],
        config: types.GenerateContentConfig,
    ):
        """Invoke Gemini API with automatic exponential backoff on 429 rate limits."""
        try:
            return self.client.models.generate_content(
                model=self.model_name,
                contents=contents,
                config=config,
            )
        except (errors.ClientError, errors.ServerError, errors.APIError) as e:
            if is_rate_limit_error(e):
                logger.warning("Gemini rate limit / high demand hit (%s). Retrying...", e)
                raise RateLimitExceededError(f"Gemini temporary overload / rate limit: {e}") from e
            raise LLMProviderError(f"Gemini API error: {e}") from e
        except Exception as e:
            if is_rate_limit_error(e):
                raise
            raise LLMProviderError(f"Gemini unexpected error: {e}") from e

    def generate_response(
        self,
        messages: list[LLMMessage],
        tools: Optional[list[dict[str, Any]]] = None,
    ) -> LLMResponse:
        """Execute a conversation turn with Gemini, formatting tools and history."""
        contents: list[types.Content] = []
        system_instruction: Optional[str] = None

        # Build contents and extract system prompt
        for msg in messages:
            if msg.role == "system":
                system_instruction = msg.content
                continue

            if msg.role == "user":
                contents.append(
                    types.Content(
                        role="user",
                        parts=[types.Part.from_text(text=msg.content or "")],
                    )
                )
            elif msg.role == "assistant":
                if msg.raw_parts:
                    contents.append(types.Content(role="model", parts=msg.raw_parts))
                else:
                    parts: list[types.Part] = []
                    if msg.content:
                        parts.append(types.Part.from_text(text=msg.content))
                    if msg.tool_calls:
                        for tc in msg.tool_calls:
                            parts.append(
                                types.Part.from_function_call(
                                    name=tc.name,
                                    args=tc.arguments,
                                )
                            )
                    if parts:
                        contents.append(types.Content(role="model", parts=parts))

            elif msg.role == "tool":
                # Function response for tool execution result
                tool_part = types.Part.from_function_response(
                    name=msg.name or "unknown_tool",
                    response={"result": msg.content or ""},
                )
                contents.append(types.Content(role="user", parts=[tool_part]))

        # Format tool function declarations
        function_declarations = []
        if tools:
            for tool_def in tools:
                function_declarations.append(
                    types.FunctionDeclaration(
                        name=tool_def["name"],
                        description=tool_def["description"],
                        parameters=tool_def.get("parameters"),
                    )
                )

        config_kwargs: dict[str, Any] = {}
        if system_instruction:
            config_kwargs["system_instruction"] = system_instruction
        if function_declarations:
            config_kwargs["tools"] = [types.Tool(function_declarations=function_declarations)]

        config = types.GenerateContentConfig(**config_kwargs)

        response = self._call_generate_content(contents=contents, config=config)

        # Parse response into LLMResponse, preserving raw parts (thought_signature)
        tool_calls: list[ToolCall] = []
        raw_parts = []
        if response.candidates and response.candidates[0].content and response.candidates[0].content.parts:
            raw_parts = response.candidates[0].content.parts

        if response.function_calls:
            for idx, fc in enumerate(response.function_calls):
                tool_calls.append(
                    ToolCall(
                        id=f"call_{fc.name}_{idx}",
                        name=fc.name,
                        arguments=dict(fc.args) if fc.args else {},
                    )
                )

        return LLMResponse(content=response.text, tool_calls=tool_calls, raw_parts=raw_parts)
