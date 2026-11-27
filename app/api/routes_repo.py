"""FastAPI endpoints for repository registration, cloning, and indexing status."""

import logging
from typing import Any, Optional
from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from app.core.exceptions import InvalidRepoIdError, RepoSecurityError
from app.core.git_service import clone_repository, get_repository_info, list_repositories
from app.core.security import validate_repo_id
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
    cached: bool
    file_count: int
    status: str
    message: str
    index_status: Optional[dict[str, Any]] = None


@router.post("", response_model=RepoResponse, status_code=status.HTTP_200_OK)
def load_repository(payload: RepoCloneRequest) -> Any:
    """Validate a public GitHub URL and safely clone the repository.

    Chat unlocks immediately once cloning completes.
    Background indexing is enqueued right after cloning.
    """
    try:
        data = clone_repository(payload.url, force_reclone=payload.force_reclone)
        repo_id = data["repo_id"]

        # Queue background indexing job
        queue = get_queue()
        state_store = get_state_store()
        current_status = state_store.get_status(repo_id)

        if payload.force_reclone or current_status.get("state") not in ("ready", "indexing", "queued"):
            state_store.set_status(
                repo_id=repo_id,
                state="queued",
                progress=0,
                files_done=0,
                files_total=data.get("file_count", 0),
                chunks_total=0,
            )
            queue.enqueue_index_job(repo_id, force_reindex=payload.force_reclone)
            current_status = state_store.get_status(repo_id)

        msg = (
            "Repository cached and ready for chat."
            if data.get("cached")
            else "Repository cloned successfully! Chat unlocked."
        )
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
    # Enrich with index status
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
        )
        job_id = queue.enqueue_index_job(clean_repo_id, force_reindex=True)
        return {
            "message": "Reindexing job enqueued.",
            "job_id": job_id,
            "index_status": state_store.get_status(clean_repo_id),
        }
    except InvalidRepoIdError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
