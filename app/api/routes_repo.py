"""FastAPI endpoints for repository registration, cloning, caching, file preview, and indexing."""

import asyncio
import json
import logging
from typing import Any, AsyncGenerator, Optional
from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.config import settings
from app.core.exceptions import InvalidRepoIdError, PathEscapeError, RepoSecurityError
from app.core.file_filter import is_binary_file
from app.core.git_service import (
    clone_repository,
    delete_repository,
    get_repository_info,
    list_repositories,
)
from app.core.security import ensure_non_sensitive_repo_file, safe_resolve, validate_repo_id
from app.rag.vector_store import get_vector_store
from app.worker.queue import get_queue
from app.worker.state_store import get_state_store

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/repos", tags=["Repositories"])


class RepoCloneRequest(BaseModel):
    """Payload for registering and cloning a public GitHub repository."""

    url: str = Field(
        ...,
        description="Public GitHub HTTPS URL (e.g. 'https://github.com/octocat/Hello-World')",
        examples=["https://github.com/octocat/Hello-World"],
    )
    force_reclone: bool = Field(
        default=False,
        description="Whether to overwrite existing local directory and re-clone.",
    )


class RepoResponse(BaseModel):
    """Metadata response for a loaded repository."""

    repo_id: str
    owner: str
    repo: str
    url: str
    commit_sha: str
    cache_key: Optional[str] = None
    cached: bool
    commit_changed: bool = False
    skipped_files: list[str] = Field(default_factory=list)
    file_count: int
    status: str
    message: str
    index_status: Optional[dict[str, Any]] = None


@router.post("", response_model=RepoResponse, status_code=status.HTTP_200_OK)
def load_repository(payload: RepoCloneRequest) -> Any:
    """Validate a public GitHub URL and safely clone or reuse cached repository.

    Uses commit-SHA caching (`owner/repo@commit_sha` via `git ls-remote`):
    if the upstream HEAD SHA matches the local clone and vector index,
    both re-cloning and re-indexing are skipped.
    Chat unlocks immediately once files are on disk.
    """
    try:
        data = clone_repository(payload.url, force_reclone=payload.force_reclone)
        repo_id = data["repo_id"]
        commit_sha = data.get("commit_sha")
        commit_changed = bool(data.get("commit_changed", False))

        queue = get_queue()
        state_store = get_state_store()
        current_status = state_store.get_status(repo_id)
        indexed_sha = current_status.get("commit_sha")

        sha_mismatch = bool(
            indexed_sha and commit_sha and commit_sha != "unknown" and indexed_sha != commit_sha
        )
        needs_index = (
            payload.force_reclone
            or commit_changed
            or sha_mismatch
            or current_status.get("state") not in ("ready", "indexing", "queued")
        )

        if needs_index:
            force_reindex = bool(payload.force_reclone or commit_changed or sha_mismatch)
            state_store.set_status(
                repo_id=repo_id,
                state="queued",
                progress=0,
                files_done=0,
                files_total=data.get("file_count", 0),
                chunks_total=0,
                commit_sha=commit_sha,
            )
            queue.enqueue_index_job(repo_id, force_reindex=force_reindex)
            current_status = state_store.get_status(repo_id)

        if commit_changed:
            msg = "New commit detected! Repository refreshed and background re-indexing started."
        elif data.get("cached") and not needs_index:
            short_sha = (commit_sha or "")[:7]
            msg = f"Cache hit ({data.get('owner')}/{data.get('repo')}@{short_sha}): skipped re-clone & re-index."
        elif data.get("cached"):
            msg = "Repository loaded from disk cache! Background indexing queued."
        else:
            msg = "Repository cloned successfully! Chat unlocked."

        skipped = data.get("skipped_files") or []
        if skipped:
            msg += f" (Skipped {len(skipped)} NTFS-incompatible file(s): {', '.join(skipped[:3])})"

        return {**data, "message": msg, "index_status": current_status}

    except RepoSecurityError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.exception("Error in load_repository: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"An unexpected error occurred while cloning repository: {e}",
        )


@router.get("", response_model=list[dict[str, Any]])
def get_repositories() -> Any:
    """List all cloned and loaded repositories available for conversation."""
    repos = list_repositories()
    state_store = get_state_store()
    for r in repos:
        r["index_status"] = state_store.get_status(r["repo_id"])
    return repos


@router.get("/{repo_id}", response_model=dict[str, Any])
def get_repository(repo_id: str) -> Any:
    """Retrieve details and indexing status of a specific repository."""
    try:
        clean_repo_id = validate_repo_id(repo_id)
        info = get_repository_info(clean_repo_id)
        if not info:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Repository '{clean_repo_id}' not found.",
            )
        info["index_status"] = get_state_store().get_status(clean_repo_id)
        return info
    except InvalidRepoIdError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@router.get("/{repo_id}/index-status", response_model=dict[str, Any])
def get_repo_index_status(repo_id: str) -> dict[str, Any]:
    """Retrieve real-time semantic indexing progress and state."""
    try:
        clean_repo_id = validate_repo_id(repo_id)
        return get_state_store().get_status(clean_repo_id)
    except InvalidRepoIdError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@router.get("/{repo_id}/index-stream", response_class=StreamingResponse)
async def stream_repo_index_status(repo_id: str) -> StreamingResponse:
    """Stream live semantic indexing progress via Server-Sent Events (SSE)."""
    try:
        clean_repo_id = validate_repo_id(repo_id)
    except InvalidRepoIdError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    async def event_generator() -> AsyncGenerator[str, None]:
        state_store = get_state_store()
        last_payload = ""
        for _ in range(300):  # max ~5 minutes
            status_data = state_store.get_status(clean_repo_id)
            serialized = json.dumps(status_data)
            if serialized != last_payload:
                yield f"event: progress\ndata: {serialized}\n\n"
                last_payload = serialized
            if status_data.get("state") in ("ready", "failed"):
                break
            await asyncio.sleep(1.0)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


@router.post("/{repo_id}/reindex", response_model=dict[str, Any])
def trigger_reindex(repo_id: str) -> dict[str, Any]:
    """Trigger background reindexing of an existing repository."""
    try:
        clean_repo_id = validate_repo_id(repo_id)
        info = get_repository_info(clean_repo_id)
        if not info:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Repository '{clean_repo_id}' not found.",
            )
        queue = get_queue()
        state_store = get_state_store()
        state_store.set_status(
            repo_id=clean_repo_id,
            state="queued",
            progress=0,
            files_done=0,
            files_total=info.get("file_count", 0),
            chunks_total=0,
            commit_sha=info.get("commit_sha"),
        )
        job_id = queue.enqueue_index_job(clean_repo_id, force_reindex=True)
        return {
            "message": "Reindexing job enqueued.",
            "job_id": job_id,
            "index_status": state_store.get_status(clean_repo_id),
        }
    except InvalidRepoIdError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@router.delete("/{repo_id}", response_model=dict[str, Any])
def reset_repository(repo_id: str) -> dict[str, Any]:
    """Reset a repository by clearing its vector index, queue jobs, state, and disk clone."""
    try:
        clean_repo_id = validate_repo_id(repo_id)
        get_queue().cancel_repo_jobs(clean_repo_id)
        get_vector_store().delete_collection(clean_repo_id)
        get_state_store().clear_status(clean_repo_id)
        delete_result = delete_repository(clean_repo_id, preserve_sample=True)

        msg = (
            f"Reset index and session for '{clean_repo_id}' (built-in sample files preserved)."
            if not delete_result["disk_deleted"] and clean_repo_id == "sample_repo"
            else f"Repository '{clean_repo_id}' and its vector index have been completely reset."
        )
        return {
            "repo_id": clean_repo_id,
            "reset": True,
            "disk_deleted": delete_result["disk_deleted"],
            "message": msg,
        }
    except (InvalidRepoIdError, RepoSecurityError) as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@router.get("/{repo_id}/file", response_model=dict[str, Any])
def preview_repository_file(
    repo_id: str,
    path: str = Query(..., description="Relative file path inside the repository"),
    start_line: int = Query(1, ge=1, description="Cited start line (1-based)"),
    end_line: Optional[int] = Query(None, ge=1, description="Cited end line (1-based)"),
    context: int = Query(15, ge=0, le=50, description="Extra context lines around the citation"),
) -> dict[str, Any]:
    """Safely read a bounded file snippet for clickable UI citations."""
    try:
        clean_repo_id = validate_repo_id(repo_id)
        repo_root = safe_resolve(clean_repo_id, "")
        target = safe_resolve(clean_repo_id, path)
        ensure_non_sensitive_repo_file(target, repo_root)
    except (InvalidRepoIdError, PathEscapeError) as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    if not target.exists() or not target.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"File '{path}' not found in repository '{clean_repo_id}'.",
        )

    if is_binary_file(target):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File '{path}' is binary and cannot be previewed.",
        )

    try:
        all_lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Could not read file '{path}': {e}",
        )

    total_lines = len(all_lines)
    highlight_start = min(start_line, max(total_lines, 1))
    highlight_end = min(end_line or highlight_start, max(total_lines, 1))
    if highlight_end < highlight_start:
        highlight_end = highlight_start

    window_start = max(1, highlight_start - context)
    window_end = min(total_lines, highlight_end + context)

    # Cap total preview lines to max_read_lines
    if window_end - window_start + 1 > settings.max_read_lines:
        window_end = min(total_lines, window_start + settings.max_read_lines - 1)

    snippet_lines = [
        {"num": idx, "text": all_lines[idx - 1]}
        for idx in range(window_start, window_end + 1)
    ]

    return {
        "repo_id": clean_repo_id,
        "file_path": path.replace("\\", "/"),
        "start_line": window_start,
        "end_line": window_end,
        "highlight_start": highlight_start,
        "highlight_end": highlight_end,
        "total_lines": total_lines,
        "lines": snippet_lines,
    }
