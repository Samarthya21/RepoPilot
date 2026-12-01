"""MCP Tool: semantic_search - Status-aware natural language code search over vector embeddings."""

import logging
from typing import Any

from app.config import settings
from app.core.security import validate_repo_id
from app.rag.vector_store import get_vector_store
from app.worker.state_store import get_state_store

logger = logging.getLogger(__name__)


def semantic_search(
    repo_id: str,
    query: str,
    top_k: int = 5,
) -> str:
    """Perform semantic code search across indexed vector chunks in a repository.

    Status-aware: gracefully returns the indexing status if indexing has not finished,
    guiding the agent to fall back to grep_search and read_file.

    Args:
        repo_id: The repository identifier (e.g. 'octocat_Hello-World').
        query: Natural language query describing what code or concept to find.
        top_k: Maximum number of relevant code chunks to return (default 5).

    Returns:
        Formatted string containing relevant code chunks with exact file paths,
        line number ranges, and symbols, or a status notification.
    """
    if not query or not query.strip():
        return "Error: Search query cannot be empty."

    try:
        clean_repo_id = validate_repo_id(repo_id)
    except Exception as e:
        return f"Security Error: {e}"

    state_store = get_state_store()
    status_info = state_store.get_status(clean_repo_id)
    state = status_info.get("state", "not_started")
    progress = status_info.get("progress", 0)
    files_done = status_info.get("files_done", 0)
    files_total = status_info.get("files_total", 0)
    error = status_info.get("error")

    # Graceful status-aware responses before indexing completes
    if state == "not_started":
        return (
            f"Semantic search is not yet started for repository '{clean_repo_id}'. "
            "Please use grep_search and read_file to inspect files directly."
        )

    if state == "queued":
        return (
            f"Repository '{clean_repo_id}' is queued for background indexing. "
            "Semantic search is not yet active. Please use grep_search, get_tree, and read_file for now."
        )

    if state == "indexing":
        return (
            f"Semantic indexing is currently in progress ({progress}% complete: "
            f"{files_done}/{files_total} files processed). Semantic search is not fully ready. "
            "Please fall back to grep_search, get_tree, and read_file."
        )

    if state == "failed":
        err_msg = error or "Unknown error"
        return (
            f"Semantic indexing failed for repository '{clean_repo_id}' (Reason: {err_msg}). "
            "Semantic search is unavailable. Please rely on grep_search, get_tree, and read_file."
        )

    # State is "ready": perform semantic vector search
    vector_store = get_vector_store()
    try:
        hits = vector_store.search_similar(clean_repo_id, query=query.strip(), top_k=top_k)
    except Exception as e:
        logger.exception("Semantic search failed for %s with query '%s': %s", clean_repo_id, query, e)
        return f"Error executing semantic search: {e}. Please use grep_search instead."

    if not hits:
        return (
            f"No semantically similar code chunks found in '{clean_repo_id}' for query: '{query}'. "
            "Try rephrasing your search query or use grep_search for exact keyword/symbol matching."
        )

    lines: list[str] = [
        f"=== Semantic Search Results for '{query}' in {clean_repo_id} ({len(hits)} hits) ===\n"
    ]

    for idx, hit in enumerate(hits, start=1):
        f_path = hit.get("file_path", "unknown")
        start_l = hit.get("start_line", 1)
        end_l = hit.get("end_line", 1)
        symbol = hit.get("symbol_name") or "code"
        distance = hit.get("distance", 0.0)
        content = hit.get("content", "").strip()

        # Format exact citation header: [file_path:start_line-end_line]
        citation = f"[{f_path}:{start_l}-{end_l}]"
        lines.append(f"--- Hit {idx}: {citation} | Symbol: {symbol} (distance: {distance:.3f}) ---")
        lines.append(content)
        lines.append("")

    result = "\n".join(lines)
    if len(result) > settings.max_tool_output_chars:
        result = result[: settings.max_tool_output_chars] + "\n[OUTPUT TRUNCATED DUE TO SIZE LIMIT]"

    return result
