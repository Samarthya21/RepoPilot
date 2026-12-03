# RepoChat: System Design, Architecture & Living Specification

Welcome to **RepoChat**. This document is the single source of truth for the project's architecture, design decisions, security model, implementation details, and testing protocols across all development sprints.

---

## 1. Overview and Goals

### Core Mission
RepoChat is an educational, production-grade web application that allows developers and learners to paste any public GitHub repository URL and instantly converse with an AI agent that deeply understands the codebase. 

### Core Concepts Explained for Learners
- **Agents:** An AI Agent is a software loop that equips a Large Language Model with tools and memory. Rather than answering a question in a single prompt, the agent iterates through a ReAct (Reason + Act) loop: it plans what information it needs, calls tools (such as reading files or searching patterns), observes the tool outputs, and repeats this until it can answer with factual citations.
- **MCP (Model Context Protocol):** Model Context Protocol is an open standard introduced by Anthropic that standardizes how AI applications connect to data sources and tools. Instead of writing proprietary, hardcoded function-calling glue for each tool, MCP provides a universal client-server protocol with typed JSON schemas, validation, and security isolation.
- **RAG (Retrieval-Augmented Generation):** RAG is a technique that enhances an LLM's answers by retrieving relevant text from a knowledge base before prompting the model. For codebases, RAG works by splitting source files into discrete code chunks, converting those chunks into vector embeddings (mathematical vectors of meaning), and retrieving the most semantically relevant functions when the user asks a question.
- **Background Queues & Workers:** A Background Queue is an asynchronous task manager (such as Redis with RQ) that accepts long-running computational jobs and distributes them to separate worker processes. This prevents web servers from freezing while performing intensive work like cloning repositories or generating embeddings for thousands of code files.
- **Server-Sent Events (SSE):** Server-Sent Events is a lightweight, one-way HTTP streaming standard that allows a web server to push live updates (such as real-time tool calls and tokens) to a browser over a single persistent connection without the complex handshake and bidirectional protocol overhead of WebSockets.

### Zero-Cost & Local Execution Guarantee
Every service, dependency, API, and tool used in this project is **100% free** and requires **no credit card**. All vectors, indices, cloned files, and embeddings run entirely on the user's laptop.

---

## 2. Architecture and Flow

### (a) Overall Component Diagram
The system separates HTTP/WebSocket serving, tool serving, agent orchestration, and background queue processing:

```mermaid
flowchart TD
    User["User Browser / Client"] -->|HTTP / SSE| WebUI["Web UI (app/static/)"]
    WebUI -->|POST /repos| RouterRepo["Repo Router (app/api/routes_repo.py)"]
    WebUI -->|POST /chat (SSE)| RouterChat["Chat Router (app/api/routes_chat.py)"]
    
    subgraph Core Engine ["FastAPI Core Server"]
        RouterRepo --> GitService["Git Service (app/core/git_service.py)"]
        RouterChat --> AgentController["ReAct Agent (app/agent/agent_loop.py)"]
    end

    subgraph MCP Server ["Model Context Protocol Server (app/mcp_server)"]
        MCPServer["MCP Tool Server (FastMCP)"]
        MCPServer --> ToolTree["get_tree"]
        MCPServer --> ToolGrep["grep_search"]
        MCPServer --> ToolRead["read_file"]
        MCPServer --> ToolOutline["get_file_outline"]
        MCPServer --> ToolSemantic["semantic_search"]
    end

    AgentController -->|Invokes Tools via MCP Registry| MCPServer
    AgentController -->|Generates Responses| LLMClient["LLM Provider (Gemini / Groq)"]
    
    GitService -->|Clones --depth 1| LocalStorage[("Local Disk (data/repos/)")]
    
    RouterRepo -->|Enqueues Indexing Job| RedisQueue["Queue (Redis RQ / SQLite WAL)"]
    
    subgraph Background Worker ["Worker Process (run_worker.py)"]
        Worker["Worker Task"]
        Worker --> FileFilter["File Filter (should_index)"]
        Worker --> Chunker["Tree-sitter AST Chunker"]
        Worker --> EmbeddingEngine["FastEmbed (ONNX CPU)"]
        Worker --> VectorDB[("ChromaDB (data/vector_store/)")]
        Worker -->|Updates state & progress| RedisState[("State Store (Redis / SQLite WAL)")]
    end
    
    RedisQueue --> Worker
    ToolSemantic -->|Status Check| RedisState
    ToolSemantic -->|Vector Query| VectorDB
    ToolTree & ToolGrep & ToolRead & ToolOutline --> LocalStorage
```

### (b) Load Repository Sequence Diagram
How RepoChat provides instant chat availability while indexing code in the background:

```mermaid
sequenceDiagram
    autonumber
    actor User as User
    participant UI as Web UI (app.js)
    participant API as FastAPI Backend (/repos)
    participant Git as Git CLI
    participant Queue as Queue (Redis RQ / SQLite)
    participant Worker as Background Worker (run_worker.py)
    participant VectorDB as ChromaDB

    User->>UI: Paste GitHub URL & Click "Load Repository"
    UI->>API: POST /repos {"url": "https://github.com/owner/repo"}
    API->>API: validate_github_url() (Regex, sanitize, reject injection)
    API->>Git: git ls-remote -- <url> HEAD (check commit SHA cache)
    alt Cached on disk & commit SHA unchanged & index ready
        API-->>UI: 200 OK {"repo_id", "cached": true, "commit_changed": false}
        Note over UI,User: Instant cache hit (skips re-clone & re-index)!
    else New repo or commit SHA changed
        API->>Git: git clone --depth 1 --no-recurse-submodules -c core.hooksPath=/dev/null -- <url>
        Git-->>API: Clone completed (< 3s)
        API->>API: Check disk budget (max 100MB)
        API->>Git: git rev-parse HEAD (get commit SHA)
        API->>Queue: Enqueue indexing job (repo_id, commit_sha)
        API-->>UI: 200 OK {"repo_id", "status": "ready", "file_count": X}
        Note over UI,User: Chat UNLOCKS immediately!
    end

    par Background Indexing
        Queue->>Worker: Pick up job
        Worker->>Worker: Filter files with should_index()
        Worker->>Worker: Parse AST & extract chunks (Tree-sitter)
        loop Per File
            Worker->>Worker: Generate embeddings (FastEmbed CPU)
            Worker->>VectorDB: Upsert chunks with deterministic SHA256 IDs
            Worker->>Queue: Update progress (state=indexing, progress=X%)
        end
        Worker->>Queue: Set status = "ready" (100%)
    and User Chatting + Live Progress Polling
        UI->>API: Poll GET /repos/{id}/index-status (shows % -> green Ready)
        User->>UI: "What does this repo do?"
        UI->>API: POST /chat {"repo_id", "message", "history"}
        API->>API: Status-aware Agent selects tools (semantic_search / grep / read_file)
        API-->>UI: SSE Stream (tool_call events + answer + clickable citations)
    end
```

### (c) Chat / Agent / MCP Tool-Call Loop
The ReAct reasoning loop governing tool invocations, token limits, and injection defenses:

```mermaid
sequenceDiagram
    autonumber
    actor User as User
    participant UI as Web UI / SSE Consumer
    participant Agent as ReAct Agent Loop
    participant LLM as LLM Client (Gemini 3.5 / Groq)
    participant MCP as MCP Tool Server
    participant Tools as Local Tools / RAG

    User->>UI: Type message and press Send
    UI->>Agent: POST /chat (SSE Stream open)
    Agent->>Agent: Build System Prompt (Code is Untrusted Data)
    Agent->>Agent: Inject Context (repo_id, citation requirements)
    
    loop Turn Loop (Max 8 Iterations)
        Agent->>LLM: Send history + Available Tool Schemas
        LLM-->>Agent: LLM Response (Thought + Tool Call or Final Answer)
        alt Tool Call Requested
            Agent-->>UI: SSE event: tool_call {"tool": "read_file", "args": {...}}
            Agent->>MCP: Call tool (name, arguments)
            MCP->>Tools: Execute safe_resolve() & run tool
            Tools-->>MCP: Tool output (bounded characters & lines)
            MCP-->>Agent: Tool Observation wrapped in <untrusted_repo_content>
            Agent->>Agent: Check context budget (prune if necessary)
        else Final Answer Generated
            Agent-->>UI: SSE event: answer {"answer": "...", "citations": [...]}
        end
    end
    UI->>UI: Render Markdown, Syntax Highlighting & Citation Pills
```

### (d) Index Status State Machine
The lifecycle of an index job tracked in Redis and reported to the frontend and MCP tools:

```mermaid
stateDiagram-v2
    [*] --> not_started: Repo Cloned
    not_started --> queued: Job added to RQ
    queued --> indexing: Worker picks up job
    
    indexing --> indexing: Progress update (state=indexing, progress=X%)
    indexing --> ready: All chunks embedded & upserted
    indexing --> failed: Fatal exception / OOM / timeout
    
    ready --> [*]
    failed --> queued: Retry (idempotent chunk IDs)
    failed --> [*]: Max retries reached
```

---

## 3. Tech Stack and Why

| Component | Choice | Free-Tier Reason | Alternatives Rejected & Why |
| :--- | :--- | :--- | :--- |
| **LLM Provider** | **Google Gemini API** (default: `gemini-3.5-flash-lite`), **Groq API** (alternative: `llama-3.3-70b-versatile`) | Google AI Studio and Groq provide free API tiers with **zero credit card required**. Placed behind a swappable `LLMClient` interface. | OpenAI / Anthropic (require prepaid card or subscription); Local Ollama (too heavy for standard student laptops without dedicated GPUs). |
| **Embeddings** | **FastEmbed** (`BAAI/bge-small-en-v1.5`) | Runs ONNX Runtime locally on CPU. Fast, tiny footprint (~130MB model), zero external API calls, zero cost, completely offline. | OpenAI embeddings (paid API); HuggingFace Inference API (rate-limited, requires account token); PyTorch Sentence-Transformers (requires 2GB PyTorch download). |
| **Vector DB** | **ChromaDB** (`PersistentClient`) | Local embedded vector database that stores vectors directly on disk (`data/vector_store`). Pure Python/C++, Apache 2.0, no cloud setup. | Pinecone / Qdrant Cloud (require hosted accounts and potential billing); Milvus (requires heavy server daemon). |
| **Queue & Worker**| **Redis + RQ** *(via Docker)* with thread/in-process fallback | Redis running in a lightweight Docker container (`redis:alpine`) is rock-solid and industry standard. Zero cost. Fallback included for Windows environments without Docker. | Celery + RabbitMQ (massive overhead and complex setup); Cloud Tasks / AWS SQS (paid cloud services). |
| **MCP SDK** | **Official Python SDK** (`mcp` 1.x / FastMCP) | The official standard for Model Context Protocol by Anthropic. Provides schema validation, typed tools, and standard communication. | Custom ad-hoc JSON function calling (doesn't teach MCP standard); LangChain tool wrappers (overly opaque). |
| **Backend** | **FastAPI + Uvicorn** | High-performance, async-native, built-in OpenAPI documentation, native Server-Sent Events (SSE) support for token streaming. | Flask (synchronous by default, complex streaming); Django (heavy monolithic framework). |
| **Frontend** | **Vanilla HTML5 + Modern JS + CSS** | Zero Node.js/npm dependencies, zero build steps, instant browser refresh, direct SSE streaming support. Lets the learner focus on AI/backend concepts. | React / Next.js / Vite (requires Node.js toolchain, adds bundler complexity when our learning objective is AI/RAG/Queues). |

---

## 4. Decision Log

| Date / Sprint | Decision | Why | Alternatives Considered | Trade-offs |
| :--- | :--- | :--- | :--- | :--- |
| **2026-11-24 (Sprint 0)** | Use `uv` to manage Python 3.11 standalone runtime | Host Windows environment only had Windows Store execution aliases; `uv` provides portable, isolated CPython without admin rights. | System Python MSI installer (failed with exit code 50 without UAC elevation). | Requires running through uv environment or pointing directly to installed python binary. |
| **2026-11-24 (Sprint 0)** | Vanilla JS frontend instead of Vite+React | Node.js is not installed on the learner's machine; vanilla JS avoids build tools and keeps focus on backend, RAG, and MCP concepts. | React + Vite, Next.js | Frontend state management requires manual DOM manipulation rather than reactive component trees. |
| **2026-11-24 (Sprint 0)** | FastEmbed for embeddings instead of PyTorch | Saves ~2GB of package downloads, runs fast ONNX models on CPU, zero memory leaks. | `sentence-transformers` via PyTorch | Limited to ONNX-exported embedding models (though all top models like BGE and MiniLM are supported). |
| **2026-11-24 (Sprint 0)** | ChromaDB PersistentClient for local vectors | Zero network setup, saves directly to disk, simple Python API. | SQLite-vec, LanceDB | LanceDB is also good; ChromaDB was chosen for broadest documentation and community familiarity. |
| **2026-11-24 (Sprint 0)** | SHA256 deterministic chunk IDs | Ensures background indexer retries are 100% idempotent; rerunning does not create duplicate chunks in ChromaDB. | Auto-incrementing IDs, UUID4 | Requires computing SHA256 over chunk content and coordinates before insert. |
| **2026-11-25 (Sprint 1)** | Use `mcp<2` (FastMCP 1.30) with Windows `pywin32` DLL patch | MCP 2.x had breaking API changes and pywin32 module resolution issues in virtual environments on Windows; FastMCP 1.x is rock-solid and supports in-process and stdio execution. | Custom JSON tool schema generator without MCP SDK. | Pinned to `mcp<2` until upstream MCP 2.x Windows venv packaging matures. |
| **2026-11-25 (Sprint 1)** | Pure Python regex search for `grep_search` | Python's `re` module avoids shell injection risks, escapes, and subprocess cross-platform disparities on Windows vs Unix. | `subprocess.run(["git", "grep", ...])` | Pure Python regex is slightly slower on 10,000+ files, but filtering keeps candidate files under a few hundred, making execution near instantaneous. |
| **2026-11-25 (Sprint 1)** | Catch `PathEscapeError` inside MCP tools and return clear security feedback | Raising an uncaught exception causes the agent turn to crash; returning formatted security feedback lets the agent explain the sandbox boundary to the user. | Let exceptions propagate and terminate the process. | Requires tools to wrap `safe_resolve` with try/except blocks. |
| **2026-11-26 (Sprint 1)** | Update default Gemini model to `gemini-3.5-flash-lite` & preserve `thought_signature` | Google deprecated `gemini-2.0-flash` (HTTP 404) and `gemini-3.8-flash` experiences transient high demand (HTTP 503); `gemini-3.5-flash-lite` is fast and active. Preserved raw parts for Gemini 3.x thought signature compliance. | Hardcode single model name. | Minor model parameter update in configuration. |
| **2026-11-27 (Sprint 2)** | Server-Sent Events (SSE) over WebSockets for chat | SSE runs over standard HTTP, works seamlessly through firewalls/proxies without binary protocol handshakes, and natively supports event multiplexing (`tool_call`, `answer`, `error`). | WebSockets, Long-polling | SSE is unidirectional (server-to-client), which is perfectly matched for streaming LLM responses. |
| **2026-11-27 (Sprint 2)** | Safe shallow cloning parameters | `--depth 1` downloads only the latest snapshot in seconds; `--no-recurse-submodules` and `-c core.hooksPath=/dev/null` neutralize submodule and git hook attack vectors. | Full `git clone` with recursive submodules | Full history is unnecessary for code Q&A and increases disk/bandwidth consumption tenfold. |
| **2026-11-27 (Sprint 2)** | Git 2.45.1+ `GIT_CLONE_PROTECTION_ACTIVE=false` environment flag | Recent Git CVE-2024-32002 protection disallowed `-c core.hooksPath=/dev/null` during clone unless this env var is set. Setting it enables safe shallow clone with disabled hooks. | Omit `-c core.hooksPath` | Passing the flag ensures hooks are strictly neutralized on modern Git versions without aborting clone. |
| **2026-11-27 (Sprint 2)** | Allow standard extensionless repository files (`ALLOWED_FILENAMES`) | Repositories like `octocat/Hello-World` contain `README` (without `.md`), `LICENSE`, or `Dockerfile` which were previously rejected by the extension-only filter. | Require all files to have extensions | Text files without extensions are standard in open-source repositories; binary check prevents binary leakage. |
| **2026-11-27 (Sprint 3)** | Hybrid Queue & State Store (Redis + RQ with SQLite WAL fallback) | Windows environments often lack native Redis or Docker Desktop; SQLite with WAL mode provides a zero-setup, process-safe, transactional background queue that works out of the box while supporting real Redis seamlessly when available. | Force Docker Redis requirement; In-memory non-persistent queue | SQLite queue requires separate worker process to poll, but provides 100% zero-configuration free execution on all platforms. |
| **2026-11-27 (Sprint 3)** | FastEmbed ONNX CPU embeddings with workspace caching | Zero cost, runs entirely on CPU without PyTorch overhead (~67MB model vs 2GB PyTorch). Pre-caching in workspace prevents sandbox permission errors on Windows. | SentenceTransformers with PyTorch, OpenAI Embeddings API | FastEmbed produces 384-dimensional dense vectors with sub-10ms inference per chunk. |
| **2026-11-27 (Sprint 3)** | Tree-sitter AST Chunking with Markdown header & line fallback | AST chunking preserves function, class, and method integrity. Prefixing each chunk with `File: {path} | Symbol: {symbol}` provides rich semantic context for vector retrieval. | Fixed-size character window chunking | Fixed character slicing splits code mid-statement and loses structural context. |
| **2026-11-27 (Sprint 3)** | Deterministic Chunk IDs (`SHA256`) for idempotent indexing | Chunk ID is a deterministic hash of `repo_id:file_path:start_line:end_line:content_hash`. Re-running or resuming indexing replaces identical chunks in ChromaDB without duplicating data. | Random UUID4 | Retrying failed jobs would accumulate duplicate vectors in the database. |
| **2026-11-30 (Sprint 4)** | Status-aware `semantic_search` tool rather than dynamic tool unregistration | Keeping `semantic_search` registered constantly in the MCP schema avoids prompt/schema thrashing across turns; instead, the tool body inspects index state and returns an informative status message (e.g. `indexing 50% complete, fall back to grep`) during indexing. | Dynamically hide `semantic_search` from tool definitions until ready | Hiding tools creates inconsistent schema hashes for caching, whereas status-aware responses teach the agent how to proceed without tool-call exceptions. |
| **2026-11-30 (Sprint 4)** | Dynamic system prompt injection of indexing status | Injects active indexing state directly into `build_system_prompt()` each turn, explicitly directing the agent when to use `semantic_search` (conceptual/architectural queries) vs `grep_search` (exact symbols/regex). | Only inform agent via tool observation error | Injecting into the system prompt guides tool selection *before* the first tool call is wasted. |
| **2026-11-30 (Sprint 4)** | Formatted bracketed citations `[path:start-end]` in semantic hits | Embedding the citation format directly in each semantic search hit header (`[src/auth.py:18-25] | Symbol: hash_password`) prompts the LLM to reproduce the exact citation in its final answer without extra parsing layers. | Plain text search hit output | Plain text requires the LLM to invent or estimate line coordinates, risking hallucination. |
| **2026-12-01 (Sprint 5)** | Commit-SHA caching via `git ls-remote` with offline fallback | Keying repositories by `owner/repo@commit_sha` allows instant cache hits without re-cloning or re-indexing when unchanged, while gracefully continuing with the local cache if offline. | Always force-recloning or ignoring upstream commits | Adds a fast (<1s) `git ls-remote` call on reload; requires storing `commit_sha` inside `state_store`. |
| **2026-12-01 (Sprint 5)** | Polling `/index-status` in UI alongside `/index-stream` SSE endpoint | 1-second HTTP polling avoids holding long-lived streaming threads open on single-worker dev servers on Windows, while `/index-stream` stays available for SSE consumers. | Exclusively SSE or WebSockets for status updates | Slightly coarser ~1s UI refresh granularity vs push, negligible latency for multi-second indexing jobs. |
| **2026-12-01 (Sprint 5)** | Protected `sample_repo` files on `DELETE /repos/{id}` reset | Resets vector collection, job queue, and UI session cleanly without deleting the built-in local `sample_repo` code fixture used by tests and Quick Try. | Deleting all folders unconditionally under `data/repos/` | Keeps local sample fixture intact while deleting external GitHub clones completely. |

---

## 5. Folder Structure

```
RepoPilot/
├── .env                      # Active environment configuration (git-ignored)
├── .env.example              # Environment variables template with explanations
├── .gitignore                # Git exclusions (data/, .venv/, .env, caches)
├── docker-compose.yml        # Lightweight Redis container definition
├── requirements.txt          # Pinned Python dependencies (100% free)
├── README.md                 # Quickstart guide and sprint walkthrough
├── DESIGN.md                 # Living architectural specification & decision log
│
├── app/
│   ├── __init__.py           # Application package marker (initializes Windows DLL paths)
│   ├── config.py             # Pydantic Settings management (data_dir, repos, vector_db, redis)
│   ├── main.py               # FastAPI entrypoint, router mounting, static file serving
│   │
│   ├── api/                  # REST & SSE endpoint routers
│   │   ├── __init__.py       # API router package
│   │   ├── routes_repo.py    # POST /repos, GET /repos, GET /repos/{id}, /index-status, /index-stream, /reindex, /file, DELETE /repos/{id}
│   │   └── routes_chat.py    # POST /chat (SSE streaming agent responses + friendly rate-limit errors)
│   │
│   ├── core/                 # Shared security, filtering & git utilities
│   │   ├── __init__.py       # Core package marker
│   │   ├── win_fix.py        # Windows native DLL resolution for pywin32 & truststore
│   │   ├── exceptions.py     # Custom domain exceptions (PathEscapeError, RepoSecurityError)
│   │   ├── security.py       # safe_resolve, path traversal protection, validate_repo_id
│   │   ├── file_filter.py    # should_index, gitignore parsing, binary check, budget, ALLOWED_FILENAMES
│   │   └── git_service.py    # Safe clone, commit SHA lookup, repo cache manager
│   │
│   ├── mcp_server/           # Custom Model Context Protocol server
│   │   ├── __init__.py       # MCP package marker
│   │   ├── server.py         # FastMCP server instance, registry & JSON schema exporter
│   │   └── tools/            # Read-only tool implementations
│   │       ├── __init__.py   # Tools package marker
│   │       ├── tool_tree.py     # get_tree (budget & filter aware directory hierarchy)
│   │       ├── tool_grep.py     # grep_search (safe regex, capped to 50 results)
│   │       ├── tool_read.py     # read_file (line-numbered, bounded range, capped)
│   │       ├── tool_outline.py  # get_file_outline (AST/regex symbols & line numbers)
│   │       └── tool_semantic.py # semantic_search (status-aware vector similarity search)
│   │
│   ├── agent/                # Agent Reasoning & LLM Provider Abstraction
│   │   ├── __init__.py       # Agent package marker
│   │   ├── llm_interface.py  # BaseLLMClient abstract base class & dataclasses
│   │   ├── gemini_client.py  # Google Gemini client + backoff retry logic
│   │   ├── groq_client.py    # Groq API client alternative
│   │   ├── prompts.py        # System prompt with prompt-injection defenses & citations
│   │   ├── agent_loop.py     # ReAct reasoning loop, max iterations, context budget
│   │   └── terminal_chat.py  # Interactive CLI & 5-question benchmark runner
│   │
│   ├── rag/                  # Code Chunking, Embedding & Vector Storage (Sprint 3)
│   │   ├── __init__.py       # RAG package marker
│   │   ├── chunker.py        # Tree-sitter AST & Markdown chunker with deterministic IDs
│   │   ├── embeddings.py     # FastEmbed local ONNX CPU embedding engine (BAAI/bge-small-en-v1.5)
│   │   └── vector_store.py   # ChromaDB persistent collection manager & semantic search
│   │
│   ├── worker/               # Background Indexing Queue & Worker (Sprint 3)
│   │   ├── __init__.py       # Worker package marker
│   │   ├── state_store.py    # Progress & status store (Redis hash / SQLite WAL mode)
│   │   ├── queue.py          # Background queue (Redis RQ / SQLite transactional queue)
│   │   └── worker_tasks.py   # Idempotent indexing job (filter -> chunk -> embed -> store)
│   │
│   └── static/               # Minimal Web UI
│       ├── index.html        # Clean single-page interface with load box & badges
│       ├── app.js            # Vanilla JS: SSE reader, Markdown parser, citations
│       └── styles.css        # Responsive dark-theme styling
│
├── run_worker.py             # Standalone background worker process CLI (--single-run, --interval)
├── dev.ps1                   # One-command Windows dev launcher (Worker + FastAPI)
├── Makefile                  # Make shortcuts (dev, api, worker, redis, test, eval)
├── eval/
│   └── eval_repo.py          # 10-question RAG/MCP/Security evaluation benchmark
├── data/                     # Local data directory (git-ignored)
│   ├── repos/                # Cloned git repositories
│   ├── vector_store/         # ChromaDB persistence files
│   ├── tree_sitter_cache/    # Local cache for compiled Tree-sitter grammars
│   ├── index_status.db       # SQLite indexing state store (fallback when Redis unavailable)
│   └── jobs.db               # SQLite transactional job queue (fallback when Redis unavailable)
│
└── tests/                    # Automated test suite
    ├── __init__.py           # Tests package marker
    ├── conftest.py           # Pytest configuration and Windows DLL setup fixture
    ├── test_hello.py         # Sprint 0 smoke test & config verification
    ├── test_security.py      # Path escape, symlinks, malicious URLs
    ├── test_file_filter.py   # Allowlist, ignorelist, binary checks, extensionless files
    ├── test_file_tools.py    # read_file, get_tree, grep_search caps
    ├── test_agent.py         # Mocked tool loop and prompt injection safety
    ├── test_git_service.py   # GitHub URL validation and safe clone parameters
    ├── test_routes.py        # FastAPI endpoints and SSE chat streaming
    ├── test_chunker.py       # AST chunking, markdown splitting, deterministic IDs
    ├── test_vector_store.py  # ChromaDB persistent upsert & semantic similarity search
    ├── test_worker_pipeline.py # Background queue, worker processing, and idempotency
    ├── test_semantic_search.py # Status-aware semantic_search MCP tool tests
    ├── test_status_aware_agent.py # Agent status-awareness and tool selection tests
    └── test_sprint5_features.py # Commit-SHA cache, reset, file preview, context & rate-limit tests
```

---

## 6. Method/Function Catalog

### Module: `app.core.security`
- **Function `validate_repo_id(repo_id: str) -> str`**
  - **Description:** Rejects traversal tokens, slashes, null bytes, and spaces in `repo_id`.
- **Function `safe_resolve(repo_id: str, requested_path: str = "") -> Path`**
  - **Description:** Resolves `repo_root / requested_path` and verifies strict containment via `Path.is_relative_to(repo_root)`. Rejects absolute paths, drive letters, null bytes, and symlink escapes.
- **Function `ensure_non_sensitive_repo_file(target: Path, repo_root: Path) -> None`**
  - **Description:** Blocks direct reads of `.git/` internals and `.env*` secret files across `read_file`, `get_file_outline`, and `GET /repos/{id}/file`.

### Module: `app.core.git_service`
- **Function `validate_github_url(url: str) -> tuple[str, str, str]`**
  - **Signature:** `def validate_github_url(url: str) -> tuple[str, str, str]`
  - **Description:** Validates public GitHub HTTPS repository URLs and extracts owner, repo, and internal repo_id.
  - **Logic:** Checks against strict regex `^https:\/\/github\.com\/([a-zA-Z0-9_\-\.]+)\/([a-zA-Z0-9_\-\.]+?)(?:\.git)?$`. Rejects all credentials, query params, fragments, shell metacharacters, and non-HTTPS schemes.
  - **Inputs:** Candidate URL string.
  - **Outputs:** `(owner, repo, repo_id)` tuple.
  - **Edge Cases:** Raises `RepoSecurityError` on traversal, shell characters, or non-GitHub domains.
- **Function `get_dir_size_mb(path: Path) -> float`**
  - **Description:** Recursively calculates total directory size in megabytes.
- **Function `get_commit_sha(repo_dir: Path) -> str`**
  - **Description:** Runs `git rev-parse HEAD` with `shell=False` and timeout to obtain commit SHA.
- **Function `get_remote_commit_sha(url: str) -> Optional[str]`**
  - **Description:** Queries upstream `HEAD` SHA via `git ls-remote -- <url> HEAD` (`shell=False`, timeout 10s), returning `None` gracefully when offline.
- **Function `clone_repository(url: str, force_reclone: bool = False) -> dict[str, Any]`**
  - **Signature:** `def clone_repository(url: str, force_reclone: bool = False) -> dict[str, Any]`
  - **Description:** Executes hardened shallow git clone (`--depth 1`, `--no-recurse-submodules`, `-c core.hooksPath=/dev/null`) with commit-SHA caching.
  - **Logic:** Validates URL, checks local clone vs `get_remote_commit_sha()`, returns cache hit (`cached: True, commit_changed: False, cache_key`) if unchanged, or purges & re-clones (`commit_changed: True`) if new commit detected.
  - **Inputs:** `url` (str), `force_reclone` (bool).
  - **Outputs:** Dict with `repo_id`, `owner`, `repo`, `commit_sha`, `cache_key`, `cached`, `commit_changed`, `status`, `file_count`.
  - **Edge Cases:** Raises `RepoSecurityError` if git fails, times out (30s), or exceeds size cap.
- **Function `delete_repository(repo_id: str, preserve_sample: bool = True) -> dict[str, Any]`**
  - **Description:** Safely removes a cloned repository from disk (clearing Windows read-only `.git` attributes) and clears registry & gitignore caches, while preserving `sample_repo` by default.
- **Function `get_repository_info(repo_id: str) -> dict[str, Any] | None`**
  - **Description:** Retrieves metadata for an active or on-disk repository.
- **Function `list_repositories() -> list[dict[str, Any]]`**
  - **Description:** Scans `settings.repos_dir` and returns metadata for all loaded repositories.

### Module: `app.api.routes_repo`
- **Function `load_repository(payload: RepoCloneRequest) -> RepoResponse`**
  - **Signature:** `@router.post("", response_model=RepoResponse)`
  - **Description:** Validates GitHub URL, checks commit-SHA cache (`owner/repo@commit_sha`), skips re-clone/re-index when commit & index match, or unlocks chat immediately and enqueues background indexing.
- **Function `get_repositories() -> list[dict[str, Any]]`**
  - **Signature:** `@router.get("", response_model=list[dict[str, Any]])`
  - **Description:** Endpoint listing all available repositories enriched with real-time indexing status.
- **Function `get_repository(repo_id: str) -> dict[str, Any]`**
  - **Signature:** `@router.get("/{repo_id}", response_model=dict[str, Any])`
  - **Description:** Endpoint retrieving metadata and indexing status for a single repository.
- **Function `get_repo_index_status(repo_id: str) -> dict[str, Any]`**
  - **Signature:** `@router.get("/{repo_id}/index-status", response_model=dict[str, Any])`
  - **Description:** Real-time polling endpoint returning state (`queued`, `indexing`, `ready`, `failed`), progress percentage, commit SHA, and file counts.
- **Function `stream_repo_index_status(repo_id: str) -> StreamingResponse`**
  - **Signature:** `@router.get("/{repo_id}/index-stream", response_class=StreamingResponse)`
  - **Description:** SSE endpoint streaming `progress` events until indexing reaches `ready` or `failed`.
- **Function `trigger_reindex(repo_id: str) -> dict[str, Any]`**
  - **Signature:** `@router.post("/{repo_id}/reindex", response_model=dict[str, Any])`
  - **Description:** Triggers background reindexing of an existing repository (`force_reindex=True`).
- **Function `reset_repository(repo_id: str) -> dict[str, Any]`**
  - **Signature:** `@router.delete("/{repo_id}", response_model=dict[str, Any])`
  - **Description:** Cancels pending jobs, deletes ChromaDB collection, clears state store, and removes external disk clone.
- **Function `preview_repository_file(repo_id, path, start_line, end_line, context) -> dict[str, Any]`**
  - **Signature:** `@router.get("/{repo_id}/file", response_model=dict[str, Any])`
  - **Description:** Safely resolves `path` via `safe_resolve()`, checks binary status, and returns bounded line-numbered snippet with highlight bounds for UI citation modals.

### Module: `app.rag.chunker`
- **Function `generate_chunk_id(repo_id, file_path, start_line, end_line, content) -> str`**
  - **Signature:** `def generate_chunk_id(...) -> str`
  - **Description:** Computes a deterministic 24-character SHA256 hex hash from chunk coordinates and content, guaranteeing idempotent upserts.
- **Function `chunk_file(file_path, repo_root, repo_id, max_chunk_chars) -> list[CodeChunk]`**
  - **Signature:** `def chunk_file(...) -> list[CodeChunk]`
  - **Description:** Dispatches files to Tree-sitter AST chunker (code), Markdown header splitter (docs), or recursive line chunker (plain text).
- **Function `chunk_with_treesitter(content, repo_id, file_path, language) -> list[CodeChunk]`**
  - **Signature:** `def chunk_with_treesitter(...) -> list[CodeChunk]`
  - **Description:** Parses syntax tree using language pack grammar; extracts functions, classes, and methods with symbol paths (`AuthService.login`). Prefixes embedded text with `File: {path} | Symbol: {symbol}`.
- **Function `chunk_markdown(content, repo_id, file_path) -> list[CodeChunk]`**
  - **Signature:** `def chunk_markdown(...) -> list[CodeChunk]`
  - **Description:** Splits Markdown and plain text by header hierarchy (`#`, `##`, `###`).

### Module: `app.rag.embeddings`
- **Class `FastEmbedEngine(BaseEmbeddingEngine)`**
  - **Description:** Lightweight ONNX Runtime CPU embedding engine. Generates 384-dimensional dense vectors using `BAAI/bge-small-en-v1.5` with zero cloud calls and sub-10ms latency.
  - **Methods:** `embed_documents(texts, batch_size) -> list[list[float]]`, `embed_query(query) -> list[float]`.

### Module: `app.rag.vector_store`
- **Class `VectorStore`**
  - **Description:** Persistent ChromaDB manager with per-repository collections (`repo_{repo_id}`).
  - **Methods:**
    - `upsert_chunks(repo_id, chunks: list[CodeChunk]) -> int`: Computes embeddings and upserts chunks idempotently.
    - `search_similar(repo_id, query, top_k) -> list[dict]`: Computes query embedding and performs semantic cosine similarity search.
    - `delete_collection(repo_id) -> bool`: Deletes collection on repository re-clone or reset.
    - `count_chunks(repo_id) -> int`: Returns current chunk count.

### Module: `app.worker.state_store`
- **Classes `RedisStateStore` & `SqliteStateStore` (implementing `BaseStateStore`)**
  - **Description:** Unified state tracking store. Uses Redis hashes when Redis is reachable, or local SQLite WAL-mode table (`index_status.db`) as zero-setup Windows fallback.
  - **Methods:** `set_status(repo_id, state, progress, files_done, files_total, chunks_total, error)`, `get_status(repo_id) -> dict`.

### Module: `app.worker.queue`
- **Classes `RedisRqQueue` & `SqliteJobQueue` (implementing `BaseQueue`)**
  - **Description:** Transactional background job queue. Connects to Redis with RQ when available; otherwise uses multi-process safe SQLite queue (`jobs.db`).
  - **Methods:** `enqueue_index_job(repo_id, force_reindex) -> str`, `fetch_next_job() -> Optional[dict]`, `complete_job(job_id)`, `fail_job(job_id, error)`.

### Module: `app.worker.worker_tasks`
- **Function `process_repository_indexing(repo_id: str, force_reindex: bool = False) -> dict`**
  - **Description:** Core worker task. Filters eligible files (`filter_repository_files`), parses AST chunks (`chunk_file`), generates embeddings, upserts to ChromaDB, and updates progress in state store after every file.


### Module: `app.mcp_server.tools.tool_semantic`
- **Function `semantic_search(repo_id: str, query: str, top_k: int = 5) -> str`**
  - **Signature:** `def semantic_search(repo_id: str, query: str, top_k: int = 5) -> str`
  - **Description:** Status-aware natural language code search over vector embeddings.
  - **Logic:** Checks repository indexing status in `get_state_store()`. If status is `not_started`, `queued`, `indexing`, or `failed`, returns an informative message with progress percentage and file counts, instructing the agent to fall back to `grep_search` and `read_file`. If `ready`, invokes ChromaDB similarity search, formats hits with bracketed line citations (`[file:start-end]`), and enforces output size limits.
  - **Inputs:** `repo_id` (str), `query` (str), `top_k` (int, default 5).
  - **Outputs:** Formatted string of code chunks with file paths, lines, and symbol names.

### Module: `app.agent.prompts`
- **Function `build_system_prompt(repo_id: str, index_status: Optional[dict[str, Any]]) -> str`**
  - **Signature:** `def build_system_prompt(repo_id: str = "", index_status: Optional[dict[str, Any]] = None) -> str`
  - **Description:** Generates dynamic system prompt with prompt injection defenses, citation requirements, and index status-aware search strategy.
  - **Logic:** Injects explicit guidance based on index state. When `ready`, guides agent to use `semantic_search` for concepts/architecture and `grep_search` for exact definitions. When `indexing`, warns agent not to rely on incomplete vectors and mandates fallback to `grep_search`, `get_tree`, and `read_file`.

### Module: `app.api.routes_chat`
- **Function `sse_agent_stream(repo_id: str, user_query: str, history) -> AsyncGenerator[str, None]`**
  - **Signature:** `async def sse_agent_stream(...) -> AsyncGenerator[str, None]`
  - **Description:** Background thread worker executing the ReAct agent turn and streaming `tool_call`, `answer`, and `error` events over an async generator.
- **Function `chat_with_repo(payload: ChatRequest) -> StreamingResponse`**
  - **Signature:** `@router.post("", response_class=StreamingResponse)`
  - **Description:** SSE streaming endpoint for user chat turns.

### Module: `app.main`
- **Function `serve_index_or_api(request: Request)`**
  - **Description:** Serves single-page HTML UI if requested by browser (`text/html`), or JSON API metadata for programmatic clients.

---

## 7. Problem Solutions (The Hard Requirements)

### 1. Safe Repository Cloning & URL Sanitization
- **Strict URL Sanitization:** Enforces `https://github.com/{owner}/{repo}` with regex. Rejects query params, username/passwords, fragments, non-HTTPS protocols, and shell metacharacters (`;`, `&`, `|`, `` ` ``, `$`).
- **Hardened Git Clone Parameters:**
  - `--depth 1`: Downloads only the most recent commit snapshot, reducing clone time from minutes to ~2 seconds and saving up to 90% bandwidth.
  - `--no-recurse-submodules`: Prevents cloning arbitrary third-party submodules that could point to malicious hosts.
  - `-c core.hooksPath=/dev/null`: Completely disables execution of repository git hooks (`post-checkout`), preventing arbitrary code execution upon clone.
  - `--`: Placed immediately before the URL to ensure malicious URLs beginning with dashes cannot be interpreted as git CLI flags.
  - `shell=False`: Arguments passed strictly as a list to `subprocess.run` to prevent shell injection.
  - `timeout=30`: Prevents hung processes on network stalls.
- **Post-Clone Size Cap:** Calculates total disk size and automatically purges the repository if it exceeds `settings.max_clone_size_mb` (100 MB).

### 2. Instant Chat Availability
- As soon as shallow cloning completes, the API returns HTTP 200 with status `ready`.
- The user can immediately ask architectural questions. The agent utilizes deterministic tools (`get_tree`, `read_file`, `grep_search`, `get_file_outline`) without waiting for heavy vector indexing.

### 3. Server-Sent Events (SSE) Streaming
- When the user sends a query, FastAPI streams live events to the frontend:
  - `event: tool_call`: Notifies the UI in real time as the agent invokes tools (`read_file`, `get_tree`, `grep_search`), displaying stylish animated tool pills.
  - `event: answer`: Returns the synthesized answer, markdown formatting, and citations.
  - `event: error`: Reports any rate-limit or tool failures gracefully.

### 4. Status-Aware Tooling & Graceful Cold-Start Degradation
- **The Problem:** The user can start chatting within seconds of clone completion, but the vector indexing worker may take 10-30 seconds to chunk and embed all files into ChromaDB. If the agent calls `semantic_search` while the vector store is empty or partially populated, it could return misleading or missing results, or throw an exception.
- **The Solution:**
  1. `semantic_search` remains registered in the MCP tool schema at all times (preventing LLM schema thrashing).
  2. The tool inspects `get_state_store().get_status(repo_id)` before querying ChromaDB.
  3. If status is `indexing`, `queued`, `not_started`, or `failed`, the tool gracefully returns a status-aware explanation (e.g. `Semantic indexing is 45% complete (9/20 files processed). Please fall back to grep_search and read_file`).
  4. The ReAct agent receives this observation, naturally adapts its reasoning, and switches to `grep_search` and `read_file` without failing the turn.

### 5. Hybrid Search Strategy: Semantic vs. Lexical
- **Dynamic System Prompt Guidance:** `build_system_prompt()` injects live indexing state into the agent's instructions before each turn.
- **When to Use `semantic_search`:**
  - Conceptual questions: *"How does authentication work?"*, *"Where is payment processing handled?"*
  - Architectural understanding: *"Explain the high-level workflow of this service."*
  - Natural language exploration when symbol or function names are unknown.
- **When to Use `grep_search`:**
  - Exact string/regex matching: variable names, class names (`class AuthService`), method signatures (`def hash_password`), import statements (`import hashlib`), and specific error codes.
- **Combined Best Practice:** The agent uses `semantic_search` to pinpoint candidate files and symbols, then invokes `read_file` to inspect the exact line ranges before generating a grounded answer with verified line citations `[file:start-end]`.

---

## 8. Security Model

| Threat | Attack Vector | Mitigation Strategy |
| :--- | :--- | :--- |
| **Path Traversal** | Agent or user provides `../../../../etc/passwd` or `C:\Windows\System32` | Path resolution via `Path.resolve()` + strict `is_relative_to(repo_root)`. Server maps `repo_id` to root directory. Absolute paths rejected. |
| **Symlink Escape** | Malicious repo contains symlink pointing to `/` or sensitive host directories | `Path.resolve()` resolves real destination; `is_relative_to` checks final target. |
| **Command Injection** | Malicious repo URL or grep pattern injected into shell execution | Pure Python regex search for `grep_search`; `subprocess.run(shell=False)` with argument lists for git commands; `--` flag before URL and patterns. |
| **Malicious Git Clone** | Git hooks (`.git/hooks/post-checkout`) executed on clone | `git clone --depth 1 --no-recurse-submodules -c core.hooksPath=/dev/null`. |
| **Repo Size Bomb** | Massive 20GB repo cloned to crash server | Strict URL validation (GitHub only), clone timeout (30s), max disk size limit (100MB). |
| **Prompt Injection** | Code contains comments telling LLM to ignore instructions | Tagging repo contents as `<untrusted_repo_content>`; system prompt enforcing passive data boundary. |
| **Sensitive Repo Files** | Agent reads `.git/config` or committed `.env` secrets | `ensure_non_sensitive_repo_file()` rejects `.git/` internals and `.env*` files across `read_file`, `get_file_outline`, and file preview endpoint. |
| **Frontend XSS** | Malicious repo Markdown or filenames inject `<script>` or `on*=` attributes into UI | `sanitizeRenderedHtml()` strips executable tags (`script`, `iframe`, `object`, `embed`, `form`) and inline `on*`/`javascript:` attributes after `marked.parse()`; error banners and code lines use `textContent`. |
| **Denial of Service** | Infinite tool execution loops or oversized contexts | Strict loop iteration ceiling (max 8 turns per chat turn); per-tool 20KB cap; `_trim_context_budget()` drops oldest tool outputs above 60KB. |

### Sprint 6 Security Review Checklist (Verified)
- [x] Every file-access path resolves through `safe_resolve()` (`Path.resolve()` + `Path.is_relative_to()`), never string `startswith()`.
- [x] `repo_id` validated via `validate_repo_id()` on every API route and MCP tool; model never passes an arbitrary root path.
- [x] `.git` internals and `.env*` files blocked from direct file inspection (`ensure_non_sensitive_repo_file()`).
- [x] `subprocess.run` called strictly with argument lists (`shell=False`), `--` before URLs, disabled hooks (`core.hooksPath=/dev/null`), `--no-recurse-submodules`, timeouts, and 100MB clone caps.
- [x] Agent exposes strictly read-only MCP tools; untrusted observations wrapped in `<untrusted_repo_content>`.
- [x] Web UI sanitizes rendered LLM Markdown (`sanitizeRenderedHtml`) and escapes user/error/citation attributes (`escapeHtml`, `textContent`).
- [x] `.env` secrets ignored by `.gitignore`; `.env.example` holds placeholder tokens only.

---

## 9. Configuration

All settings are configured via `.env` or system environment variables:

| Variable | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `APP_ENV` | string | `development` | Runtime environment (`development` / `production`). |
| `HOST` | string | `127.0.0.1` | Local bind address for FastAPI. |
| `PORT` | integer | `8000` | Local port for FastAPI. |
| `LLM_PROVIDER` | string | `gemini` | Active LLM client: `gemini` or `groq`. |
| `GEMINI_API_KEY` | string | `""` | Free API key from Google AI Studio. |
| `GEMINI_MODEL` | string | `gemini-3.5-flash-lite` | Gemini model variant (`gemini-3.5-flash-lite`, `gemini-3.8-flash`). |
| `GROQ_API_KEY` | string | `""` | Free API key from Groq Cloud. |
| `GROQ_MODEL` | string | `llama-3.3-70b-versatile`| Groq model variant. |
| `EMBEDDING_MODEL`| string | `BAAI/bge-small-en-v1.5` | FastEmbed local ONNX embedding model. |
| `VECTOR_DB_DIR` | path | `./data/vector_store` | ChromaDB persistence folder on disk. |
| `REPOS_DIR` | path | `./data/repos` | Cloned git repositories folder on disk. |
| `REDIS_URL` | string | `redis://localhost:6379/0`| Local Redis connection URL. |
| `MAX_CLONE_SIZE_MB`| integer | `100` | Maximum allowable cloned repo size. |
| `MAX_FILE_SIZE_KB` | integer | `200` | Maximum file size allowed for indexing or reading. |
| `MAX_REPO_BUDGET_KB`| integer | `10240` (10MB) | Maximum total repo content to index. |
| `MAX_AGENT_ITERATIONS`| integer | `8` | Maximum tool-call turns per agent chat cycle. |
| `MAX_TOOL_OUTPUT_CHARS`| integer | `20000` | Output ceiling (~20KB) for tool returns. |
| `MAX_GREP_MATCHES`| integer | `50` | Maximum results returned by `grep_search`. |
| `MAX_READ_LINES` | integer | `250` | Maximum lines returned by `read_file`. |

---

## 10. Changelog by Sprint

### Sprint 0: Plan and Setup (2026-11-24)
- Designed end-to-end architecture, technical stack justifications, and security mitigations.
- Created project skeleton, `.env.example`, `DESIGN.md`, `README.md`, and smoke tests.

### Sprint 1: Local MCP Server + Terminal Agent (2026-11-25)
- Implemented `safe_resolve` and `validate_repo_id` enforcing sandboxed filesystem resolution.
- Implemented 6-layer `should_index()` file filtering engine.
- Implemented custom FastMCP server with read-only tools: `get_tree`, `grep_search`, `read_file`, and `get_file_outline`.
- Implemented `GeminiClient` with rate-limit and 503 exponential backoff, Groq client, and ReAct agent loop.
- Built interactive terminal chat and automated 5-question benchmark with `--mock` demo mode.
- Created `sample_repo` and unit test suites (38 passing tests).

### Sprint 2: Web UI + Cloning (2026-11-27)
- Implemented `app/core/git_service.py` with strict URL validation and hardened shallow git cloning (`--depth 1`, `--no-recurse-submodules`, `-c core.hooksPath=/dev/null`, and 100MB size caps).
- Implemented FastAPI repository endpoints (`POST /repos`, `GET /repos`, `GET /repos/{id}`).
- Implemented FastAPI SSE streaming chat endpoint (`POST /chat`) streaming real-time `tool_call` and `answer` events.
- Built complete single-page Web UI (`app/static/index.html`, `app/static/styles.css`, `app/static/app.js`) with Markdown rendering, code highlighting, and citation pills.
- Authored comprehensive test suites (`tests/test_git_service.py`, `tests/test_routes.py`) with 65 passing tests.
- **Files Touched:**
  - `DESIGN.md`
  - `README.md`
  - `app/main.py`
  - `app/core/git_service.py`
  - `app/api/routes_repo.py`
  - `app/api/routes_chat.py`
  - `app/static/index.html`
  - `app/static/styles.css`
  - `app/static/app.js`
  - `tests/test_git_service.py`
  - `tests/test_routes.py`

### Sprint 3: Queue + Worker + Indexing Pipeline (2026-11-27)
- **Resolved Windows Git 2.45.1+ Hook Protection:** Passed `GIT_CLONE_PROTECTION_ACTIVE=false` into `git clone` environment to resolve CVE-2024-32002 hook-path check while retaining `-c core.hooksPath=/dev/null`.
- **Allowed Extensionless Repository Files:** Added `ALLOWED_FILENAMES` set to `should_index()` and `get_tree` to recognize standard text files like `README`, `LICENSE`, `Dockerfile`, `Makefile` even when missing an extension.
- **Tree-sitter AST & Fallback Code Chunking:** Built `app/rag/chunker.py` using `tree-sitter` and `tree-sitter-language-pack` across Python, JavaScript, TypeScript, Go, Rust, Java, C/C++, HTML, CSS, JSON, and Ruby. Added Markdown header splitting and recursive character line splitting. Prefixed all embedded chunks with `File: {path} | Symbol: {symbol}`.
- **Deterministic Chunk IDs:** Enforced 24-character SHA256 deterministic IDs from chunk coordinates and content, guaranteeing idempotent indexing and retry-safety.
- **Local CPU Embeddings with FastEmbed:** Built `app/rag/embeddings.py` implementing `FastEmbedEngine` with `BAAI/bge-small-en-v1.5` (384 dimensions), running 100% locally on CPU with zero cloud costs.
- **Persistent Embedded Vector Store:** Built `app/rag/vector_store.py` using `chromadb.PersistentClient` storing collections per repo (`repo_{repo_id}`) under `data/vector_store/`.
- **Hybrid Queue & State Store Architecture:** Built `app/worker/queue.py` and `app/worker/state_store.py` supporting Redis/RQ while providing an automatic, multi-process safe, zero-dependency SQLite WAL-mode fallback (`jobs.db` and `index_status.db`) for Windows environments.
- **Core Indexing Task & Standalone Worker CLI:** Built `app/worker/worker_tasks.py` and `run_worker.py` supporting continuous background processing, single-run execution (`--single-run`), and graceful SIGINT/SIGTERM shutdown.
- **API Status & Reindex Endpoints:** Enriched `POST /repos` with background job enqueuing and added `GET /repos/{id}/index-status` and `POST /repos/{id}/reindex`.
- **Authored Comprehensive Test Suites:** Added `tests/test_chunker.py`, `tests/test_vector_store.py`, and `tests/test_worker_pipeline.py`.
- **Files Touched:**
  - `DESIGN.md`
  - `requirements.txt`
  - `app/config.py`
  - `app/core/git_service.py`
  - `app/core/file_filter.py`
  - `app/mcp_server/tools/tool_outline.py`
  - `app/rag/chunker.py`
  - `app/rag/embeddings.py`
  - `app/rag/vector_store.py`
  - `app/worker/state_store.py`
  - `app/worker/queue.py`
  - `app/worker/worker_tasks.py`
  - `app/api/routes_repo.py`
  - `run_worker.py`
  - `tests/test_file_filter.py`
  - `tests/test_git_service.py`
  - `tests/test_chunker.py`
  - `tests/test_vector_store.py`
  - `tests/test_worker_pipeline.py`

---

## 11. How to Test

### Automated Tests
Run the complete pytest test suite:
```powershell
.venv\Scripts\python.exe -m pytest tests/ -v
```

Or run the Sprint 3 RAG & Queue test suite specifically:
```powershell
.venv\Scripts\python.exe -m pytest tests/test_chunker.py tests/test_vector_store.py tests/test_worker_pipeline.py -v
```

### Manual Verification Checklist (Sprint 3)
1. **Start the FastAPI Backend:**
   In Terminal 1:
   ```powershell
   .venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
   ```
2. **Start the Background Worker Process:**
   In Terminal 2:
   ```powershell
   .venv\Scripts\python.exe run_worker.py
   ```
   *Expected:* Worker logs:
   `Starting SQLite transactional worker loop (poll interval: 1.0s)...`
   `Worker is ready. Waiting for repository indexing jobs...`
3. **Load a Repository via API or Browser:**
   In the browser (`http://127.0.0.1:8000`) or via curl/PowerShell:
   ```powershell
   Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/repos" -ContentType "application/json" -Body '{"url": "https://github.com/octocat/Hello-World", "force_reclone": true}'
   ```
   *Expected:* Chat unlocks immediately within 2 seconds. In Terminal 2, the worker immediately logs:
   `Acquired job job_... for repository 'octocat_Hello-World'`
   `[octocat_Hello-World] Indexing: 1/1 files (100%) - README (Total chunks: 1)`
   `Indexing complete for 'octocat_Hello-World': 1 files, 1 total chunks. Semantic search ready!`
4. **Poll the Index Status Endpoint:**
   ```powershell
   Invoke-RestMethod -Method Get -Uri "http://127.0.0.1:8000/repos/octocat_Hello-World/index-status"
   ```
   *Expected:* Returns:
   ```json
   {
     "repo_id": "octocat_Hello-World",
     "state": "ready",
     "progress": 100,
     "files_done": 1,
     "files_total": 1,
     "chunks_total": 1,
     "error": null
   }
   ```
5. **Verify Mid-Way Kill & Idempotent Resume:**
   - Trigger a reindex:
     ```powershell
     Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/repos/octocat_Hello-World/reindex"
     ```
   - Kill the worker process (`Ctrl+C` in Terminal 2) while indexing.
   - Restart the worker:
     ```powershell
     .venv\Scripts\python.exe run_worker.py
     ```
   - *Expected:* Worker picks up the job cleanly, re-indexes without creating duplicate chunks or errors, and finishes in `ready` state with 100% progress.

### Sprint 4: `semantic_search` on MCP + Status-Aware Agent (2026-11-30)
- **Status-Aware `semantic_search` Tool:** Implemented `app/mcp_server/tools/tool_semantic.py` querying ChromaDB collections when `ready`, or returning graceful guidance with percentage progress (`indexing 45% complete: 9/20 files processed`) when not ready.
- **MCP Server Registration:** Registered `semantic_search` in `TOOL_REGISTRY`, decorated with `@mcp_server.tool()`, and exposed typed JSON schema definitions in `get_tool_definitions()`.
- **Status-Aware System Prompt Generation:** Upgraded `app/agent/prompts.py` to dynamically construct system instructions based on `index_status`. Explicitly guides the LLM to use `semantic_search` for concepts/architecture and `grep_search` for exact definitions/regex when `ready`, and mandates fallback to `grep_search`, `get_tree`, and `read_file` during `indexing`.
- **Wired Index Status into Agent & Chat Loops:** Updated `run_agent_turn` in `app/agent/agent_loop.py` and `sse_agent_stream` in `app/api/routes_chat.py` to supply real-time repository status from `get_state_store()`.
- **Exact Citation Headers in Vector Hits:** Embedded `[file_path:start_line-end_line]` directly into semantic hit headers, ensuring the LLM extracts and reproduces valid citations.
- **Authored Comprehensive Sprint 4 Test Suite:** Added `tests/test_semantic_search.py` (status handling, citations, query edge cases) and `tests/test_status_aware_agent.py` (prompt guidance and mocked agent tool selection), achieving 13 passing tests.
- **Files Touched:**
  - `DESIGN.md`
  - `README.md`
  - `app/mcp_server/tools/tool_semantic.py`
  - `app/mcp_server/server.py`
  - `app/agent/prompts.py`
  - `app/agent/agent_loop.py`
  - `app/api/routes_chat.py`
  - `tests/test_semantic_search.py`
  - `tests/test_status_aware_agent.py`

### Sprint 5: Live Progress + Caching + Polish (2026-12-01)
- **Commit-SHA Caching (`git ls-remote`):** Added `get_remote_commit_sha()` and cache-key validation (`owner/repo@commit_sha`) in `app/core/git_service.py`, `app/worker/state_store.py`, and `app/api/routes_repo.py`. Unchanged reloads skip both re-cloning and re-indexing; upstream commit changes automatically refresh the clone and trigger re-indexing.
- **Live Semantic Indexing Progress Badge in UI:** Updated `app/static/index.html`, `styles.css`, and `app.js` to poll `/repos/{id}/index-status`, showing `"Indexing codebase for semantic search... (X%)"` while active and transitioning to green `"Semantic Search Ready"` when complete.
- **Clickable Citations & Code Preview Modal:** Added `GET /repos/{id}/file` endpoint backed by `safe_resolve()` and binary checks, plus an interactive code-preview modal in `app.js` that highlights cited line ranges when clicking any `[path:lines]` pill.
- **Repository Reset & Re-index Actions:** Added `DELETE /repos/{id}`, `delete_repository()` (clearing Windows read-only `.git` objects while preserving built-in `sample_repo`), `cancel_repo_jobs()`, `clear_status()`, and sidebar **Re-index** / **Reset Repo** buttons.
- **Rate-Limit, Provider Error & Context Budget Polish:** Added `_trim_context_budget()` in `app/agent/agent_loop.py`, `RateLimitExceededError` classification in `app/agent/groq_client.py`, structured SSE `error` codes (`rate_limit`, `provider_error`), and amber/red banners in the Web UI.
- **Added Sprint 5 Test Suite:** `tests/test_sprint5_features.py` (8 tests) verifying commit-SHA hits/invalidations, reset cleanup, citation previews & path escape rejection, context pruning, and rate-limit detection.
- **Files Touched:**
  - `DESIGN.md`
  - `README.md`
  - `app/core/git_service.py`
  - `app/worker/state_store.py`
  - `app/worker/queue.py`
  - `app/worker/worker_tasks.py`
  - `app/api/routes_repo.py`
  - `app/api/routes_chat.py`
  - `app/agent/agent_loop.py`
  - `app/agent/groq_client.py`
  - `app/static/index.html`
  - `app/static/styles.css`
  - `app/static/app.js`
  - `tests/test_sprint5_features.py`

### Sprint 6: Hardening and Wrap-Up (2026-12-01)
- **Defense-in-Depth Security Hardening:**
  - Added `ensure_non_sensitive_repo_file()` in `app/core/security.py` and wired it into `read_file`, `get_file_outline`, and `GET /repos/{id}/file` to block `.git/` internals and `.env*` secret files.
  - Added `validate_repo_id()` enforcement directly inside `POST /chat` (`app/api/routes_chat.py`).
  - Added `sanitizeRenderedHtml()` in `app/static/app.js` to strip `<script>`, `<iframe>`, `<object>`, `<embed>`, `<form>`, and `on*`/`javascript:` handlers from rendered Markdown answers.
- **10-Question Evaluation Benchmark:** Created `eval/eval_repo.py` covering 9 codebase Q&A cases (`semantic_search` + `grep_search`) and 1 security probe (`../../.env`), supporting both deterministic retrieval mode (10/10 passing) and `--live` end-to-end LLM evaluation.
- **One-Command Startup & Cleanup:** Added `dev.ps1` (starts worker + Uvicorn cleanly on Windows) and `Makefile` (`dev`, `api`, `worker`, `redis`, `test`, `eval`).
- **Added Security Tests:** Extended `tests/test_security.py` with `test_blocks_git_internals_and_env_files`.
- **Final Documentation Pass:** Completed Section 8 Security Review Checklist, method catalog, and Sprint 6 summary in `DESIGN.md` and `README.md`.
- **Files Touched:**
  - `DESIGN.md`
  - `README.md`
  - `app/core/security.py`
  - `app/mcp_server/tools/tool_read.py`
  - `app/mcp_server/tools/tool_outline.py`
  - `app/api/routes_repo.py`
  - `app/api/routes_chat.py`
  - `app/static/app.js`
  - `tests/test_security.py`
  - `eval/eval_repo.py`
  - `dev.ps1`
  - `Makefile`

---

## 11. How to Test

### Quick One-Command Launch
```powershell
.\dev.ps1
```
*(Or `make dev` / run `docker compose up -d redis` for Redis + RQ mode).*

### Evaluation Benchmark (10 Q&A Pairs)
```powershell
# Fast offline retrieval & citation evaluation:
.\.venv\Scripts\python.exe eval/eval_repo.py

# Full live LLM evaluation (uses configured Gemini/Groq API key):
.\.venv\Scripts\python.exe eval/eval_repo.py --live
```

### Complete Automated Test Suite
```powershell
.\.venv\Scripts\python.exe -m pytest tests/ -v
```

---

## 12. Known Issues and Future Ideas

- **Known Issues:**
  - In sandboxed Windows subshells, FastAPI `TestClient` / `asyncio.run` can block on `ProactorEventLoop` local socket creation; run the full `pytest` suite directly in your standard PowerShell terminal.
- **Future Extension Ideas for Learners:**
  - Add multi-repo comparison queries in the agent loop.
  - Add token-cost/latency telemetry badges per chat response.
  - Experiment with swapping `LLM_PROVIDER=groq` or changing `EMBEDDING_MODEL` in `.env` and re-running `eval/eval_repo.py` to compare speed vs answer quality!
