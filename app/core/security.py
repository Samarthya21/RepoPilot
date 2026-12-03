"""Security enforcement module for repository sandboxing and path traversal prevention."""

import re
from pathlib import Path
from app.config import settings
from app.core.exceptions import InvalidRepoIdError, PathEscapeError

# Safe repository identifier pattern: alphanumeric, dashes, underscores, dots
REPO_ID_REGEX = re.compile(r"^[a-zA-Z0-9_\-\.]+$")


def validate_repo_id(repo_id: str) -> str:
    """Validate that a repo_id does not contain traversal characters or special symbols.

    Args:
        repo_id: Internal repository identifier (e.g. 'owner_repo' or 'sample_repo').

    Returns:
        The sanitized repo_id string.

    Raises:
        InvalidRepoIdError: If repo_id contains path traversal elements or invalid characters.
    """
    if not repo_id or not isinstance(repo_id, str):
        raise InvalidRepoIdError("Repository ID cannot be empty.")
    
    if "\0" in repo_id or ".." in repo_id or "/" in repo_id or "\\" in repo_id:
        raise InvalidRepoIdError(f"Invalid characters in repository ID: '{repo_id}'")

    cleaned = repo_id.strip()
    if not REPO_ID_REGEX.match(cleaned):
        raise InvalidRepoIdError(f"Repository ID '{cleaned}' does not match allowed pattern.")

    return cleaned


def safe_resolve(repo_id: str, requested_path: str = "") -> Path:
    """Safely resolve a requested relative path within a repository root.

    This function protects against path traversal attacks (e.g. `../`, absolute paths,
    null bytes, and symlinks escaping the repository directory) by resolving the real disk
    target and verifying that it is strictly relative to the repository root using
    `Path.is_relative_to()`.

    Args:
        repo_id: Validated repository identifier.
        requested_path: Relative path requested inside the repo (default: root of repo).

    Returns:
        The resolved, validated Path object.

    Raises:
        InvalidRepoIdError: If repo_id is invalid.
        PathEscapeError: If the resolved path escapes the repository boundary.
    """
    valid_id = validate_repo_id(repo_id)
    repo_root = (settings.repos_dir / valid_id).resolve()

    if not requested_path or requested_path.strip() in (".", ""):
        return repo_root

    # Reject null bytes
    if "\0" in requested_path:
        raise PathEscapeError("Null byte injection detected in file path.")

    # Reject leading slashes or Windows drive letters indicating absolute path
    normalized = requested_path.replace("\\", "/").strip()
    if normalized.startswith("/") or (len(normalized) > 1 and normalized[1] == ":"):
        raise PathEscapeError(f"Absolute paths are forbidden: '{requested_path}'")

    # Resolve the combined path (this follows symlinks to their ultimate target)
    target = (repo_root / requested_path).resolve()

    # Strict containment check
    if not target.is_relative_to(repo_root):
        raise PathEscapeError(
            f"Path traversal detected: '{requested_path}' resolves outside repository root."
        )

    return target


def ensure_non_sensitive_repo_file(target: Path, repo_root: Path) -> None:
    """Block direct reads of .git internals and .env secret files inside a repository."""
    try:
        rel_parts = target.resolve().relative_to(repo_root.resolve()).parts
    except ValueError as e:
        raise PathEscapeError("Target file is outside repository root.") from e

    if any(part == ".git" for part in rel_parts):
        raise PathEscapeError("Access to internal '.git' metadata is forbidden.")

    if rel_parts and rel_parts[-1].lower().startswith(".env"):
        raise PathEscapeError("Access to environment/secret '.env*' files is forbidden.")
