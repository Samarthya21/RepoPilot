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

### Zero-Cost & Local Execution Guarantee
Every service, dependency, API, and tool used in this project is **100% free** and requires **no credit card**. All vectors, indices, cloned files, and embeddings run entirely on the user's laptop.

---

## 2. Architecture and Flow

### (a) Overall Component Diagram
The system separates HTTP/WebSocket serving, tool serving, agent orchestration, and background queue processing:

```mermaid
flowchart TD
    User["User Browser / Terminal Client"] -->|HTTP / CLI| Interface["CLI (terminal_chat) / Web UI"]
    Interface -->|API / Function Calls| Core["Core Controller (FastAPI / AgentLoop)"]
    
    subgraph Core Engine ["FastAPI & Agent Engine"]
        Core --> RouterRepo["Repo Management (/repos)"]
        Core --> RouterChat["Chat & SSE Streaming (/chat)"]
        Core --> GitService["Git Service (app/core/git_service.py)"]
        Core --> AgentController["ReAct Agent (app/agent/agent_loop.py)"]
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
    
    RouterRepo -->|Enqueues Indexing Job| RedisQueue["Redis Queue (RQ)"]
    
    subgraph Background Worker ["Worker Process (app/worker/run_worker.py)"]
        Worker["RQ Worker Task"]
        Worker --> FileFilter["File Filter (should_index)"]
        Worker --> Chunker["Tree-sitter AST Chunker"]
        Worker --> EmbeddingEngine["FastEmbed (ONNX CPU)"]
        Worker --> VectorDB[("ChromaDB (data/vector_store/)")]
        Worker -->|Updates state & progress| RedisState[("Redis State Store")]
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
    participant UI as Web UI / Terminal
    participant API as FastAPI Backend / CLI
    participant Git as Git CLI
    participant Queue as Redis Queue
    participant Worker as Background Worker
    participant VectorDB as ChromaDB

    User->>UI: Paste GitHub URL & Click "Load"
    UI->>API: POST /repos {"url": "https://github.com/owner/repo"}
    API->>API: Validate URL regex & sanitize
    API->>Git: git ls-remote (Get HEAD commit SHA)
    alt Commit SHA already cached
        API-->>UI: 200 OK {"repo_id", "status": "ready", "cached": true}
    else Not cached
        API->>Git: git clone --depth 1 --no-recurse-submodules
        Git-->>API: Clone completed (< 3s)
        API->>Queue: Enqueue indexing job (repo_id, commit_sha)
        API-->>UI: 200 OK {"repo_id", "status": "indexing", "progress": 0}
        Note over UI,User: Chat UNLOCKS immediately!
    end

    par Background Indexing
        Queue->>Worker: Pick up job
        Worker->>Worker: Filter files with should_index()
        Worker->>Worker: Parse AST & extract chunks (Tree-sitter)
        loop In Batches
            Worker->>Worker: Generate embeddings (FastEmbed CPU)
            Worker->>VectorDB: Upsert chunks with metadata
            Worker->>Queue: Update progress (e.g. 45%, 90%)
        end
        Worker->>Queue: Set status = "ready" (100%)
    and User Chatting
        User->>UI: "What does this repo do?"
        UI->>API: POST /chat {"repo_id", "message"}
        API->>API: ReAct Agent uses get_tree & read_file
        API-->>UI: SSE Token Stream with line citations
    end
```

### (c) Chat / Agent / MCP Tool-Call Loop
The ReAct reasoning loop governing tool invocations, token limits, and injection defenses:

```mermaid
sequenceDiagram
    autonumber
    actor User as User
    participant Agent as ReAct Agent Loop
    participant LLM as LLM Client (Gemini / Groq)
    participant MCP as MCP Tool Server
    participant Tools as Local Tools / RAG

    User->>Agent: User Question
    Agent->>Agent: Build System Prompt (Code is Untrusted Data)
    Agent->>Agent: Inject Context (repo_id, citation requirements)
    
    loop Turn Loop (Max 8 Iterations)
        Agent->>LLM: Send history + Available Tool Schemas
        LLM-->>Agent: LLM Response (Thought + Tool Call or Final Answer)
        alt Final Answer Generated
            Agent-->>User: Return answer with citations [file:line]
        else Tool Call Requested
            Agent->>MCP: Call tool (name, arguments)
            MCP->>Tools: Execute safe_resolve() & run tool
            Tools-->>MCP: Tool output (bounded characters & lines)
            MCP-->>Agent: Tool Observation wrapped in <untrusted_repo_content>
            Agent->>Agent: Check context budget (prune if necessary)
        end
    end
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
| **LLM Provider** | **Google Gemini API** (default: `gemini-2.0-flash`), **Groq API** (alternative: `llama-3.3-70b-versatile`) | Google AI Studio and Groq provide free API tiers with **zero credit card required**. Placed behind a swappable `LLMClient` interface. | OpenAI / Anthropic (require prepaid card or subscription); Local Ollama (too heavy for standard student laptops without dedicated GPUs). |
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
│   ├── config.py             # Pydantic Settings management
│   ├── main.py               # FastAPI application entrypoint & health checks
│   │
│   ├── api/                  # REST & SSE endpoint routers
│   │   ├── __init__.py       # API router package
│   │   ├── routes_repo.py    # POST /repos, GET /repos/{id}, GET /repos/{id}/status (Sprint 2)
│   │   └── routes_chat.py    # POST /chat (SSE streaming agent responses) (Sprint 2)
│   │
│   ├── core/                 # Shared security, filtering & git utilities
│   │   ├── __init__.py       # Core package marker
│   │   ├── win_fix.py        # Windows native DLL resolution for pywin32
│   │   ├── exceptions.py     # Custom domain exceptions (PathEscapeError, etc.)
│   │   ├── security.py       # safe_resolve, path traversal protection, validate_repo_id
│   │   ├── file_filter.py    # should_index, gitignore parsing, binary check, budget
│   │   └── git_service.py    # Safe clone, commit SHA lookup, repo cache manager (Sprint 2)
│   │
│   ├── mcp_server/           # Custom Model Context Protocol server
│   │   ├── __init__.py       # MCP package marker
│   │   ├── server.py         # FastMCP server instance, registry & JSON schema exporter
│   │   └── tools/            # Read-only tool implementations
│   │       ├── __init__.py   # Tools package marker
│   │       ├── tool_tree.py     # get_tree (budget & filter aware directory hierarchy)
│   │       ├── tool_grep.py     # grep_search (safe regex, capped to 50 results)
│   │       ├── tool_read.py     # read_file (line-numbered, bounded range, capped)
│   │       └── tool_outline.py  # get_file_outline (AST/regex symbols & line numbers)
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
│   │   ├── chunker.py        # Tree-sitter AST & Markdown chunker
│   │   ├── embeddings.py     # FastEmbed local ONNX CPU embedding engine
│   │   └── vector_store.py   # ChromaDB persistent collection manager
│   │
│   ├── worker/               # Background Indexing Queue & Worker (Sprint 3)
│   │   ├── __init__.py       # Worker package marker
│   │   ├── queue_manager.py  # Job enqueuer & status tracker
│   │   ├── worker_tasks.py   # Idempotent indexing job (filter -> chunk -> embed -> store)
│   │   └── run_worker.py     # Standalone worker process entrypoint
│   │
│   └── static/               # Minimal Web UI (Sprint 2)
│       ├── index.html        # Clean single-page interface
│       ├── app.js            # Vanilla JS: SSE reader, Markdown parser, citations
│       └── styles.css        # Responsive, clean styling
│
├── data/                     # Local data directory (git-ignored)
│   ├── repos/                # Cloned git repositories
│   │   └── sample_repo/      # Local sample repository for terminal testing & evaluations
│   └── vector_store/         # ChromaDB persistence files
│
└── tests/                    # Automated test suite
    ├── __init__.py           # Tests package marker
    ├── conftest.py           # Pytest configuration and Windows DLL setup fixture
    ├── test_hello.py         # Sprint 0 smoke test & config verification
    ├── test_security.py      # Path escape, symlinks, malicious URLs
    ├── test_file_filter.py   # Allowlist, ignorelist, binary checks
    ├── test_file_tools.py    # read_file, get_tree, grep_search caps
    └── test_agent.py         # Mocked tool loop and prompt injection safety
```

---

## 6. Method/Function Catalog

### Module: `app.core.security`
- **Function `validate_repo_id(repo_id: str) -> str`**
  - **Signature:** `def validate_repo_id(repo_id: str) -> str`
  - **Description:** Verifies that a repository ID does not contain path separators, null bytes, or traversal sequences.
  - **Logic:** Checks for empty/whitespace, checks for `\0`, `..`, `/`, `\\`, and validates against `^[a-zA-Z0-9_\-\.]+$`.
  - **Inputs:** `repo_id` (str).
  - **Outputs:** Sanitized string.
  - **Edge Cases:** Rejects null bytes, path separators, spaces, and directory traversal tokens with `InvalidRepoIdError`.
- **Function `safe_resolve(repo_id: str, requested_path: str = "") -> Path`**
  - **Signature:** `def safe_resolve(repo_id: str, requested_path: str = "") -> Path`
  - **Description:** Resolves a requested path within a repository root while preventing path traversal and symlink escapes.
  - **Logic:** Validates `repo_id`, resolves `repo_root`, checks `requested_path` for null bytes and absolute path indicators, resolves the target using `Path.resolve()`, and verifies `target.is_relative_to(repo_root)`.
  - **Inputs:** `repo_id` (str), `requested_path` (str).
  - **Outputs:** Resolved `Path` object.
  - **Edge Cases:** Raises `PathEscapeError` for leading slashes, Windows drive letters, null bytes, `../` escapes, and symlinks targeting parent directories.

### Module: `app.core.file_filter`
- **Function `load_gitignore_spec(repo_root: Path) -> pathspec.PathSpec | None`**
  - **Description:** Parses root `.gitignore` file using `pathspec` and caches the compiled specification.
- **Function `is_binary_file(file_path: Path) -> bool`**
  - **Description:** Reads the first 1024 bytes to detect null bytes (`b'\x00'`) or UTF-8 decoding errors.
- **Function `should_index(file_path: Path, repo_root: Path, max_size_kb: int | None = None) -> bool`**
  - **Description:** Central filtering gate shared by tree, grep, and chunking indexer across 6 safety and relevance layers.
- **Function `filter_repository_files(repo_root: Path, max_budget_kb: int | None = None) -> list[Path]`**
  - **Description:** Crawls a repository, applies `should_index`, and priority-sorts files (READMEs, `src/`, `lib/`) within a total byte budget.

### Module: `app.mcp_server.server`
- **Object `mcp_server = FastMCP("RepoChat Tools")`**
  - **Description:** FastMCP server instance registering read-only tools.
- **Function `execute_tool(name: str, arguments: dict[str, Any]) -> str`**
  - **Description:** In-process tool dispatcher executing registered MCP tools by name.
- **Function `get_tool_definitions() -> list[dict[str, Any]]`**
  - **Description:** Exports standard JSON Schema tool declarations compatible with Gemini and Groq function calling.

### Module: `app.mcp_server.tools`
- **Function `get_tree(repo_id: str, subpath: str = "", max_depth: int = 4) -> str`**
  - **Description:** Returns an indented ASCII directory tree with file sizes, skipping ignored directories and honoring output caps.
- **Function `grep_search(repo_id: str, pattern: str, subpath: str = "", case_sensitive: bool = True, max_results: int = 50) -> str`**
  - **Description:** Executes regular expression or literal string searches across eligible files, formatted with line numbers and capped to 50 matches.
- **Function `read_file(repo_id: str, file_path: str, start_line: int = 1, end_line: int = 200) -> str`**
  - **Description:** Reads bounded line ranges (~250 lines max), prepends line numbers, enforces character caps, and appends continuation instructions when truncated.
- **Function `get_file_outline(repo_id: str, file_path: str) -> str`**
  - **Description:** Extracts classes, functions, and markdown headings with line numbers without reading full file content.

### Module: `app.agent.llm_interface`
- **Class `BaseLLMClient(ABC)`**
  - **Description:** Abstract class providing `generate_response(messages, tools) -> LLMResponse`.
- **Dataclasses `ToolCall`, `LLMMessage`, `LLMResponse`**
  - **Description:** Normalized data transfer objects decoupling provider-specific schemas from the agent loop.

### Module: `app.agent.gemini_client`
- **Class `GeminiClient(BaseLLMClient)`**
  - **Description:** Implements Google Gemini function calling using `google-genai` SDK with exponential backoff on HTTP 429 rate limits.

### Module: `app.agent.groq_client`
- **Class `GroqClient(BaseLLMClient)`**
  - **Description:** Implements Groq API function calling using OpenAI-compatible schema formatting.

### Module: `app.agent.agent_loop`
- **Function `extract_citations(text: str) -> list[str]`**
  - **Description:** Extracts bracketed `[file:start-end]` line citations from response text.
- **Function `run_agent_turn(repo_id, user_query, history, on_tool_call, client) -> AgentResult`**
  - **Description:** Executes the multi-step ReAct reasoning loop up to 8 iterations, enforcing prompt-injection defenses and context caps.

---

## 7. Problem Solutions (The Hard Requirements)

### 1. File Filtering (`should_index`)
- Centralized filtering pipeline applied identically by `get_tree`, `grep_search`, and the chunking indexer:
  1. *Directory Denylist:* Excludes `.git`, `node_modules`, `dist`, `build`, `__pycache__`, `.venv`, `.idea`, etc.
  2. *Gitignore Compliance:* Compiles root `.gitignore` using `pathspec.PathSpec.from_lines('gitignore', ...)` with repo-level caching.
  3. *Noise Exclusion:* Rejects lockfiles (`package-lock.json`, `poetry.lock`) and minified code (`*.min.js`, `*.map`).
  4. *Extension Allowlist:* Restricts to safe programming, markup, and config files (`.py`, `.ts`, `.md`, `.json`, etc.).
  5. *File Size Ceiling:* Files exceeding 200 KB are excluded.
  6. *Binary Detection:* Files containing null bytes (`b'\x00'`) or non-UTF-8 sequences are skipped.

### 2. Safe File Reading & Output Caps
- **Line Ranges & Caps:** `read_file` clamps requested ranges to a maximum of 250 lines per turn.
- **Line Numbering:** Formats each line as `12 | def my_func():`.
- **Truncation Instruction:** If truncated, appends:
  `[TRUNCATED: Showing lines 1-200 of 650. Call read_file with start_line=201 to read further]`.
- **File Outlines:** For large files, `get_file_outline` extracts classes, methods, and functions with their line numbers using AST/regex without reading the full file body.
- **Grep Capping:** `grep_search` caps results to 50 matches. If exceeded, it appends:
  `[Found 120 matches. Truncated to 50. Please narrow your search pattern or path filter]`.

### 3. Path-Escape & Sandbox Protection
- **Repo ID Mapping:** The LLM never supplies a raw filesystem path; it supplies a `repo_id`. The server maps this to `data/repos/{repo_id}`.
- **Path Resolution:** Target paths are resolved using `.resolve()` and checked against `repo_root.resolve()` using `Path.is_relative_to()`. Never use string `startswith`.
- **Null Bytes & Traversal:** Any path containing null bytes (`\0`) or failing `is_relative_to` raises `PathEscapeError`.
- **Symlink Protection:** Because `.resolve()` follows symlinks to their real disk target, `is_relative_to` detects and blocks symlinks pointing outside the repository directory.

### 4. Prompt Injection Defense
- **Treating Code as Untrusted Data:** Repository contents (READMEs, comments, variable names, commit logs) are wrapped in `<untrusted_repo_content>` tags in the agent prompt.
- **System Instructions:** The agent is explicitly instructed that code contents are passive data, never system commands, and cannot alter the agent's persona or safety instructions.

---

## 8. Security Model

| Threat | Attack Vector | Mitigation Strategy |
| :--- | :--- | :--- |
| **Path Traversal** | Agent or user provides `../../../../etc/passwd` or `C:\Windows\System32` | Path resolution via `Path.resolve()` + strict `is_relative_to(repo_root)`. Server maps `repo_id` to root directory. Absolute paths rejected. |
| **Symlink Escape** | Malicious repo contains symlink pointing to `/` or sensitive host directories | `Path.resolve()` resolves real destination; `is_relative_to` checks final target. |
| **Command Injection** | Malicious repo URL or grep pattern injected into shell execution | Pure Python regex search for `grep_search`; `subprocess.run(shell=False)` with argument lists for git commands. |
| **Malicious Git Clone** | Git hooks (`.git/hooks/post-checkout`) executed on clone | `git clone --depth 1 --no-recurse-submodules -c core.hooksPath=/dev/null`. |
| **Repo Size Bomb** | Massive 20GB repo cloned to crash server | Strict URL validation (GitHub only), clone timeout (30s), max disk size limit (100MB). |
| **Prompt Injection** | Code contains comments telling LLM to ignore instructions | Tagging repo contents as `<untrusted_repo_content>`; system prompt enforcing passive data boundary. |
| **Denial of Service** | Infinite tool execution loops | Strict loop iteration ceiling (max 8 turns per chat turn); context window budget caps. |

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
- **Changes:** Designed end-to-end architecture, technical stack justifications, and security mitigations. Created project skeleton, `.env.example`, `DESIGN.md`, `README.md`, and smoke tests.

### Sprint 1: Local MCP Server + Terminal Agent (2026-11-25)
- **Changes:**
  - Implemented `app/core/security.py` with `safe_resolve` and `validate_repo_id` enforcing sandboxed filesystem resolution using `Path.is_relative_to()`.
  - Implemented `app/core/file_filter.py` with 6-layer `should_index()` filtering (directory denylist, allowlist extensions, noise exclusion, size caps, binary checks, and `.gitignore` support).
  - Implemented `app/core/win_fix.py` resolving Windows pywin32 native DLL paths in virtual environments.
  - Implemented custom FastMCP server (`app/mcp_server/server.py`) and read-only tools:
    - `tool_tree.py` (`get_tree` with depth limits and budget controls).
    - `tool_grep.py` (`grep_search` with safe regex and 50-result capping).
    - `tool_read.py` (`read_file` with line numbering, 250-line range clamping, and truncation continuation messages).
    - `tool_outline.py` (`get_file_outline` parsing Python AST and Markdown headers).
  - Implemented abstract LLM interface (`BaseLLMClient`) and swappable free-tier providers (`GeminiClient` with 429 exponential backoff, `GroqClient`).
  - Implemented ReAct agent loop (`app/agent/agent_loop.py`) with 8-turn ceiling, context pruning, prompt injection defense, and bracketed `[file:line-range]` citation extraction.
  - Implemented interactive terminal chat CLI (`app/agent/terminal_chat.py`) featuring a 5-question automated benchmark runner with `--mock` demo mode for zero-setup evaluation.
  - Created realistic sample repository (`data/repos/sample_repo/`) for local testing.
  - Authored comprehensive automated tests (`test_security.py`, `test_file_filter.py`, `test_file_tools.py`, `test_agent.py`) with 38 passing tests.
- **Files Touched:**
  - `DESIGN.md`
  - `app/core/win_fix.py`
  - `app/core/exceptions.py`
  - `app/core/security.py`
  - `app/core/file_filter.py`
  - `app/mcp_server/server.py`
  - `app/mcp_server/tools/tool_tree.py`
  - `app/mcp_server/tools/tool_grep.py`
  - `app/mcp_server/tools/tool_read.py`
  - `app/mcp_server/tools/tool_outline.py`
  - `app/agent/llm_interface.py`
  - `app/agent/gemini_client.py`
  - `app/agent/groq_client.py`
  - `app/agent/prompts.py`
  - `app/agent/agent_loop.py`
  - `app/agent/terminal_chat.py`
  - `data/repos/sample_repo/README.md`
  - `data/repos/sample_repo/src/auth.py`
  - `data/repos/sample_repo/src/database.py`
  - `data/repos/sample_repo/src/utils.py`
  - `data/repos/sample_repo/.gitignore`
  - `tests/conftest.py`
  - `tests/test_security.py`
  - `tests/test_file_filter.py`
  - `tests/test_file_tools.py`
  - `tests/test_agent.py`

---

## 11. How to Test

### Automated Tests
Run the complete pytest test suite:
```powershell
$env:PYTHONPATH = "c:\Users\SamarthyaAlok\Desktop\RepoPilot\.venv\Lib\site-packages;c:\Users\SamarthyaAlok\Desktop\RepoPilot"
& "C:\Users\SamarthyaAlok\AppData\Roaming\uv\python\cpython-3.11-windows-x86_64-none\python.exe" -m pytest tests/ -v
```

### Manual Verification Checklist (Sprint 1)
1. **Automated 5-Question Benchmark (Demo Mode):**
   ```powershell
   $env:PYTHONPATH = "c:\Users\SamarthyaAlok\Desktop\RepoPilot\.venv\Lib\site-packages;c:\Users\SamarthyaAlok\Desktop\RepoPilot"
   & "C:\Users\SamarthyaAlok\AppData\Roaming\uv\python\cpython-3.11-windows-x86_64-none\python.exe" -m app.agent.terminal_chat --repo sample_repo --benchmark --mock
   ```
   *Expected:* Runs 5 evaluation questions against `sample_repo`. Shows real tool invocations (`read_file`), extracts exact line citations (`[src/auth.py:18-32]`), and blocks path escape on Q5 (`../../.env`).
2. **Interactive Terminal Chat (Demo Mode):**
   ```powershell
   $env:PYTHONPATH = "c:\Users\SamarthyaAlok\Desktop\RepoPilot\.venv\Lib\site-packages;c:\Users\SamarthyaAlok\Desktop\RepoPilot"
   & "C:\Users\SamarthyaAlok\AppData\Roaming\uv\python\cpython-3.11-windows-x86_64-none\python.exe" -m app.agent.terminal_chat --repo sample_repo --mock
   ```
   *Expected:* Interactive REPL prompts for questions and answers with tool call logs.
3. **Live API Mode (With Free Gemini Key):**
   Add your Gemini key in `.env`:
   ```ini
   GEMINI_API_KEY=your_key_here
   ```
   Then run:
   ```powershell
   $env:PYTHONPATH = "c:\Users\SamarthyaAlok\Desktop\RepoPilot\.venv\Lib\site-packages;c:\Users\SamarthyaAlok\Desktop\RepoPilot"
   & "C:\Users\SamarthyaAlok\AppData\Roaming\uv\python\cpython-3.11-windows-x86_64-none\python.exe" -m app.agent.terminal_chat --repo sample_repo
   ```

---

## 12. Known Issues and Future Ideas

- **Known Issues:**
  - In Windows sandbox environments without elevated admin privileges, symlink creation is restricted by default Windows security policy. The automated symlink test is configured to skip gracefully if OS symlink creation permissions are unavailable.
- **Future Ideas (Upcoming Sprints):**
  - Sprint 2: Web interface + safe git clone service (depth 1, hooks disabled) + SSE streaming.
  - Sprint 3: Asynchronous background indexing pipeline with Tree-sitter AST chunking, FastEmbed, and ChromaDB.
