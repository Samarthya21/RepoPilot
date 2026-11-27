"""RepoChat FastAPI application entrypoint with mounted static frontend and API routers."""

from pathlib import Path
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import settings
from app.api.routes_repo import router as repos_router
from app.api.routes_chat import router as chat_router

app = FastAPI(
    title="RepoChat API",
    description="Chat with any public GitHub repository using AI Agents, MCP, and local RAG.",
    version="0.2.0",
)

# Register API routers
app.include_router(repos_router)
app.include_router(chat_router)

# Locate static UI directory
STATIC_DIR = Path(__file__).resolve().parent / "static"
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def serve_index_or_api(request: Request):
    """Serve the Web UI for browsers, or API metadata for JSON clients."""
    accept = request.headers.get("accept", "")
    index_file = STATIC_DIR / "index.html"

    # If requested by a web browser, serve the single-page HTML application
    if "text/html" in accept and index_file.exists():
        return FileResponse(index_file)

    return {
        "app": "RepoChat",
        "status": "online",
        "version": "0.2.0",
        "ui_url": "/static/index.html",
        "config": {
            "llm_provider": settings.llm_provider,
            "gemini_model": settings.gemini_model,
            "max_clone_size_mb": settings.max_clone_size_mb,
            "max_file_size_kb": settings.max_file_size_kb,
        },
    }


@app.get("/health")
def health_check():
    """Health check endpoint for operational probes."""
    return JSONResponse(content={"status": "healthy", "env": settings.app_env, "version": "0.2.0"})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host=settings.host, port=settings.port, reload=True)
