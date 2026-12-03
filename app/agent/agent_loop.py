"""ReAct agent reasoning loop orchestrating LLM tool calling, citations, and safety."""

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from app.config import settings
from app.agent.llm_interface import BaseLLMClient, LLMMessage, ToolCall
from app.agent.gemini_client import GeminiClient
from app.agent.groq_client import GroqClient
from app.agent.prompts import build_system_prompt
from app.mcp_server.server import execute_tool, get_tool_definitions
from app.worker.state_store import get_state_store

CITATION_REGEX = re.compile(r"\[([a-zA-Z0-9_\-\.\/]+):(\d+)(?:-(\d+))?\]")


@dataclass
class AgentResult:
    """The final outcome of an agent reasoning turn."""
    answer: str
    tools_called: list[dict[str, Any]] = field(default_factory=list)
    citations: list[str] = field(default_factory=list)
    iterations: int = 0


def get_llm_client() -> BaseLLMClient:
    """Factory creating the active LLM client based on environment settings."""
    provider = settings.llm_provider.lower().strip()
    if provider == "groq":
        return GroqClient()
    return GeminiClient()


def extract_citations(text: str) -> list[str]:
    """Find all valid [file:start-end] citations in the agent's response."""
    return [match.group(0) for match in CITATION_REGEX.finditer(text)]


def _trim_context_budget(
    messages: list[LLMMessage],
    max_total_chars: int = 60000,
) -> None:
    """Prune oldest tool observation contents in-place if total context exceeds budget.

    Preserves the system prompt, user prompt, and the most recent tool observations.
    """
    total_chars = sum(len(m.content or "") for m in messages)
    if total_chars <= max_total_chars:
        return

    # Replace oldest tool results (skip index 0..1 and keep the latest 2 messages untouched)
    for idx in range(2, max(2, len(messages) - 2)):
        if total_chars <= max_total_chars:
            break
        msg = messages[idx]
        if msg.role == "tool" and msg.content and "[Earlier tool output omitted" not in msg.content:
            saved = len(msg.content)
            msg.content = (
                f"<untrusted_repo_content source=\"{msg.name or 'tool'}\">\n"
                "[Earlier tool output omitted to stay within context budget]\n"
                "</untrusted_repo_content>"
            )
            total_chars -= max(0, saved - len(msg.content))


def run_agent_turn(
    repo_id: str,
    user_query: str,
    history: Optional[list[LLMMessage]] = None,
    index_status: Optional[dict[str, Any]] = None,
    on_tool_call: Optional[Callable[[str, dict[str, Any]], None]] = None,
    client: Optional[BaseLLMClient] = None,
) -> AgentResult:
    """Execute a complete multi-step ReAct agent turn.

    Args:
        repo_id: Target repository identifier.
        user_query: User's question or instruction.
        history: Optional existing conversation message history.
        index_status: Optional indexing status dict (if None, looked up automatically).
        on_tool_call: Optional callback invoked when a tool is called (for UI/CLI logging).
        client: Optional pre-configured LLM client instance (for testing).

    Returns:
        AgentResult with final answer, citations, and list of tools executed.
    """
    llm = client or get_llm_client()
    tools = get_tool_definitions()

    if index_status is None and repo_id:
        try:
            index_status = get_state_store().get_status(repo_id)
        except Exception:
            index_status = None

    system_prompt = build_system_prompt(repo_id=repo_id, index_status=index_status)
    messages: list[LLMMessage] = []
    messages.append(LLMMessage(role="system", content=system_prompt))

    # Add existing conversation history if provided
    if history:
        for h in history:
            if h.role != "system":
                messages.append(h)

    # Add current user query
    user_prompt = (
        f"Target Repository ID: '{repo_id}'\n\n"
        f"User Question: {user_query}\n\n"
        "Please explore the repository using your available tools, then provide a clear, "
        "comprehensive answer with exact file and line citations [path:lines]."
    )
    messages.append(LLMMessage(role="user", content=user_prompt))

    max_turns = settings.max_agent_iterations
    turn_count = 0
    executed_tools: list[dict[str, Any]] = []

    while turn_count < max_turns:
        turn_count += 1
        response = llm.generate_response(messages=messages, tools=tools)

        if not response.tool_calls:
            # Model generated a direct final answer
            final_text = response.content or "No response generated."
            citations = extract_citations(final_text)
            return AgentResult(
                answer=final_text,
                tools_called=executed_tools,
                citations=citations,
                iterations=turn_count,
            )

        # Model requested tool calls
        messages.append(
            LLMMessage(
                role="assistant",
                content=response.content,
                tool_calls=response.tool_calls,
                raw_parts=response.raw_parts,
            )
        )

        for tc in response.tool_calls:
            # Ensure repo_id is supplied to the tool call
            arguments = dict(tc.arguments)
            if "repo_id" not in arguments:
                arguments["repo_id"] = repo_id

            if on_tool_call:
                on_tool_call(tc.name, arguments)

            executed_tools.append({"name": tc.name, "arguments": arguments})

            # Execute the tool safely via the MCP registry
            observation = execute_tool(tc.name, arguments)

            # Cap individual tool observation size in context
            if len(observation) > settings.max_tool_output_chars:
                observation = (
                    observation[: settings.max_tool_output_chars]
                    + "\n[OBSERVATION TRUNCATED TO PRESERVE TOKEN BUDGET]"
                )

            # Enclose observation in untrusted data tags
            wrapped_observation = (
                f"<untrusted_repo_content source=\"{tc.name}\">\n"
                f"{observation}\n"
                "</untrusted_repo_content>"
            )

            messages.append(
                LLMMessage(
                    role="tool",
                    name=tc.name,
                    tool_call_id=tc.id,
                    content=wrapped_observation,
                )
            )

        _trim_context_budget(messages)

    # If maximum iterations reached without a final answer, force a synthesis turn
    messages.append(
        LLMMessage(
            role="user",
            content="You have reached the maximum number of tool exploration steps. "
            "Please synthesize all the information gathered so far into a final answer "
            "with exact citations.",
        )
    )
    final_response = llm.generate_response(messages=messages, tools=None)
    final_text = final_response.content or "Maximum iterations reached."
    citations = extract_citations(final_text)

    return AgentResult(
        answer=final_text,
        tools_called=executed_tools,
        citations=citations,
        iterations=turn_count,
    )
