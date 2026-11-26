"""Custom domain exceptions for RepoChat."""


class RepoChatError(Exception):
    """Base exception for all domain-specific errors in RepoChat."""
    pass


class RepoSecurityError(RepoChatError):
    """Raised when an operation violates security boundaries."""
    pass


class PathEscapeError(RepoSecurityError):
    """Raised when a path attempts directory traversal outside the repo root."""
    pass


class InvalidRepoIdError(RepoSecurityError):
    """Raised when a repo_id contains invalid characters or traversal attempts."""
    pass


class FileAccessError(RepoChatError):
    """Raised when reading or accessing a file fails."""
    pass


class FileSizeExceededError(FileAccessError):
    """Raised when a file exceeds the allowed size cap."""
    pass


class BinaryFileError(FileAccessError):
    """Raised when an operation attempts to read binary content as text."""
    pass


class ToolExecutionError(RepoChatError):
    """Raised when an MCP tool fails to execute its intended operation."""
    pass


class LLMProviderError(RepoChatError):
    """Raised when an LLM provider encounters an error."""
    pass


class RateLimitExceededError(LLMProviderError):
    """Raised when the LLM provider hits rate limits (e.g. HTTP 429)."""
    pass
