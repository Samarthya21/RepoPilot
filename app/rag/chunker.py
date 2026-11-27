"""AST-based and fallback code chunking engine for repository indexing."""

import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from app.config import settings

logger = logging.getLogger(__name__)

# Map file extensions to Tree-sitter language names
EXTENSION_TO_LANGUAGE: dict[str, str] = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".cc": "cpp",
    ".rb": "ruby",
    ".json": "json",
    ".html": "html",
    ".css": "css",
}

# Relevant structural AST node types per language
STRUCTURAL_NODE_TYPES: set[str] = {
    # Functions and methods
    "function_definition",
    "async_function_definition",
    "function_declaration",
    "method_definition",
    "method_declaration",
    "arrow_function",
    "function_item",
    "constructor_declaration",
    # Classes, types, and structs
    "class_definition",
    "class_declaration",
    "interface_declaration",
    "type_declaration",
    "type_alias_declaration",
    "struct_item",
    "impl_item",
    "trait_item",
    "class_specifier",
    "struct_specifier",
}


@dataclass
class CodeChunk:
    """Represents a coherent, semantically bounded slice of code or documentation."""

    chunk_id: str
    repo_id: str
    file_path: str
    start_line: int
    end_line: int
    language: str
    symbol_name: str
    content: str
    embedded_text: str

    def to_metadata(self) -> dict[str, Any]:
        """Convert chunk attributes to vector store metadata."""
        return {
            "chunk_id": self.chunk_id,
            "repo_id": self.repo_id,
            "file_path": self.file_path,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "language": self.language,
            "symbol_name": self.symbol_name,
        }


def generate_chunk_id(
    repo_id: str,
    file_path: str,
    start_line: int,
    end_line: int,
    content: str,
) -> str:
    """Generate a deterministic 24-character hex ID for idempotent upserting.

    Format: SHA256(repo_id:file_path:start_line:end_line:SHA256(content)[:16])[:24]
    """
    content_hash = hashlib.sha256(content.encode("utf-8", errors="replace")).hexdigest()[:16]
    key_str = f"{repo_id}:{file_path}:{start_line}:{end_line}:{content_hash}"
    return hashlib.sha256(key_str.encode("utf-8")).hexdigest()[:24]


def format_embedded_text(file_path: str, symbol_name: str, content: str) -> str:
    """Prefix chunk content with contextual metadata to guide semantic embedding models."""
    header = f"File: {file_path} | Symbol: {symbol_name}\n"
    return header + content


_TSLP_INITIALIZED = False


def _ensure_tslp_initialized() -> None:
    """Ensure Tree-sitter language pack is initialized with the local cache directory."""
    global _TSLP_INITIALIZED
    if _TSLP_INITIALIZED:
        return
    try:
        import tree_sitter_language_pack as tslp
        from tree_sitter_language_pack.options import PackConfig

        cache_dir = (settings.data_dir / "tree_sitter_cache").resolve()
        cache_dir.mkdir(parents=True, exist_ok=True)
        tslp.init(PackConfig(cache_dir=str(cache_dir)))
        _TSLP_INITIALIZED = True
    except Exception as e:
        logger.warning("Could not initialize tree-sitter language pack cache: %s", e)


def _split_large_chunk(
    repo_id: str,
    file_path: str,
    language: str,
    symbol_name: str,
    lines: list[str],
    base_start_line: int,
    max_chunk_chars: int = 1500,
    overlap_lines: int = 5,
) -> list[CodeChunk]:
    """Split oversized code blocks into overlapping sub-chunks."""
    chunks: list[CodeChunk] = []
    current_lines: list[str] = []
    current_chars = 0
    slice_start = base_start_line
    part_idx = 1

    for idx, line in enumerate(lines):
        line_len = len(line) + 1
        if current_chars + line_len > max_chunk_chars and current_lines:
            slice_end = slice_start + len(current_lines) - 1
            chunk_content = "\n".join(current_lines)
            part_name = f"{symbol_name} (part {part_idx})"
            chunk_id = generate_chunk_id(repo_id, file_path, slice_start, slice_end, chunk_content)
            embedded = format_embedded_text(file_path, part_name, chunk_content)
            chunks.append(
                CodeChunk(
                    chunk_id=chunk_id,
                    repo_id=repo_id,
                    file_path=file_path,
                    start_line=slice_start,
                    end_line=slice_end,
                    language=language,
                    symbol_name=part_name,
                    content=chunk_content,
                    embedded_text=embedded,
                )
            )
            part_idx += 1
            # Keep overlap lines
            if overlap_lines > 0 and len(current_lines) > overlap_lines:
                overlap = current_lines[-overlap_lines:]
                current_lines = list(overlap)
                current_chars = sum(len(l) + 1 for l in current_lines)
                slice_start = slice_end - overlap_lines + 1
            else:
                current_lines = []
                current_chars = 0
                slice_start = base_start_line + idx

        current_lines.append(line)
        current_chars += line_len

    if current_lines:
        slice_end = slice_start + len(current_lines) - 1
        chunk_content = "\n".join(current_lines)
        part_name = f"{symbol_name} (part {part_idx})" if part_idx > 1 else symbol_name
        chunk_id = generate_chunk_id(repo_id, file_path, slice_start, slice_end, chunk_content)
        embedded = format_embedded_text(file_path, part_name, chunk_content)
        chunks.append(
            CodeChunk(
                chunk_id=chunk_id,
                repo_id=repo_id,
                file_path=file_path,
                start_line=slice_start,
                end_line=slice_end,
                language=language,
                symbol_name=part_name,
                content=chunk_content,
                embedded_text=embedded,
            )
        )

    return chunks


def chunk_markdown(
    content: str,
    repo_id: str,
    file_path: str,
    max_chunk_chars: int = 1500,
) -> list[CodeChunk]:
    """Chunk Markdown and plaintext documents using header hierarchy."""
    lines = content.splitlines()
    if not lines:
        return []

    sections: list[tuple[str, int, list[str]]] = []  # (header, start_line, lines)
    current_header = "Header"
    current_start = 1
    current_lines: list[str] = []

    for idx, line in enumerate(lines, start=1):
        stripped = line.strip()
        if stripped.startswith("#"):
            if current_lines:
                sections.append((current_header, current_start, current_lines))
                current_lines = []
            current_header = stripped
            current_start = idx
            current_lines.append(line)
        else:
            current_lines.append(line)

    if current_lines:
        sections.append((current_header, current_start, current_lines))

    chunks: list[CodeChunk] = []
    for header, start_line, sec_lines in sections:
        sec_text = "\n".join(sec_lines)
        if len(sec_text) > max_chunk_chars:
            sub_chunks = _split_large_chunk(
                repo_id=repo_id,
                file_path=file_path,
                language="markdown",
                symbol_name=header,
                lines=sec_lines,
                base_start_line=start_line,
                max_chunk_chars=max_chunk_chars,
            )
            chunks.extend(sub_chunks)
        else:
            end_line = start_line + len(sec_lines) - 1
            chunk_id = generate_chunk_id(repo_id, file_path, start_line, end_line, sec_text)
            embedded = format_embedded_text(file_path, header, sec_text)
            chunks.append(
                CodeChunk(
                    chunk_id=chunk_id,
                    repo_id=repo_id,
                    file_path=file_path,
                    start_line=start_line,
                    end_line=end_line,
                    language="markdown",
                    symbol_name=header,
                    content=sec_text,
                    embedded_text=embedded,
                )
            )

    return chunks


def chunk_recursive_lines(
    content: str,
    repo_id: str,
    file_path: str,
    language: str = "text",
    max_chunk_chars: int = 1200,
    overlap_lines: int = 5,
) -> list[CodeChunk]:
    """Fallback chunker splitting content by line groups with overlap."""
    lines = content.splitlines()
    if not lines:
        return []
    return _split_large_chunk(
        repo_id=repo_id,
        file_path=file_path,
        language=language,
        symbol_name="content",
        lines=lines,
        base_start_line=1,
        max_chunk_chars=max_chunk_chars,
        overlap_lines=overlap_lines,
    )


def chunk_with_treesitter(
    content: str,
    repo_id: str,
    file_path: str,
    language: str,
    max_chunk_chars: int = 1500,
) -> list[CodeChunk]:
    """Extract AST functions, classes, and top-level symbols using Tree-sitter."""
    _ensure_tslp_initialized()
    import tree_sitter_language_pack as tslp

    try:
        parser = tslp.get_parser(language)
    except Exception as e:
        logger.debug("Tree-sitter parser not available for %s: %s", language, e)
        return chunk_recursive_lines(content, repo_id, file_path, language=language)

    code_bytes = content.encode("utf-8", errors="replace")
    tree = parser.parse(code_bytes)
    root = tree.root_node

    if root is None or not root.children:
        return chunk_recursive_lines(content, repo_id, file_path, language=language)

    chunks: list[CodeChunk] = []
    lines = content.splitlines()

    # Walk top-level children
    last_end_line = 0

    for child in root.children:
        node_type = child.type
        start_line = child.start_point[0] + 1
        end_line = child.end_point[0] + 1

        # Check for preamble / module imports before first symbol
        if start_line > last_end_line + 1 and last_end_line == 0:
            preamble_lines = lines[0 : start_line - 1]
            preamble_content = "\n".join(preamble_lines).strip()
            if preamble_content and len(preamble_content) > 20:
                p_end = start_line - 1
                chunks.append(
                    CodeChunk(
                        chunk_id=generate_chunk_id(repo_id, file_path, 1, p_end, preamble_content),
                        repo_id=repo_id,
                        file_path=file_path,
                        start_line=1,
                        end_line=p_end,
                        language=language,
                        symbol_name="module_preamble",
                        content=preamble_content,
                        embedded_text=format_embedded_text(file_path, "module_preamble", preamble_content),
                    )
                )

        if node_type in STRUCTURAL_NODE_TYPES:
            # Extract symbol name
            name_node = child.child_by_field_name("name")
            symbol_name = name_node.text.decode("utf-8", errors="replace") if name_node else node_type

            # Check if this class has methods to split
            if "class" in node_type or "impl" in node_type:
                body_node = child.child_by_field_name("body")
                methods_found = False
                if body_node:
                    for member in body_node.children:
                        if member.type in STRUCTURAL_NODE_TYPES:
                            methods_found = True
                            m_name_node = member.child_by_field_name("name")
                            m_name = (
                                m_name_node.text.decode("utf-8", errors="replace")
                                if m_name_node
                                else member.type
                            )
                            full_sym = f"{symbol_name}.{m_name}"
                            m_start = member.start_point[0] + 1
                            m_end = member.end_point[0] + 1
                            m_lines = lines[m_start - 1 : m_end]
                            m_content = "\n".join(m_lines)

                            if len(m_content) > max_chunk_chars:
                                chunks.extend(
                                    _split_large_chunk(
                                        repo_id,
                                        file_path,
                                        language,
                                        full_sym,
                                        m_lines,
                                        m_start,
                                        max_chunk_chars,
                                    )
                                )
                            elif len(m_content.strip()) > 10:
                                cid = generate_chunk_id(repo_id, file_path, m_start, m_end, m_content)
                                chunks.append(
                                    CodeChunk(
                                        chunk_id=cid,
                                        repo_id=repo_id,
                                        file_path=file_path,
                                        start_line=m_start,
                                        end_line=m_end,
                                        language=language,
                                        symbol_name=full_sym,
                                        content=m_content,
                                        embedded_text=format_embedded_text(file_path, full_sym, m_content),
                                    )
                                )
                if not methods_found:
                    # Treat class as a whole chunk
                    class_lines = lines[start_line - 1 : end_line]
                    class_content = "\n".join(class_lines)
                    if len(class_content) > max_chunk_chars:
                        chunks.extend(
                            _split_large_chunk(
                                repo_id,
                                file_path,
                                language,
                                symbol_name,
                                class_lines,
                                start_line,
                                max_chunk_chars,
                            )
                        )
                    else:
                        cid = generate_chunk_id(repo_id, file_path, start_line, end_line, class_content)
                        chunks.append(
                            CodeChunk(
                                chunk_id=cid,
                                repo_id=repo_id,
                                file_path=file_path,
                                start_line=start_line,
                                end_line=end_line,
                                language=language,
                                symbol_name=symbol_name,
                                content=class_content,
                                embedded_text=format_embedded_text(file_path, symbol_name, class_content),
                            )
                        )
            else:
                # Standalone function or item
                func_lines = lines[start_line - 1 : end_line]
                func_content = "\n".join(func_lines)
                if len(func_content) > max_chunk_chars:
                    chunks.extend(
                        _split_large_chunk(
                            repo_id,
                            file_path,
                            language,
                            symbol_name,
                            func_lines,
                            start_line,
                            max_chunk_chars,
                        )
                    )
                elif len(func_content.strip()) > 10:
                    cid = generate_chunk_id(repo_id, file_path, start_line, end_line, func_content)
                    chunks.append(
                        CodeChunk(
                            chunk_id=cid,
                            repo_id=repo_id,
                            file_path=file_path,
                            start_line=start_line,
                            end_line=end_line,
                            language=language,
                            symbol_name=symbol_name,
                            content=func_content,
                            embedded_text=format_embedded_text(file_path, symbol_name, func_content),
                        )
                    )

        last_end_line = max(last_end_line, end_line)

    # If no structural chunks were extracted (e.g., config script or script without defs)
    if not chunks:
        return chunk_recursive_lines(content, repo_id, file_path, language=language)

    return chunks


def chunk_file(
    file_path: Path,
    repo_root: Path,
    repo_id: str,
    max_chunk_chars: int = 1500,
) -> list[CodeChunk]:
    """Dispatch file chunking based on extension and document type.

    Args:
        file_path: Target file path on disk.
        repo_root: Repository root path for calculating relative paths.
        repo_id: Repository identifier.
        max_chunk_chars: Maximum character limit per chunk before recursive splitting.

    Returns:
        List of structured, context-prefixed CodeChunk objects.
    """
    rel_path = file_path.resolve().relative_to(repo_root.resolve()).as_posix()

    try:
        content = file_path.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        logger.warning("Could not read file %s for chunking: %s", file_path, e)
        return []

    if not content.strip():
        return []

    suffix = file_path.suffix.lower()
    filename_lower = file_path.name.lower()

    # Markdown and plain text documentation
    if (
        suffix in (".md", ".markdown", ".txt", ".rst")
        or filename_lower.startswith("readme")
        or filename_lower.startswith("contributing")
        or filename_lower.startswith("license")
    ):
        return chunk_markdown(content, repo_id, rel_path, max_chunk_chars=max_chunk_chars)

    # Tree-sitter supported programming languages
    if suffix in EXTENSION_TO_LANGUAGE:
        language = EXTENSION_TO_LANGUAGE[suffix]
        try:
            return chunk_with_treesitter(
                content,
                repo_id,
                rel_path,
                language=language,
                max_chunk_chars=max_chunk_chars,
            )
        except Exception as e:
            logger.warning("Tree-sitter parse error for %s (%s): %s. Falling back.", rel_path, language, e)
            return chunk_recursive_lines(content, repo_id, rel_path, language=language)

    # Fallback for other text / config formats
    return chunk_recursive_lines(content, repo_id, rel_path, language="text")
