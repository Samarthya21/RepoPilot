"""MCP Tool: grep_search - Fast, safe regex search across eligible repository files."""

import re
from pathlib import Path
from app.config import settings
from app.core.security import safe_resolve
from app.core.file_filter import should_index


def grep_search(
    repo_id: str,
    pattern: str,
    subpath: str = "",
    case_sensitive: bool = True,
    max_results: int | None = None,
) -> str:
    """Search for a regular expression pattern across eligible files in a repository.

    Args:
        repo_id: The repository identifier.
        pattern: The regular expression or literal string pattern to search.
        subpath: Optional subdirectory or file path to restrict the search.
        case_sensitive: Whether the search should be case sensitive (default True).
        max_results: Maximum number of matching lines to return (defaults to settings.max_grep_matches).

    Returns:
        A formatted string of matching lines with file paths and line numbers,
        or a notification message if no matches were found or results were capped.
    """
    if not pattern:
        return "Error: Search pattern cannot be empty."

    limit = max_results if max_results is not None else settings.max_grep_matches
    try:
        target = safe_resolve(repo_id, subpath)
        repo_root = safe_resolve(repo_id, "")
    except Exception as e:
        return f"Security Error: {e}"

    if not target.exists():
        return f"Error: Target path '{subpath}' does not exist in repository '{repo_id}'."

    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        compiled_regex = re.compile(pattern, flags)
    except re.error as e:
        return f"Error: Invalid regular expression pattern: {e}"

    # Collect candidate files
    files_to_search: list[Path] = []
    if target.is_file():
        if should_index(target, repo_root):
            files_to_search.append(target)
    else:
        for p in target.rglob("*"):
            if p.is_file() and should_index(p, repo_root):
                files_to_search.append(p)

    matches: list[str] = []
    total_matches = 0

    for file_path in files_to_search:
        rel_path = file_path.relative_to(repo_root).as_posix()
        try:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                for line_idx, line in enumerate(f, start=1):
                    if compiled_regex.search(line):
                        total_matches += 1
                        if len(matches) < limit:
                            clean_line = line.rstrip("\r\n")
                            # Truncate overly long single lines to keep output clean
                            if len(clean_line) > 200:
                                clean_line = clean_line[:197] + "..."
                            matches.append(f"{rel_path}:{line_idx}: {clean_line}")
        except Exception:
            continue

    if not matches:
        return f"No matches found for pattern '{pattern}' in repository '{repo_id}'."

    result = "\n".join(matches)
    if total_matches > limit:
        result += f"\n\n[Found {total_matches} matches. Truncated to {limit}. Please narrow your search pattern or specify a subpath]"

    if len(result) > settings.max_tool_output_chars:
        result = result[: settings.max_tool_output_chars] + "\n[OUTPUT TRUNCATED DUE TO SIZE LIMIT]"

    return result
