"""Git service module for strict URL validation and hardened, shallow repository cloning."""

import logging
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any, Optional

from app.config import settings
from app.core.exceptions import RepoSecurityError
from app.core.security import validate_repo_id
from app.core.file_filter import clear_gitignore_cache, filter_repository_files

logger = logging.getLogger(__name__)

# Strict GitHub repository URL format: https://github.com/{owner}/{repo} (optional .git)
GITHUB_URL_REGEX = re.compile(
    r"^https:\/\/github\.com\/([a-zA-Z0-9_\-\.]+)\/([a-zA-Z0-9_\-\.]+?)(?:\.git)?$"
)

_NTFS_FORBIDDEN_CHARS = set('<>:"|?*')
_NTFS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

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


def _handle_remove_readonly(func: Any, path: str, exc: Any) -> None:
    """Clear read-only attributes (common inside .git/objects on Windows) and retry removal."""
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except Exception:
        pass


def _safe_rmtree(path: Path) -> None:
    """Safely delete a directory tree including read-only .git files."""
    if path.exists():
        shutil.rmtree(path, onerror=_handle_remove_readonly)


def _is_ntfs_safe_path(rel_path: str) -> bool:
    """Return True if every segment of rel_path is valid on Windows NTFS filesystems."""
    for seg in rel_path.replace("\\", "/").split("/"):
        if not seg:
            continue
        if any(ord(c) < 32 or c in _NTFS_FORBIDDEN_CHARS for c in seg):
            return False
        if seg.endswith(" ") or seg.endswith("."):
            return False
        stem = seg.split(".", 1)[0].upper()
        if stem in _NTFS_RESERVED_NAMES:
            return False
    return True


def _recover_windows_checkout(target_dir: Path) -> list[str]:
    """Recover a cloned repo whose checkout failed due to NTFS-invalid filenames.

    Keeps `core.protectNTFS` enabled, skips only illegal filenames (e.g. colons),
    and checks out all valid paths safely via stdin `--pathspec-from-file=-`.

    Returns:
        List of skipped invalid paths.
    """
    ls_res = subprocess.run(
        ["git", "ls-tree", "-r", "-z", "--name-only", "HEAD"],
        cwd=str(target_dir),
        capture_output=True,
        timeout=15,
        shell=False,
        check=True,
    )
    all_paths = [
        p.decode("utf-8", errors="replace")
        for p in ls_res.stdout.split(b"\x00")
        if p
    ]
    valid_paths = [p for p in all_paths if _is_ntfs_safe_path(p)]
    skipped_paths = [p for p in all_paths if not _is_ntfs_safe_path(p)]

    if valid_paths:
        pathspec_bytes = b"\x00".join(p.encode("utf-8") for p in valid_paths) + b"\x00"
        subprocess.run(
            ["git", "checkout", "HEAD", "--pathspec-from-file=-", "--pathspec-file-nul"],
            cwd=str(target_dir),
            input=pathspec_bytes,
            capture_output=True,
            timeout=30,
            shell=False,
            check=True,
        )

    if skipped_paths:
        logger.warning(
            "Skipped %d NTFS-incompatible path(s) during checkout in %s: %s",
            len(skipped_paths),
            target_dir,
            skipped_paths[:10],
        )
    return skipped_paths


def get_remote_commit_sha(url: str) -> Optional[str]:
    """Query the remote HEAD commit SHA via `git ls-remote` without cloning.

    Returns the 40-character commit hash if reachable, or None if offline/unreachable.
    """
    try:
        result = subprocess.run(
            ["git", "ls-remote", "--", url, "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            shell=False,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            # Format: "<sha>\tHEAD"
            first_line = result.stdout.strip().splitlines()[0]
            sha = first_line.split()[0].strip()
            if len(sha) >= 7:
                return sha
    except Exception as e:
        logger.debug("Remote commit lookup skipped for %s: %s", url, e)
    return None


def clone_repository(url: str, force_reclone: bool = False) -> dict[str, Any]:
    """Safely clone a public GitHub repository with depth 1 and disabled hooks.

    Supports commit-SHA caching via `git ls-remote`: if the local clone matches
    the upstream HEAD commit SHA, both re-cloning and re-indexing are skipped.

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
        Dictionary containing repository metadata, commit hash, cache key, and status.

    Raises:
        RepoSecurityError: If validation fails, clone times out, or size exceeds budget.
    """
    owner, repo_name, repo_id = validate_github_url(url)
    target_dir = (settings.repos_dir / repo_id).resolve()
    repo_root_base = settings.repos_dir.resolve()

    if not target_dir.is_relative_to(repo_root_base):
        raise RepoSecurityError(f"Target path traversal detected for repo_id '{repo_id}'.")

    canonical_clone_url = f"https://github.com/{owner}/{repo_name}.git"
    commit_changed = False

    # If repository already exists on disk, check commit-SHA cache
    if target_dir.exists() and not force_reclone:
        local_sha = get_commit_sha(target_dir)
        remote_sha = get_remote_commit_sha(canonical_clone_url)

        if remote_sha and local_sha != "unknown" and remote_sha != local_sha:
            logger.info(
                "New commit detected for %s/%s (local=%s, remote=%s). Refreshing clone...",
                owner,
                repo_name,
                local_sha[:8],
                remote_sha[:8],
            )
            _safe_rmtree(target_dir)
            clear_gitignore_cache(target_dir)
            commit_changed = True
        else:
            eligible_files = filter_repository_files(target_dir)
            cache_key = f"{owner}/{repo_name}@{local_sha}"
            repo_data = {
                "repo_id": repo_id,
                "owner": owner,
                "repo": repo_name,
                "url": f"https://github.com/{owner}/{repo_name}",
                "commit_sha": local_sha,
                "cache_key": cache_key,
                "cached": True,
                "commit_changed": False,
                "file_count": len(eligible_files),
                "status": "ready",
                "local_path": str(target_dir),
            }
            _REPO_REGISTRY[repo_id] = repo_data
            return repo_data

    # If re-cloning, remove previous directory
    if target_dir.exists() and force_reclone:
        _safe_rmtree(target_dir)
        clear_gitignore_cache(target_dir)
        commit_changed = True

    settings.repos_dir.mkdir(parents=True, exist_ok=True)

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
        _safe_rmtree(target_dir)
        raise RepoSecurityError(
            f"Git clone operation timed out after 30 seconds for '{canonical_clone_url}'."
        )
    except Exception as e:
        _safe_rmtree(target_dir)
        raise RepoSecurityError(f"Failed to execute git clone: {e}")

    skipped_ntfs_paths: list[str] = []
    if result.returncode != 0:
        error_msg = result.stderr.strip() or "Unknown error"
        is_checkout_err = (
            (target_dir / ".git").exists()
            and ("unable to checkout working tree" in error_msg.lower() or "invalid path" in error_msg.lower())
        )
        recovered = False
        if is_checkout_err:
            try:
                skipped_ntfs_paths = _recover_windows_checkout(target_dir)
                recovered = True
            except Exception as rec_err:
                logger.warning("Partial checkout recovery failed for %s: %s", target_dir, rec_err)

        if not recovered:
            _safe_rmtree(target_dir)
            raise RepoSecurityError(f"Git clone failed: {error_msg}")

    # Enforce maximum disk size limit
    size_mb = get_dir_size_mb(target_dir)
    if size_mb > settings.max_clone_size_mb:
        _safe_rmtree(target_dir)
        raise RepoSecurityError(
            f"Repository exceeds maximum allowable size cap of {settings.max_clone_size_mb} MB "
            f"(actual size: {size_mb:.1f} MB)."
        )

    commit_sha = get_commit_sha(target_dir)
    eligible_files = filter_repository_files(target_dir)
    cache_key = f"{owner}/{repo_name}@{commit_sha}"

    repo_data = {
        "repo_id": repo_id,
        "owner": owner,
        "repo": repo_name,
        "url": f"https://github.com/{owner}/{repo_name}",
        "commit_sha": commit_sha,
        "cache_key": cache_key,
        "cached": False,
        "commit_changed": commit_changed,
        "skipped_files": skipped_ntfs_paths,
        "file_count": len(eligible_files),
        "status": "ready",
        "local_path": str(target_dir),
    }

    _REPO_REGISTRY[repo_id] = repo_data
    return repo_data


def delete_repository(repo_id: str, preserve_sample: bool = True) -> dict[str, Any]:
    """Delete a repository's cloned directory (unless preserved sample) and clear registry."""
    clean_id = validate_repo_id(repo_id)
    target_dir = (settings.repos_dir / clean_id).resolve()
    repo_root_base = settings.repos_dir.resolve()

    if not target_dir.is_relative_to(repo_root_base):
        raise RepoSecurityError(f"Target path traversal detected for repo_id '{clean_id}'.")

    _REPO_REGISTRY.pop(clean_id, None)
    clear_gitignore_cache(target_dir)

    disk_deleted = False
    if target_dir.exists():
        if preserve_sample and clean_id == "sample_repo":
            disk_deleted = False
        else:
            _safe_rmtree(target_dir)
            disk_deleted = not target_dir.exists()

    return {"repo_id": clean_id, "disk_deleted": disk_deleted}


def get_repository_info(repo_id: str) -> Optional[dict[str, Any]]:
    """Retrieve metadata for a loaded repository."""
    target_dir = (settings.repos_dir / repo_id).resolve()

    # Check in-memory registry (verify path still matches & exists on disk)
    if repo_id in _REPO_REGISTRY:
        cached_info = _REPO_REGISTRY[repo_id]
        if cached_info.get("local_path") == str(target_dir) and target_dir.exists():
            return cached_info
        _REPO_REGISTRY.pop(repo_id, None)

    # Check local filesystem
    if target_dir.exists() and target_dir.is_dir():
        commit_sha = get_commit_sha(target_dir)
        eligible = filter_repository_files(target_dir)
        owner = repo_id.split("_", 1)[0] if "_" in repo_id else "local"
        repo_name = repo_id.split("_", 1)[1] if "_" in repo_id else repo_id
        info = {
            "repo_id": repo_id,
            "owner": owner,
            "repo": repo_name,
            "url": f"local://{repo_id}",
            "commit_sha": commit_sha,
            "cache_key": f"{owner}/{repo_name}@{commit_sha}",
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
