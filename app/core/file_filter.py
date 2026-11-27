"""Centralized file filtering engine shared across tree, grep, and chunking indexer."""

from pathlib import Path
from typing import Set
import pathspec
from app.config import settings

# Directories that must always be ignored
IGNORED_DIRECTORIES: Set[str] = {
    ".git",
    "node_modules",
    "dist",
    "build",
    "vendor",
    "__pycache__",
    ".venv",
    "venv",
    "env",
    ".idea",
    ".vscode",
    "target",
    "coverage",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".next",
    ".nuxt",
}

# Allowed code, documentation, and configuration extensions
ALLOWED_EXTENSIONS: Set[str] = {
    ".py",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".java",
    ".go",
    ".rs",
    ".c",
    ".cpp",
    ".cc",
    ".h",
    ".hpp",
    ".cs",
    ".rb",
    ".php",
    ".md",
    ".markdown",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".html",
    ".htm",
    ".css",
    ".scss",
    ".sql",
    ".sh",
    ".bash",
    ".txt",
    ".rst",
}

# Standard repository files that typically have no extension
ALLOWED_FILENAMES: Set[str] = {
    "readme",
    "license",
    "licence",
    "copying",
    "dockerfile",
    "makefile",
    "gnumakefile",
    "authors",
    "contributing",
    "changelog",
    "changes",
    "history",
    "notice",
    "install",
    "todo",
    "procfile",
    "gemfile",
    "containerfile",
    "vagrantfile",
}

# Specific noisy, minified, or lock files to exclude
EXCLUDED_FILENAMES: Set[str] = {
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "poetry.lock",
    "cargo.lock",
    "gemfile.lock",
    "composer.lock",
}

# Cache for parsed .gitignore PathSpec objects keyed by repo root path string
_GITIGNORE_CACHE: dict[str, pathspec.PathSpec | None] = {}


def load_gitignore_spec(repo_root: Path) -> pathspec.PathSpec | None:
    """Load and parse the root .gitignore file into a PathSpec object."""
    repo_key = str(repo_root.resolve())
    if repo_key in _GITIGNORE_CACHE:
        return _GITIGNORE_CACHE[repo_key]

    gitignore_path = repo_root / ".gitignore"
    if not gitignore_path.is_file():
        _GITIGNORE_CACHE[repo_key] = None
        return None

    try:
        with open(gitignore_path, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()
        spec = pathspec.PathSpec.from_lines("gitignore", lines)
        _GITIGNORE_CACHE[repo_key] = spec
        return spec
    except Exception:
        _GITIGNORE_CACHE[repo_key] = None
        return None


def clear_gitignore_cache(repo_root: Path | None = None) -> None:
    """Clear cached gitignore specifications."""
    if repo_root:
        _GITIGNORE_CACHE.pop(str(repo_root.resolve()), None)
    else:
        _GITIGNORE_CACHE.clear()


def is_binary_file(file_path: Path) -> bool:
    """Inspect the first 1024 bytes of a file to check for null bytes or decoding failures."""
    if not file_path.is_file():
        return False
    try:
        with open(file_path, "rb") as f:
            chunk = f.read(1024)
        if b"\x00" in chunk:
            return True
        chunk.decode("utf-8")
        return False
    except UnicodeDecodeError:
        return True
    except Exception:
        return True


def should_index(
    file_path: Path,
    repo_root: Path,
    max_size_kb: int | None = None,
) -> bool:
    """Shared filter function deciding whether a file should be indexed, read, or searched.

    Filters across multiple layers:
      1. Ignored directory denylist (.git, node_modules, etc.)
      2. .gitignore matching rules
      3. Extension allowlist (.py, .ts, .md, etc.)
      4. Minified / lockfile exclusion (*.min.js, package-lock.json)
      5. File size ceiling (default: 200 KB)
      6. Binary detection (null bytes / decode errors)

    Args:
        file_path: The Path of the target file or directory.
        repo_root: The root Path of the repository.
        max_size_kb: Optional file size ceiling in KB (defaults to settings.max_file_size_kb).

    Returns:
        True if the file is eligible for indexing/tools, False otherwise.
    """
    resolved_root = repo_root.resolve()
    resolved_file = file_path.resolve()

    if not resolved_file.is_relative_to(resolved_root):
        return False

    relative_parts = resolved_file.relative_to(resolved_root).parts

    # 1. Directory Denylist
    for part in relative_parts[:-1]:  # all parent folder names
        if part in IGNORED_DIRECTORIES or part.startswith("."):
            return False

    # If it's a directory, check if directory name itself is ignored
    if resolved_file.is_dir():
        return resolved_file.name not in IGNORED_DIRECTORIES and not resolved_file.name.startswith(".")

    # If filename starts with a hidden dot (e.g. .DS_Store, .env)
    filename = resolved_file.name
    if filename.startswith("."):
        return False

    # 2. .gitignore rules
    spec = load_gitignore_spec(resolved_root)
    if spec:
        rel_path_str = "/".join(relative_parts)
        if spec.match_file(rel_path_str):
            return False

    # 3. Filename denylist & minified files
    lower_name = filename.lower()
    if lower_name in EXCLUDED_FILENAMES:
        return False
    if lower_name.endswith(".min.js") or lower_name.endswith(".min.css") or lower_name.endswith(".map"):
        return False

    # 4. Extension or standard filename allowlist
    suffix = resolved_file.suffix.lower()
    if lower_name not in ALLOWED_FILENAMES and suffix not in ALLOWED_EXTENSIONS:
        return False

    # 5. File size ceiling
    size_cap = (max_size_kb if max_size_kb is not None else settings.max_file_size_kb) * 1024
    try:
        stat = resolved_file.stat()
        if stat.st_size > size_cap or stat.st_size == 0:
            return False
    except OSError:
        return False

    # 6. Binary check
    if is_binary_file(resolved_file):
        return False

    return True


def filter_repository_files(
    repo_root: Path,
    max_budget_kb: int | None = None,
) -> list[Path]:
    """Crawl a repository and return all eligible files ordered by priority and budget.

    Prioritizes top-level documentation (README, CONTRIBUTING) and primary source directories
    (src/, app/, lib/) before utility/test files, keeping total size within max_budget_kb.
    """
    resolved_root = repo_root.resolve()
    budget_bytes = (max_budget_kb if max_budget_kb is not None else settings.max_repo_budget_kb) * 1024

    all_eligible: list[Path] = []
    for item in resolved_root.rglob("*"):
        if item.is_file() and should_index(item, resolved_root):
            all_eligible.append(item)

    # Priority sorting: root docs first, then src/lib/app, then others
    def sort_key(p: Path) -> tuple[int, str]:
        rel = p.relative_to(resolved_root)
        parts = rel.parts
        name = p.name.lower()
        if len(parts) == 1 and ("readme" in name or "contributing" in name or "license" in name):
            return (0, str(rel))
        if len(parts) > 1 and parts[0] in ("src", "app", "lib", "core", "pkg"):
            return (1, str(rel))
        return (2, str(rel))

    all_eligible.sort(key=sort_key)

    # Apply total budget ceiling
    budgeted_files: list[Path] = []
    accumulated_bytes = 0
    for file_path in all_eligible:
        try:
            size = file_path.stat().st_size
            if accumulated_bytes + size <= budget_bytes:
                budgeted_files.append(file_path)
                accumulated_bytes += size
        except OSError:
            continue

    return budgeted_files
