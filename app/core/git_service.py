"""Git service module for strict URL validation and hardened, shallow repository cloning."""

import logging
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional

from app.config import settings
from app.core.exceptions import RepoSecurityError
from app.core.security import validate_repo_id
from app.core.file_filter import filter_repository_files

logger = logging.getLogger(__name__)

# Strict GitHub repository URL format: https://github.com/{owner}/{repo} (optional .git)
GITHUB_URL_REGEX = re.compile(
    r"^https:\/\/github\.com\/([a-zA-Z0-9_\-\.]+)\/([a-zA-Z0-9_\-\.]+?)(?:\.git)?$"
)

# Registry caching known cloned repositories in memory
_REPO_REGISTRY: dict[str, dict[str, Any]] = {}


def validate_github_url(url: str) -> tuple[str, str, str]:
    """Validate and sanitize a GitHub repository URL.

    Enforces strict HTTPS scheme, rejects credentials, port numbers, query strings,
    hash fragments, shell metacharacters, and path traversal sequences.

    Args:
        url: The candidate URL string (e.g. 'https://github.com/octocat/Hello-World').

    Returns:
        Tuple of (owner, repo, repo_id), e.g. ('octocat', 'Hello-World', 'octocat_Hello-World').

    Raises:
        RepoSecurityError: If URL is malformed, uses unsupported schemes, or attempts injection.
    """
    if not url or not isinstance(url, str):
        raise RepoSecurityError("Repository URL cannot be empty.")

    cleaned_url = url.strip()

    # Reject forbidden characters and schemes immediately
    forbidden_chars = [";", "&", "|", "`", "$", "\0", "\n", "\r", " ", "?", "#", "@"]
    if any(char in cleaned_url for char in forbidden_chars):
        raise RepoSecurityError(
            f"URL contains forbidden or dangerous characters: '{cleaned_url}'"
        )

    if not cleaned_url.startswith("https://github.com/"):
        raise RepoSecurityError(
            "Only public GitHub HTTPS repositories are allowed (format: https://github.com/owner/repo)."
        )

    match = GITHUB_URL_REGEX.match(cleaned_url)
    if not match:
        raise RepoSecurityError(
            f"Invalid GitHub repository URL format: '{cleaned_url}'. "
            "Must match 'https://github.com/{owner}/{repo}'."
        )

    owner, repo_name = match.groups()

    # Disallow path traversal tokens in owner or repo name
    if ".." in owner or ".." in repo_name or "/" in owner or "/" in repo_name:
        raise RepoSecurityError("Path traversal elements detected in repository name.")

    # Strip .git suffix if captured
    if repo_name.endswith(".git"):
        repo_name = repo_name[:-4]

    if not owner or not repo_name:
        raise RepoSecurityError("Owner or repository name cannot be empty.")

    # Format internal repo_id
    raw_repo_id = f"{owner}_{repo_name}"
    repo_id = validate_repo_id(raw_repo_id)

    return owner, repo_name, repo_id


def get_dir_size_mb(path: Path) -> float:
    """Calculate the total size of all files in a directory in megabytes."""
    total_bytes = 0
    if not path.exists():
        return 0.0
    for file_path in path.rglob("*"):
        if file_path.is_file():
            try:
                total_bytes += file_path.stat().st_size
            except OSError:
                continue
    return total_bytes / (1024 * 1024)


def get_commit_sha(repo_dir: Path) -> str:
    """Retrieve the current HEAD commit hash of a git repository."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            timeout=10,
            shell=False,
            check=True,
        )
        return result.stdout.strip()
    except Exception as e:
        logger.warning("Could not read commit SHA for %s: %s", repo_dir, e)
        return "unknown"


def clone_repository(url: str, force_reclone: bool = False) -> dict[str, Any]:
    """Safely clone a public GitHub repository with depth 1 and disabled hooks.

    Security controls enforced:
      1. Strict HTTPS GitHub URL validation
      2. Shallow clone (--depth 1, --no-recurse-submodules)
      3. Disabled git hooks (-c core.hooksPath=/dev/null)
      4. Subprocess execution with shell=False and argument list
      5. Execution timeout (30 seconds)
      6. Post-clone disk size cap enforcement

    Args:
        url: Public GitHub URL.
        force_reclone: Whether to delete and re-clone if directory already exists.

    Returns:
        Dictionary containing repository metadata, commit hash, and status.

    Raises:
        RepoSecurityError: If validation fails, clone times out, or size exceeds budget.
    """
    owner, repo_name, repo_id = validate_github_url(url)
    target_dir = (settings.repos_dir / repo_id).resolve()
    repo_root_base = settings.repos_dir.resolve()

    if not target_dir.is_relative_to(repo_root_base):
        raise RepoSecurityError(f"Target path traversal detected for repo_id '{repo_id}'.")

    # If repository already exists on disk
    if target_dir.exists() and not force_reclone:
        commit_sha = get_commit_sha(target_dir)
        eligible_files = filter_repository_files(target_dir)
        repo_data = {
            "repo_id": repo_id,
            "owner": owner,
            "repo": repo_name,
            "url": f"https://github.com/{owner}/{repo_name}",
            "commit_sha": commit_sha,
            "cached": True,
            "file_count": len(eligible_files),
            "status": "ready",
            "local_path": str(target_dir),
        }
        _REPO_REGISTRY[repo_id] = repo_data
        return repo_data

    # If re-cloning, remove previous directory
    if target_dir.exists() and force_reclone:
        shutil.rmtree(target_dir, ignore_errors=True)

    settings.repos_dir.mkdir(parents=True, exist_ok=True)
    canonical_clone_url = f"https://github.com/{owner}/{repo_name}.git"

    # Hardened git clone command with hooks disabled
    clone_cmd = [
        "git",
        "clone",
        "--depth",
        "1",
        "--no-recurse-submodules",
        "-c",
        "core.hooksPath=/dev/null",
        "--",
        canonical_clone_url,
        str(target_dir),
    ]

    # Git 2.45.1+ (CVE-2024-32002) disallows overriding core.hooksPath during clone
    # unless GIT_CLONE_PROTECTION_ACTIVE=false is passed in the process environment.
    clone_env = os.environ.copy()
    clone_env["GIT_CLONE_PROTECTION_ACTIVE"] = "false"

    try:
        result = subprocess.run(
            clone_cmd,
            capture_output=True,
            text=True,
            timeout=30,
            shell=False,
            env=clone_env,
        )
    except subprocess.TimeoutExpired:
        if target_dir.exists():
            shutil.rmtree(target_dir, ignore_errors=True)
        raise RepoSecurityError(
            f"Git clone operation timed out after 30 seconds for '{canonical_clone_url}'."
        )
    except Exception as e:
        if target_dir.exists():
            shutil.rmtree(target_dir, ignore_errors=True)
        raise RepoSecurityError(f"Failed to execute git clone: {e}")

    if result.returncode != 0:
        if target_dir.exists():
            shutil.rmtree(target_dir, ignore_errors=True)
        error_msg = result.stderr.strip() or "Unknown error"
        raise RepoSecurityError(f"Git clone failed: {error_msg}")

    # Enforce maximum disk size limit
    size_mb = get_dir_size_mb(target_dir)
    if size_mb > settings.max_clone_size_mb:
        shutil.rmtree(target_dir, ignore_errors=True)
        raise RepoSecurityError(
            f"Repository exceeds maximum allowable size cap of {settings.max_clone_size_mb} MB "
            f"(actual size: {size_mb:.1f} MB)."
        )

    commit_sha = get_commit_sha(target_dir)
    eligible_files = filter_repository_files(target_dir)

    repo_data = {
        "repo_id": repo_id,
        "owner": owner,
        "repo": repo_name,
        "url": f"https://github.com/{owner}/{repo_name}",
        "commit_sha": commit_sha,
        "cached": False,
        "file_count": len(eligible_files),
        "status": "ready",
        "local_path": str(target_dir),
    }

    _REPO_REGISTRY[repo_id] = repo_data
    return repo_data


def get_repository_info(repo_id: str) -> Optional[dict[str, Any]]:
    """Retrieve metadata for a loaded repository."""
    # Check in-memory registry
    if repo_id in _REPO_REGISTRY:
        return _REPO_REGISTRY[repo_id]

    # Check local filesystem
    target_dir = (settings.repos_dir / repo_id).resolve()
    if target_dir.exists() and target_dir.is_dir():
        commit_sha = get_commit_sha(target_dir)
        eligible = filter_repository_files(target_dir)
        info = {
            "repo_id": repo_id,
            "owner": repo_id.split("_")[0] if "_" in repo_id else "local",
            "repo": repo_id.split("_")[1] if "_" in repo_id else repo_id,
            "url": f"local://{repo_id}",
            "commit_sha": commit_sha,
            "cached": True,
            "file_count": len(eligible),
            "status": "ready",
            "local_path": str(target_dir),
        }
        _REPO_REGISTRY[repo_id] = info
        return info

    return None


def list_repositories() -> list[dict[str, Any]]:
    """List all available loaded repositories on disk."""
    repos = []
    if not settings.repos_dir.exists():
        return repos

    for item in settings.repos_dir.iterdir():
        if item.is_dir() and not item.name.startswith("."):
            info = get_repository_info(item.name)
            if info:
                repos.append(info)
    return repos
