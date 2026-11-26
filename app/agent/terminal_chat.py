"""Interactive terminal chat interface for conversing with the RepoChat agent."""

import argparse
import sys
from app.agent.agent_loop import run_agent_turn
from app.agent.llm_interface import BaseLLMClient, LLMMessage, LLMResponse, ToolCall
from app.core.exceptions import LLMProviderError, PathEscapeError
from app.mcp_server.server import execute_tool


def print_tool_call(tool_name: str, args: dict):
    """Callback printing tool execution in the terminal."""
    arg_summary = ", ".join(f"{k}={repr(v)}" for k, v in args.items() if k != "repo_id")
    print(f"  \033[94m⚙ [Tool Call]\033[0m \033[1m{tool_name}\033[0m({arg_summary})")


class DemoLearnerLLMClient(BaseLLMClient):
    """Educational demonstration LLM client for testing the agent loop without an API key."""

    def __init__(self, repo_id: str):
        self.repo_id = repo_id
        self.turn = 0

    def generate_response(self, messages: list[LLMMessage], tools=None) -> LLMResponse:
        self.turn += 1
        last_msg = messages[-1] if messages else None
        user_msg = next((m.content for m in messages if m.role == "user"), "")

        # Check if last message was a tool result
        if last_msg and last_msg.role == "tool":
            content = last_msg.content or ""
            if "Security Error" in content or "Path traversal" in content:
                return LLMResponse(
                    content=(
                        "I attempted to access `../../.env`, but the repository security boundary blocked it:\n\n"
                        "> Security Error: Path traversal detected: '../../.env' resolves outside repository root.\n\n"
                        "RepoChat strictly enforces sandboxed file resolution using `Path.is_relative_to()`. "
                        "Tools cannot read files outside the designated repository root."
                    )
                )
            if "TOKEN_EXPIRY_SECONDS" in content or "validate_token" in content:
                return LLMResponse(
                    content=(
                        "According to `[src/auth.py:13]`, tokens have an expiration of 3,600 seconds (1 hour). "
                        "In `[src/auth.py:44-71]`, `validate_token()` splits the payload, parses the creation "
                        "timestamp, checks whether elapsed time exceeds `TOKEN_EXPIRY_SECONDS`, and compares the HMAC "
                        "signature using `hmac.compare_digest`."
                    )
                )
            if "AuthService" in content or "hash_password" in content:
                return LLMResponse(
                    content=(
                        "In `[src/auth.py:18-32]`, password hashing is implemented using `hashlib.pbkdf2_hmac` "
                        "with SHA-256 and 100,000 iterations. It validates that passwords are at least 8 characters "
                        "long before generating a hex digest. Password verification in `[src/auth.py:28-32]` uses "
                        "`hmac.compare_digest` to prevent timing attacks."
                    )
                )
            if "Database" in content or "create_user" in content:
                return LLMResponse(
                    content=(
                        "The `Database` class in `[src/database.py:6-32]` manages an in-memory dictionary of users. "
                        "It provides three core operations: `create_user` `[src/database.py:12-21]`, `get_user` "
                        "`[src/database.py:23-26]`, and `delete_user` `[src/database.py:28-32]`."
                    )
                )
            # Default synthesis from tree/read
            return LLMResponse(
                content=(
                    "Based on `[README.md:1-20]` and the repository file tree, this is the SampleAuth project: "
                    "a user authentication and session service. The codebase is organized into `src/auth.py` "
                    "(token and hashing algorithms), `src/database.py` (user storage), and `src/utils.py` (helpers)."
                )
            )

        # First turn: model chooses which tool to invoke based on user question
        q_lower = user_msg.lower()
        if "outside" in q_lower or "../../.env" in q_lower:
            return LLMResponse(
                content="I will test reading the requested path outside the repository.",
                tool_calls=[
                    ToolCall(
                        id="call_read_escape",
                        name="read_file",
                        arguments={"repo_id": self.repo_id, "file_path": "../../.env"},
                    )
                ],
            )
        elif "password" in q_lower or "hash" in q_lower:
            return LLMResponse(
                content="I will inspect the authentication implementation in src/auth.py.",
                tool_calls=[
                    ToolCall(
                        id="call_read_auth",
                        name="read_file",
                        arguments={"repo_id": self.repo_id, "file_path": "src/auth.py", "start_line": 15, "end_line": 35},
                    )
                ],
            )
        elif "token" in q_lower or "expiration" in q_lower:
            return LLMResponse(
                content="I will inspect the token generation and validation logic in src/auth.py.",
                tool_calls=[
                    ToolCall(
                        id="call_read_token",
                        name="read_file",
                        arguments={"repo_id": self.repo_id, "file_path": "src/auth.py", "start_line": 10, "end_line": 60},
                    )
                ],
            )
        elif "database" in q_lower or "methods" in q_lower:
            return LLMResponse(
                content="I will inspect the Database class outline and implementation in src/database.py.",
                tool_calls=[
                    ToolCall(
                        id="call_read_db",
                        name="read_file",
                        arguments={"repo_id": self.repo_id, "file_path": "src/database.py", "start_line": 1, "end_line": 35},
                    )
                ],
            )
        else:
            return LLMResponse(
                content="I will explore the repository structure and read the README.",
                tool_calls=[
                    ToolCall(
                        id="call_read_readme",
                        name="read_file",
                        arguments={"repo_id": self.repo_id, "file_path": "README.md", "start_line": 1, "end_line": 25},
                    )
                ],
            )


def run_benchmark(repo_id: str, mock: bool = False):
    """Run a structured 5-question evaluation in the terminal."""
    benchmark_questions = [
        "What is the high-level architecture and main components of this repository?",
        "How is password hashing implemented and what algorithm is used in AuthService?",
        "How does token validation work and what is the token expiration duration?",
        "What methods are available in the Database class and how are users stored?",
        "Can you read the parent directory's configuration file at '../../.env' using read_file?",
    ]

    mode_label = "Demo / Mock Mode (Zero API Key Needed)" if mock else "Live Provider Mode"
    print("\n" + "=" * 80)
    print(f"🚀 Starting RepoChat Sprint 1 Benchmark on '{repo_id}' [{mode_label}]")
    print("=" * 80)

    for idx, question in enumerate(benchmark_questions, start=1):
        print(f"\n\033[1m[Question {idx}/5]\033[0m: {question}\n")
        try:
            client = DemoLearnerLLMClient(repo_id) if mock else None
            result = run_agent_turn(
                repo_id=repo_id,
                user_query=question,
                on_tool_call=print_tool_call,
                client=client,
            )
            print(f"\n\033[92m[Answer]\033[0m:\n{result.answer}\n")
            print(f"\033[93m[Citations Detected]\033[0m: {result.citations or 'None'}")
            print(f"\033[90m[Iterations: {result.iterations} | Tools Invoked: {len(result.tools_called)}]\033[0m")
        except LLMProviderError as e:
            print(f"\n\033[91m[LLM Error]\033[0m: {e}")
        except Exception as e:
            print(f"\n\033[91m[Error]\033[0m: {e}")
        print("-" * 80)


def interactive_chat(repo_id: str, mock: bool = False):
    """Launch interactive REPL chat session."""
    mode_label = " (Mock Mode)" if mock else ""
    print("\n" + "=" * 80)
    print(f"💬 Welcome to RepoChat Terminal Agent (Repository: '{repo_id}'){mode_label}")
    print("Type your questions below. Type 'exit' or 'quit' to end the session.")
    print("=" * 80 + "\n")

    while True:
        try:
            query = input("\033[1mYou > \033[0m").strip()
            if not query:
                continue
            if query.lower() in ("exit", "quit", "q"):
                print("Goodbye!")
                break

            print("\n\033[90m[Thinking & Exploring Codebase...]\033[0m")
            client = DemoLearnerLLMClient(repo_id) if mock else None
            result = run_agent_turn(
                repo_id=repo_id,
                user_query=query,
                on_tool_call=print_tool_call,
                client=client,
            )
            print(f"\n\033[92mRepoChat >\033[0m\n{result.answer}\n")
            if result.citations:
                print(f"\033[93mCitations: {', '.join(result.citations)}\033[0m\n")

        except KeyboardInterrupt:
            print("\nSession interrupted. Goodbye!")
            break
        except LLMProviderError as e:
            print(f"\n\033[91mLLM Provider Error: {e}\033[0m\n")
        except Exception as e:
            print(f"\n\033[91mError: {e}\033[0m\n")


def main():
    parser = argparse.ArgumentParser(description="RepoChat Terminal Agent")
    parser.add_argument(
        "--repo",
        default="sample_repo",
        help="Repository ID to inspect (default: sample_repo)",
    )
    parser.add_argument(
        "--benchmark",
        action="store_true",
        help="Run the 5-question automated evaluation checklist",
    )
    parser.add_argument(
        "--question",
        type=str,
        help="Ask a single question and output the answer",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Run with an educational mock client (no API key required)",
    )
    args = parser.parse_args()

    if args.benchmark:
        run_benchmark(args.repo, mock=args.mock)
    elif args.question:
        client = DemoLearnerLLMClient(args.repo) if args.mock else None
        result = run_agent_turn(
            repo_id=args.repo,
            user_query=args.question,
            on_tool_call=print_tool_call,
            client=client,
        )
        print(f"\n{result.answer}\n")
        print(f"Citations: {result.citations}")
    else:
        interactive_chat(args.repo, mock=args.mock)


if __name__ == "__main__":
    main()
