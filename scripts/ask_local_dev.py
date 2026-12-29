#!/usr/bin/env python3
"""Interactive local development Ask (LOCAL_DEV_V1).

A minimal REPL over the versioned development session: local Ollama
inference, Tapio's deterministic tools and the optional AI-Core
knowledge boundary. It is separate from the accepted operational pilot
and never activates it.

The trusted knowledge configuration is supplied by environment
(TAPIO_AI_CORE_MCP_CONFIG / TAPIO_AI_CORE_REPO) or by --config/--repo;
no private paths or credentials are stored in this repository. Without
that configuration the session runs with deterministic tools only and
reports the knowledge gap explicitly.

Usage:
  .venv/bin/python scripts/ask_local_dev.py
  .venv/bin/python scripts/ask_local_dev.py --question "..."
  .venv/bin/python scripts/ask_local_dev.py \
      --config ~/.ai-core/mcp/tapio.json --repo ~/Developer/AI-Core
"""

import argparse
import asyncio
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from tapio.agent.local_dev import LocalAssistantSession  # noqa: E402
from tapio.agent.providers.ollama import OllamaError, OllamaModel  # noqa: E402
from tapio.tools.internal import internal_registry  # noqa: E402


def present(result):
    """Sanitized console output: status, answer, citations and gaps only."""
    print(f"\n[{result['status']}] rounds={result.get('model_rounds')}")
    if result.get("answer"):
        print(result["answer"])
    for citation in result.get("citations", []):
        print(
            f"  cite {citation['evidence_handle']} <- {citation['tool']} "
            f"(call {citation['call_index']})"
        )
    for gap in result.get("gaps", []):
        print(f"  gap {gap}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--question", default="", help="one-shot question, then exit")
    parser.add_argument("--config", default="", help="trusted knowledge config path")
    parser.add_argument("--repo", default="", help="AI-Core checkout path")
    arguments = parser.parse_args()
    if arguments.question and len(arguments.question) > 8000:
        raise SystemExit("question is too long")

    # Reasoning is enabled for the development session: the local model
    # converges more reliably on correct tool use and stop conditions with
    # thinking on. This is a development-only setting and does not change
    # the accepted operational pilot configuration.
    adapter = OllamaModel(think=True)
    try:
        verified = adapter.verify_route()
    except OllamaError as exc:
        # Explicit and non-fatal: the local route is a development dependency.
        raise SystemExit(
            f"local inference route unavailable ({exc}); start Ollama and retry"
        ) from None
    print(
        f"LOCAL_DEV_V1 development session (not the accepted pilot). "
        f"model={verified['model']} capabilities={verified['capabilities']}"
    )

    registry = internal_registry(
        audit_path=Path(tempfile.gettempdir()) / "tapio_local_dev_audit.jsonl"
    )
    try:
        with LocalAssistantSession.open(
            registry,
            adapter,
            config_path=arguments.config or None,
            repo=arguments.repo or None,
        ) as session:
            if arguments.question:
                present(asyncio.run(session.ask(arguments.question)))
                return 0
            print("Type a question; 'quit' or Ctrl-D exits.")
            while True:
                try:
                    question = input("\nask> ")
                except (EOFError, KeyboardInterrupt):
                    break
                if question.strip().lower() in {"quit", "exit"}:
                    break
                try:
                    present(asyncio.run(session.ask(question)))
                except PermissionError as exc:
                    print(f"[DENIED] {exc}")
                except ValueError as exc:
                    print(f"[INVALID] {exc}")
    except PermissionError as exc:
        raise SystemExit(f"disclosure not authorized: {exc}") from None
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
