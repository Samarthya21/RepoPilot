"""MCP Tool: read_file - Safe, line-numbered file reading with range limits and truncation notices."""

from pathlib import Path
from app.config import settings
from app.core.security import ensure_non_sensitive_repo_file, safe_resolve
from app.core.file_filter import is_binary_file


def read_file(
    repo_id: str,
    file_path: str,
    start_line: int = 1,
    end_line: int = 200,
) -> str:
    """Read a specific line range from a text file within a repository.

    Outputs formatted line numbers, enforces maximum line-range boundaries (~250 lines),
    caps total characters, and includes helpful continuation instructions if truncated.

    Args:
        repo_id: The repository identifier.
        file_path: Relative path to the file inside the repository.
        start_line: The 1-based start line number (default 1).
        end_line: The 1-based end line number (default 200).

    Returns:
        Formatted file content with line numbers and truncation messages.
    """
    try:
        repo_root = safe_resolve(repo_id, "")
        target = safe_resolve(repo_id, file_path)
        ensure_non_sensitive_repo_file(target, repo_root)
    except Exception as e:
        return f"Security Error: {e}"

    if not target.exists():
        return f"Error: File '{file_path}' does not exist in repository '{repo_id}'."

    if target.is_dir():
        return f"Error: Path '{file_path}' is a directory. Use get_tree or get_file_outline instead."

    if is_binary_file(target):
        return f"Error: File '{file_path}' appears to be binary and cannot be read as text."

    # Validate and clamp line bounds
    if start_line < 1:
        start_line = 1

    max_lines_allowed = settings.max_read_lines
    requested_span = end_line - start_line + 1

    if requested_span > max_lines_allowed:
        end_line = start_line + max_lines_allowed - 1
        range_clamped = True
    else:
        range_clamped = False

    try:
        with open(target, "r", encoding="utf-8", errors="replace") as f:
            all_lines = f.readlines()
    except Exception as e:
        return f"Error reading file '{file_path}': {e}"

    total_lines = len(all_lines)
    if total_lines == 0:
        return f"[File '{file_path}' is empty (0 lines)]"

    if start_line > total_lines:
        return (
            f"Error: Requested start_line ({start_line}) exceeds total lines in file "
            f"({total_lines} lines total)."
        )

    actual_end = min(end_line, total_lines)
    selected_lines = all_lines[start_line - 1 : actual_end]

    formatted_lines: list[str] = [f"=== File: {file_path} (Lines {start_line}-{actual_end} of {total_lines}) ==="]
    
    # Calculate padding width for line numbers
    pad_width = max(len(str(actual_end)), 3)
    for idx, line in enumerate(selected_lines, start=start_line):
        clean_content = line.rstrip("\r\n")
        formatted_lines.append(f"{idx:{pad_width}d} | {clean_content}")

    # Add truncation hint if there are more lines left in the file
    if actual_end < total_lines:
        next_start = actual_end + 1
        formatted_lines.append(
            f"\n[TRUNCATED: Showing lines {start_line}-{actual_end} of {total_lines}. "
            f"Call read_file(repo_id='{repo_id}', file_path='{file_path}', start_line={next_start}, end_line={min(next_start + max_lines_allowed - 1, total_lines)}) to continue reading]"
        )

    result = "\n".join(formatted_lines)

    # Hard character limit
    if len(result) > settings.max_tool_output_chars:
        result = result[: settings.max_tool_output_chars] + "\n\n[OUTPUT TRUNCATED DUE TO SIZE LIMIT (~20KB)]"

    return result
