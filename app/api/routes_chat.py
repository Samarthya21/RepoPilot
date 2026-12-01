"""FastAPI chat endpoint with real-time Server-Sent Events (SSE) token and tool streaming."""

import asyncio
import json
import queue
import threading
from typing import Any, AsyncGenerator, Optional
from fastapi import APIRouter, HTTPException, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.agent.agent_loop import run_agent_turn
from app.agent.llm_interface import LLMMessage
from app.core.git_service import get_repository_info
from app.core.exceptions import InvalidRepoIdError
from app.worker.state_store import get_state_store

router = APIRouter(prefix="/chat", tags=["Chat"])


class ChatMessagePayload(BaseModel):
    """Chat message history element."""
    role: str = Field(..., description="'user' or 'assistant'")
    content: str = Field(..., description="Message text")


class ChatRequest(BaseModel):
    """Payload for conversing with an indexed or loaded repository."""
    repo_id: str = Field(..., description="Target repository ID", examples=["sample_repo"])
    message: str = Field(..., description="User's query or instruction", examples=["What does this repo do?"])
    history: Optional[list[ChatMessagePayload]] = Field(
        default=None,
        description="Optional preceding conversation turns",
    )


async def sse_agent_stream(
    repo_id: str,
    user_query: str,
    history: Optional[list[LLMMessage]] = None,
    index_status: Optional[dict[str, Any]] = None,
) -> AsyncGenerator[str, None]:
    """Execute the ReAct agent in a background thread and stream progress via SSE."""
    event_queue: queue.Queue = queue.Queue()

    def on_tool_callback(tool_name: str, args: dict[str, Any]):
        """Publish tool call event to the streaming queue."""
        event_queue.put(
            {
                "event": "tool_call",
                "data": {"tool": tool_name, "args": args},
            }
        )

    def worker_target():
        """Run the synchronous agent loop in a separate thread."""
        try:
            result = run_agent_turn(
                repo_id=repo_id,
                user_query=user_query,
                history=history,
                index_status=index_status,
                on_tool_call=on_tool_callback,
            )
            event_queue.put(
                {
                    "event": "answer",
                    "data": {
                        "answer": result.answer,
                        "citations": result.citations,
                        "tools_called": result.tools_called,
                        "iterations": result.iterations,
                    },
                }
            )
        except Exception as e:
            event_queue.put(
                {
                    "event": "error",
                    "data": {"error": f"{type(e).__name__}: {str(e)}"},
                }
            )
        finally:
            event_queue.put({"event": "done"})

    # Launch agent thread
    thread = threading.Thread(target=worker_target, daemon=True)
    thread.start()

    # Stream events out as they arrive
    while True:
        try:
            item = event_queue.get_nowait()
        except queue.Empty:
            await asyncio.sleep(0.05)
            continue

        evt_type = item.get("event")
        if evt_type == "done":
            break

        data_str = json.dumps(item.get("data", {}))
        yield f"event: {evt_type}\ndata: {data_str}\n\n"


@router.post("", response_class=StreamingResponse)
async def chat_with_repo(payload: ChatRequest):
    """Send a query to the agent and receive a real-time SSE stream of tool invocations and answers."""
    repo = get_repository_info(payload.repo_id)
    if not repo:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Repository '{payload.repo_id}' not found. Please load the repository first.",
        )

    # Convert request history into LLMMessage objects
    formatted_history: list[LLMMessage] = []
    if payload.history:
        for item in payload.history:
            formatted_history.append(
                LLMMessage(role=item.role, content=item.content)
            )

    # Retrieve current semantic index status
    state_store = get_state_store()
    index_status = state_store.get_status(payload.repo_id)

    return StreamingResponse(
        sse_agent_stream(
            repo_id=payload.repo_id,
            user_query=payload.message,
            history=formatted_history,
            index_status=index_status,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
