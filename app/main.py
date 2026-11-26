"""RepoChat FastAPI application entrypoint."""

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from app.config import settings

app = FastAPI(
    title="RepoChat API",
    description="Chat with any public GitHub repository using AI Agents, MCP, and local RAG.",
    version="0.1.0",
)


@app.get("/")
def read_root():
    """Root endpoint welcoming users and confirming API status."""
    return {
        "app": "RepoChat",
        "status": "online",
        "version": "0.1.0",
        "message": "Welcome to RepoChat! Paste a GitHub repository URL to start chatting.",
        "config": {
            "llm_provider": settings.llm_provider,
            "embedding_model": settings.embedding_model,
            "max_file_size_kb": settings.max_file_size_kb,
        }
    }


@app.get("/health")
def health_check():
    """Health check endpoint for operational monitoring."""
    return JSONResponse(content={"status": "healthy", "env": settings.app_env})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host=settings.host, port=settings.port, reload=True)
