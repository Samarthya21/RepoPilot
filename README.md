# RepoChat

> **Chat with any public GitHub repository using AI Agents, Model Context Protocol (MCP), and local RAG.**

RepoChat is an educational, zero-cost web application designed to demonstrate the four core pillars of modern AI software engineering:
1. **AI Agents:** A robust ReAct reasoning loop that plans, calls tools, handles token budgets, and stays immune to prompt-injection attacks.
2. **Model Context Protocol (MCP):** Anthropic's open standard for clean, schema-driven tool isolation.
3. **Retrieval-Augmented Generation (RAG):** Language-aware AST code chunking (Tree-sitter), local CPU embeddings (`FastEmbed`), and embedded vector storage (`ChromaDB`).
4. **Background Queues & Workers:** Decoupled architecture using Redis (`RQ`) that unlocks chat within seconds of cloning while indexing the repository in the background.

---

## Demo & Screenshots

### Video Walkthroughs
- **End-to-End Walkthrough** (Cloning a public repo, instant chat unlock, MCP tools, and citations): [Watch `demo-repo-pilot.mp4`](assests/repo_pilot_assests/demo-repo-pilot.mp4)
- **Background Indexing & Semantic Search** (Live indexing progress and vector retrieval): [Watch `demo-repo-pilot-semantic_search.mp4`](assests/repo_pilot_assests/demo-repo-pilot-semantic_search.mp4)

### Screenshots

#### 1. Home Screen
Clean dark interface ready to load any public GitHub URL or local sample repository.
![RepoChat Home Screen](assests/repo_pilot_assests/home_screen.png)

#### 2. Repository Loaded & Commit-SHA Cache Hit
Instant chat unlock with commit-SHA caching (`git ls-remote`), green `Semantic Search Ready` status badge, and `Re-index` / `Reset Repo` controls.
![Repository Loaded and Cached](assests/repo_pilot_assests/loading_repository.png)

#### 3. Architecture Query with Live MCP Tool Pills & Citations
Real-time SSE streaming of MCP tool calls (`get_tree`, `read_file`) and clickable `[README:1-1]` line citations.
![Architecture Query Response](assests/repo_pilot_assests/query1.png)

#### 4. Grounded Answers Without Hallucination
Asking conceptual questions returns verified, line-cited facts directly from the inspected repository files.
![Grounded Query Response](assests/repo_pilot_assests/query2.png)

---

## Zero-Cost Guarantee

- **LLM:** Google Gemini API free tier (default) or Groq free tier. **Zero credit card required.**
- **Embeddings:** Runs locally on CPU via `FastEmbed` (`BAAI/bge-small-en-v1.5`). 100% free, runs offline.
- **Vector DB:** Local embedded storage via `ChromaDB` (persisted on disk).
- **Queue:** Local Redis (via Docker or native).
- **Cloning:** Standard `git` CLI against public repositories.

---

## Quickstart Guide

### 1. Prerequisites
- Python 3.11+
- Git CLI
- Docker (optional, for Redis queue)

### 2. Environment Setup
The project includes a portable virtual environment. To activate or recreate it:

```powershell
# Using uv (recommended on Windows):
uv venv .venv --python 3.11
uv pip install -r requirements.txt
```

Or using standard Python:
```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
```

### 3. Configure Environment Variables
Copy `.env.example` to `.env`:
```powershell
cp .env.example .env
```
Open `.env` and add your free Google Gemini API key from [Google AI Studio](https://aistudio.google.com/):
```ini
GEMINI_API_KEY=your_gemini_key_here
```

### 4. Run the Application
**Option A — One-Command Launcher (Windows PowerShell):**
```powershell
.\dev.ps1
```

**Option B — Run Web Server & Worker Separately:**
```powershell
# Terminal 1 (Web UI & API)
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload

# Terminal 2 (Background Indexing Worker)
.\.venv\Scripts\python.exe run_worker.py
```

*(Optional)* Start Redis via Docker if you prefer Redis + RQ over the zero-config SQLite queue fallback:
```powershell
docker compose up -d redis
```

Visit `http://127.0.0.1:8000` in your browser.

### 5. Run Automated Tests & Evaluation Benchmark
```powershell
.\.venv\Scripts\python.exe -m pytest tests/ -v
.\.venv\Scripts\python.exe eval/eval_repo.py
```

---

## Sprint Roadmap

- [x] **Sprint 0: Plan and Setup** (Architecture, directory layout, environment, `.env.example`, `DESIGN.md`, smoke tests)
- [x] **Sprint 1: Local MCP Server + Terminal Agent (V1)** (Security helpers, MCP read-only tools, terminal agent loop, citations, benchmark suite)
- [x] **Sprint 2: Web UI + Cloning (V2)** (FastAPI routes, safe git clone, instant chat unlock, SSE streaming UI)
- [x] **Sprint 3: Queue + Worker + Indexing Pipeline (V3a)** (Redis queue, Tree-sitter AST chunker, FastEmbed embeddings, ChromaDB storage)
- [x] **Sprint 4: Semantic Search on MCP + Status-Aware Agent (V3b)** (Semantic search tool, status-aware tool fallback)
- [x] **Sprint 5: Live Progress + Caching + Polish (V4)** (Real-time progress badge, commit SHA caching, clickable citations, reset repo, rate-limit UI)
- [x] **Sprint 6: Hardening, Security Review & Wrap-Up** (Security audit, 10-question evaluation benchmark, one-command launch)

---

## Architecture Highlights

- **FastAPI + SSE Backend (`app/api/`):** Validates GitHub URLs, performs hardened shallow clones (`--depth 1`, hooks disabled, NTFS-safe fallback), and streams live `tool_call` / `answer` events.
- **Custom MCP Tool Server (`app/mcp_server/`):** Exposes strictly read-only sandboxed tools (`get_tree`, `grep_search`, `read_file`, `get_file_outline`, `semantic_search`) guarded by `Path.resolve()` + `Path.is_relative_to()`.
- **Local RAG & Background Worker (`app/rag/`, `app/worker/`, `run_worker.py`):** AST chunking via Tree-sitter (`tree-sitter-language-pack`), local CPU embeddings via FastEmbed (`BAAI/bge-small-en-v1.5`), ChromaDB persistence, and Redis RQ (with zero-setup SQLite WAL fallback).
- **Status-Aware ReAct Agent (`app/agent/`):** Swappable Gemini / Groq client with retry backoff, context pruning, prompt-injection delimiters (`<untrusted_repo_content>`), and strict `[file:lines]` citations.
