"""Core repository indexing logic executed by background workers."""

import logging
from pathlib import Path
from typing import Any

from app.config import settings
from app.core.file_filter import filter_repository_files
from app.core.git_service import get_commit_sha
from app.core.security import validate_repo_id
from app.rag.chunker import chunk_file
from app.rag.vector_store import get_vector_store
from app.worker.state_store import get_state_store

logger = logging.getLogger(__name__)


def process_repository_indexing(repo_id: str, force_reindex: bool = False) -> dict[str, Any]:
    """Execute complete file filtering, AST chunking, local embedding, and vector upsert.

    Idempotent and retry-safe: can be interrupted and re-run without creating duplicate chunks.

    Args:
        repo_id: Repository identifier (e.g. 'octocat_Hello-World').
        force_reindex: Whether to clear existing vector collection and reindex from scratch.

    Returns:
        Summary dictionary with indexing stats and final status.
    """
    clean_repo_id = validate_repo_id(repo_id)
    repo_dir = (settings.repos_dir / clean_repo_id).resolve()
    state_store = get_state_store()
    vector_store = get_vector_store()

    if not repo_dir.exists() or not repo_dir.is_dir():
        error_msg = f"Repository path '{repo_dir}' does not exist on disk."
        logger.error(error_msg)
        state_store.set_status(
            repo_id=clean_repo_id,
            state="failed",
            progress=0,
            files_done=0,
            files_total=0,
            chunks_total=0,
            error=error_msg,
        )
        return {"repo_id": clean_repo_id, "status": "failed", "error": error_msg}

    # If force reindexing, delete previous Chroma collection
    if force_reindex:
        vector_store.delete_collection(clean_repo_id)

    commit_sha = get_commit_sha(repo_dir)

    # 1. Collect eligible files via centralized filter engine
    eligible_files = filter_repository_files(repo_dir)
    files_total = len(eligible_files)

    if files_total == 0:
        logger.info("No eligible files to index in '%s'. Marking ready.", clean_repo_id)
        state_store.set_status(
            repo_id=clean_repo_id,
            state="ready",
            progress=100,
            files_done=0,
            files_total=0,
            chunks_total=0,
            commit_sha=commit_sha,
        )
        return {"repo_id": clean_repo_id, "status": "ready", "files_indexed": 0, "chunks_indexed": 0}

    # Set state to indexing
    state_store.set_status(
        repo_id=clean_repo_id,
        state="indexing",
        progress=0,
        files_done=0,
        files_total=files_total,
        chunks_total=0,
        commit_sha=commit_sha,
    )
    logger.info("Starting indexing for '%s' (commit %s): %d files to process.", clean_repo_id, commit_sha[:8], files_total)

    files_done = 0
    total_chunks = 0

    try:
        for file_path in eligible_files:
            rel_name = file_path.relative_to(repo_dir).as_posix()
            try:
                # 2. Extract AST and fallback code chunks
                chunks = chunk_file(file_path, repo_dir, clean_repo_id)
                if chunks:
                    # 3. Embed & upsert into ChromaDB
                    vector_store.upsert_chunks(clean_repo_id, chunks)
                    total_chunks += len(chunks)
            except Exception as file_err:
                logger.warning("Error processing file '%s' in '%s': %s", rel_name, clean_repo_id, file_err)

            files_done += 1
            progress = int((files_done / files_total) * 100)

            # Update progress in state store
            state_store.set_status(
                repo_id=clean_repo_id,
                state="indexing",
                progress=progress,
                files_done=files_done,
                files_total=files_total,
                chunks_total=total_chunks,
                commit_sha=commit_sha,
            )
            logger.info(
                "[%s] Indexing: %d/%d files (%d%%) - %s (Total chunks: %d)",
                clean_repo_id,
                files_done,
                files_total,
                progress,
                rel_name,
                total_chunks,
            )

        # 4. Mark indexing as completed
        state_store.set_status(
            repo_id=clean_repo_id,
            state="ready",
            progress=100,
            files_done=files_total,
            files_total=files_total,
            chunks_total=total_chunks,
            commit_sha=commit_sha,
        )
        logger.info(
            "Indexing complete for '%s': %d files, %d total chunks. Semantic search ready!",
            clean_repo_id,
            files_done,
            total_chunks,
        )
        return {
            "repo_id": clean_repo_id,
            "status": "ready",
            "files_indexed": files_done,
            "chunks_indexed": total_chunks,
        }

    except Exception as e:
        logger.exception("Indexing failed for repository '%s': %s", clean_repo_id, e)
        progress = int((files_done / max(files_total, 1)) * 100)
        state_store.set_status(
            repo_id=clean_repo_id,
            state="failed",
            progress=progress,
            files_done=files_done,
            files_total=files_total,
            chunks_total=total_chunks,
            error=str(e),
        )
        raise
