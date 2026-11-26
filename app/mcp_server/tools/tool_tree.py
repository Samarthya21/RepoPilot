"""MCP Tool: get_tree - Explores repository hierarchy with filtering and budget caps."""

from pathlib import Path
from app.config import settings
from app.core.security import safe_resolve
from app.core.file_filter import should_index


def get_tree(repo_id: str, subpath: str = "", max_depth: int = 4) -> str:
    """Generate a clean, filtered ASCII file tree of a repository or subdirectory.

    Args:
        repo_id: The repository identifier.
        subpath: Optional subdirectory path inside the repository to inspect.
        max_depth: Maximum recursion depth (default 4).

    Returns:
        A formatted directory hierarchy string with file counts and truncation notices.
    """
    try:
        target_dir = safe_resolve(repo_id, subpath)
        repo_root = safe_resolve(repo_id, "")
    except Exception as e:
        return f"Security Error: {e}"

    if not target_dir.exists():
        return f"Error: Directory '{subpath}' does not exist in repository '{repo_id}'."

    if not target_dir.is_dir():
        return f"Error: Path '{subpath}' is a file, not a directory."

    output_lines: list[str] = [f"📁 {repo_id}/{subpath.strip('/')}" if subpath else f"📁 {repo_id}"]
    max_entries = 200
    entries_count = 0
    truncated = False

    def walk_dir(current_dir: Path, prefix: str = "", current_depth: int = 1):
        nonlocal entries_count, truncated
        if current_depth > max_depth or truncated:
            return

        try:
            items = sorted(
                list(current_dir.iterdir()),
                key=lambda p: (not p.is_dir(), p.name.lower())
            )
        except OSError as e:
            output_lines.append(f"{prefix}└── [Permission Denied: {e}]")
            return

        # Filter items according to should_index
        valid_items: list[Path] = []
        for item in items:
            if item.is_dir():
                # Only explore directories that aren't strictly ignored
                if should_index(item, repo_root):
                    valid_items.append(item)
            else:
                if should_index(item, repo_root):
                    valid_items.append(item)

        total_items = len(valid_items)
        for idx, item in enumerate(valid_items):
            if entries_count >= max_entries:
                truncated = True
                return

            is_last = (idx == total_items - 1)
            connector = "└── " if is_last else "├── "
            child_prefix = prefix + ("    " if is_last else "│   ")

            if item.is_dir():
                output_lines.append(f"{prefix}{connector}📁 {item.name}/")
                entries_count += 1
                walk_dir(item, child_prefix, current_depth + 1)
            else:
                try:
                    size_kb = item.stat().st_size / 1024
                    output_lines.append(f"{prefix}{connector}📄 {item.name} ({size_kb:.1f} KB)")
                except OSError:
                    output_lines.append(f"{prefix}{connector}📄 {item.name}")
                entries_count += 1

    walk_dir(target_dir)

    result = "\n".join(output_lines)
    if truncated:
        result += f"\n\n[TRUNCATED: Showing first {max_entries} items. Use subpath parameter to inspect specific subdirectories]"

    # Cap character output if needed
    if len(result) > settings.max_tool_output_chars:
        result = result[: settings.max_tool_output_chars] + "\n[OUTPUT TRUNCATED DUE TO SIZE LIMIT]"

    return result
