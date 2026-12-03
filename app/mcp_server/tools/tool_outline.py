"""MCP Tool: get_file_outline - Generates structural symbol outlines of files without reading full contents."""

import ast
import re
from pathlib import Path
from app.config import settings
from app.core.security import ensure_non_sensitive_repo_file, safe_resolve
from app.core.file_filter import is_binary_file


def _get_python_outline(content: str) -> list[str]:
    """Extract classes and functions from Python source code using the AST module."""
    outlines: list[str] = []
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return _get_regex_outline(content)

    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            outlines.append(f"Line {node.lineno:4d}: class {node.name}")
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    prefix = "async def" if isinstance(item, ast.AsyncFunctionDef) else "def"
                    outlines.append(f"Line {item.lineno:4d}:   {prefix} {item.name}()")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
            outlines.append(f"Line {node.lineno:4d}: {prefix} {node.name}()")

    return outlines


def _get_markdown_outline(content: str) -> list[str]:
    """Extract markdown header hierarchy."""
    outlines: list[str] = []
    for idx, line in enumerate(content.splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("#"):
            outlines.append(f"Line {idx:4d}: {stripped}")
    return outlines


def _get_regex_outline(content: str) -> list[str]:
    """Fallback regex extractor for JavaScript, TypeScript, Go, Rust, and other languages."""
    outlines: list[str] = []
    pattern = re.compile(
        r"^(?:\s*(?:export\s+|public\s+|private\s+|protected\s+|async\s+)*)"
        r"(class|interface|type|enum|function|fn|def|func|struct|trait|impl)\s+([a-zA-Z0-9_]+)",
        re.MULTILINE,
    )
    for idx, line in enumerate(content.splitlines(), start=1):
        match = pattern.match(line)
        if match:
            kind, name = match.groups()
            outlines.append(f"Line {idx:4d}: {kind} {name}")
    return outlines


def get_file_outline(repo_id: str, file_path: str) -> str:
    """Generate a high-level symbol outline (classes, functions, headings) with line numbers.

    Allows the agent to quickly understand the structure and location of key components
    in large files without exhausting token limits.

    Args:
        repo_id: The repository identifier.
        file_path: Relative path to the file inside the repository.

    Returns:
        A list of symbols, types, and their respective line numbers.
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
        return f"Error: Path '{file_path}' is a directory. Use get_tree instead."

    if is_binary_file(target):
        return f"Error: File '{file_path}' appears to be binary."

    try:
        with open(target, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
    except Exception as e:
        return f"Error reading file '{file_path}': {e}"

    ext = target.suffix.lower()
    if ext == ".py":
        outlines = _get_python_outline(content)
    elif ext in (".md", ".markdown") or target.name.lower().startswith("readme"):
        outlines = _get_markdown_outline(content)
    else:
        outlines = _get_regex_outline(content)

    if not outlines:
        total_lines = len(content.splitlines())
        return f"No top-level symbols or headers identified in '{file_path}' ({total_lines} lines total)."

    header = f"=== Outline for: {file_path} ({len(outlines)} symbols found) ==="
    result = header + "\n" + "\n".join(outlines)

    if len(result) > settings.max_tool_output_chars:
        result = result[: settings.max_tool_output_chars] + "\n[OUTLINE TRUNCATED DUE TO SIZE LIMIT]"

    return result
