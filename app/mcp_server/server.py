"""Official FastMCP server definition registering read-only repository tools."""

import app.core.win_fix  # Windows pywin32 DLL registration
from typing import Any, Callable
from mcp.server.fastmcp import FastMCP
from app.mcp_server.tools.tool_tree import get_tree as _get_tree
from app.mcp_server.tools.tool_grep import grep_search as _grep_search
from app.mcp_server.tools.tool_read import read_file as _read_file
from app.mcp_server.tools.tool_outline import get_file_outline as _get_file_outline
from app.mcp_server.tools.tool_semantic import semantic_search as _semantic_search

# Initialize the FastMCP server instance
mcp_server = FastMCP(
    name="RepoChat Tools",
)

# Registry dictionary mapping tool names to callable functions for direct in-process execution
TOOL_REGISTRY: dict[str, Callable[..., str]] = {
    "get_tree": _get_tree,
    "grep_search": _grep_search,
    "read_file": _read_file,
    "get_file_outline": _get_file_outline,
    "semantic_search": _semantic_search,
}


@mcp_server.tool()
def get_tree(repo_id: str, subpath: str = "", max_depth: int = 4) -> str:
    """Generate an indented ASCII file tree of a repository with sizes and budgets."""
    return _get_tree(repo_id=repo_id, subpath=subpath, max_depth=max_depth)


@mcp_server.tool()
def grep_search(
    repo_id: str,
    pattern: str,
    subpath: str = "",
    case_sensitive: bool = True,
    max_results: int = 50,
) -> str:
    """Search for a regex or literal string across eligible files, capped to 50 results."""
    return _grep_search(
        repo_id=repo_id,
        pattern=pattern,
        subpath=subpath,
        case_sensitive=case_sensitive,
        max_results=max_results,
    )


@mcp_server.tool()
def read_file(
    repo_id: str,
    file_path: str,
    start_line: int = 1,
    end_line: int = 200,
) -> str:
    """Read a bounded line range from a text file with line numbers and truncation hints."""
    return _read_file(
        repo_id=repo_id,
        file_path=file_path,
        start_line=start_line,
        end_line=end_line,
    )


@mcp_server.tool()
def get_file_outline(repo_id: str, file_path: str) -> str:
    """Extract structural symbols (classes, functions, markdown headers) with line numbers."""
    return _get_file_outline(repo_id=repo_id, file_path=file_path)


@mcp_server.tool()
def semantic_search(repo_id: str, query: str, top_k: int = 5) -> str:
    """Search indexed code vectors semantically by natural language concept or query."""
    return _semantic_search(repo_id=repo_id, query=query, top_k=top_k)


def execute_tool(name: str, arguments: dict[str, Any]) -> str:
    """Execute a registered tool by name with arguments.

    Args:
        name: The registered tool name (e.g. 'read_file').
        arguments: Keyword arguments dict passed to the tool function.

    Returns:
        String result of the tool execution.
    """
    if name not in TOOL_REGISTRY:
        return f"Error: Unknown tool '{name}'. Available tools: {list(TOOL_REGISTRY.keys())}"
    try:
        handler = TOOL_REGISTRY[name]
        return handler(**arguments)
    except Exception as e:
        return f"Error executing tool '{name}': {type(e).__name__} - {e}"


def get_tool_definitions() -> list[dict[str, Any]]:
    """Return JSON-schema tool definitions suitable for LLM function calling (Gemini & Groq)."""
    return [
        {
            "name": "get_tree",
            "description": "Explores the repository directory structure, returning an indented file tree with sizes.",
            "parameters": {
                "type": "object",
                "properties": {
                    "repo_id": {
                        "type": "string",
                        "description": "The repository identifier.",
                    },
                    "subpath": {
                        "type": "string",
                        "description": "Optional subdirectory to explore (e.g. 'src' or 'docs').",
                    },
                    "max_depth": {
                        "type": "integer",
                        "description": "Maximum directory nesting depth to explore (default 4).",
                    },
                },
                "required": ["repo_id"],
            },
        },
        {
            "name": "grep_search",
            "description": "Searches for a regex pattern or exact string across eligible files in the repository. Returns line numbers and contents.",
            "parameters": {
                "type": "object",
                "properties": {
                    "repo_id": {
                        "type": "string",
                        "description": "The repository identifier.",
                    },
                    "pattern": {
                        "type": "string",
                        "description": "Regular expression or literal text to search.",
                    },
                    "subpath": {
                        "type": "string",
                        "description": "Optional subdirectory to narrow the search.",
                    },
                    "case_sensitive": {
                        "type": "boolean",
                        "description": "Whether search is case-sensitive (default true).",
                    },
                },
                "required": ["repo_id", "pattern"],
            },
        },
        {
            "name": "read_file",
            "description": "Reads lines from a file with line numbers. Range bounded to ~250 lines max per call.",
            "parameters": {
                "type": "object",
                "properties": {
                    "repo_id": {
                        "type": "string",
                        "description": "The repository identifier.",
                    },
                    "file_path": {
                        "type": "string",
                        "description": "Relative path to the file inside the repository.",
                    },
                    "start_line": {
                        "type": "integer",
                        "description": "1-based starting line number (default 1).",
                    },
                    "end_line": {
                        "type": "integer",
                        "description": "1-based ending line number (default 200).",
                    },
                },
                "required": ["repo_id", "file_path"],
            },
        },
        {
            "name": "get_file_outline",
            "description": "Extracts the high-level outline (classes, functions, methods, headings) with line numbers.",
            "parameters": {
                "type": "object",
                "properties": {
                    "repo_id": {
                        "type": "string",
                        "description": "The repository identifier.",
                    },
                    "file_path": {
                        "type": "string",
                        "description": "Relative path to the file inside the repository.",
                    },
                },
                "required": ["repo_id", "file_path"],
            },
        },
        {
            "name": "semantic_search",
            "description": "Performs semantic similarity search across indexed code vectors using natural language queries. Returns code chunks with exact file paths, line ranges, and symbol names. Status-aware: informs you if indexing is still in progress.",
            "parameters": {
                "type": "object",
                "properties": {
                    "repo_id": {
                        "type": "string",
                        "description": "The repository identifier.",
                    },
                    "query": {
                        "type": "string",
                        "description": "Natural language query describing what code or concept to search for.",
                    },
                    "top_k": {
                        "type": "integer",
                        "description": "Maximum number of semantically relevant code chunks to return (default 5).",
                    },
                },
                "required": ["repo_id", "query"],
            },
        },
    ]


if __name__ == "__main__":
    # Runs the stdio MCP server transport
    mcp_server.run()
