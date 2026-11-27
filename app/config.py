"""Application configuration management via Pydantic Settings."""

from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Central configuration for RepoChat with environment variable fallbacks."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )

    # Server settings
    app_env: str = Field(default="development", alias="APP_ENV")
    host: str = Field(default="127.0.0.1", alias="HOST")
    port: int = Field(default=8000, alias="PORT")

    # LLM Settings
    llm_provider: str = Field(default="gemini", alias="LLM_PROVIDER")
    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    gemini_model: str = Field(default="gemini-3.5-flash-lite", alias="GEMINI_MODEL")
    groq_api_key: str = Field(default="", alias="GROQ_API_KEY")
    groq_model: str = Field(default="llama-3.3-70b-versatile", alias="GROQ_MODEL")

    # Embedding & RAG Settings
    embedding_model: str = Field(default="BAAI/bge-small-en-v1.5", alias="EMBEDDING_MODEL")
    data_dir: Path = Field(default=Path("./data"), alias="DATA_DIR")
    vector_db_dir: Path = Field(default=Path("./data/vector_store"), alias="VECTOR_DB_DIR")
    repos_dir: Path = Field(default=Path("./data/repos"), alias="REPOS_DIR")

    # Redis Queue Settings
    redis_url: str = Field(default="redis://localhost:6379/0", alias="REDIS_URL")

    # Budget & Security Caps
    max_clone_size_mb: int = Field(default=100, alias="MAX_CLONE_SIZE_MB")
    max_file_size_kb: int = Field(default=200, alias="MAX_FILE_SIZE_KB")
    max_repo_budget_kb: int = Field(default=10240, alias="MAX_REPO_BUDGET_KB")
    max_agent_iterations: int = Field(default=8, alias="MAX_AGENT_ITERATIONS")
    max_tool_output_chars: int = Field(default=20000, alias="MAX_TOOL_OUTPUT_CHARS")
    max_grep_matches: int = Field(default=50, alias="MAX_GREP_MATCHES")
    max_read_lines: int = Field(default=250, alias="MAX_READ_LINES")


# Global singleton settings instance
settings = Settings()
