"""Run one coding goal with a hosted model inside the session checkout.

The session terminal starts this module with its cwd set to the worktree.
File tools read and write that directory. The API key stays in the vault.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a coding goal with a hosted model")
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--model", default="")
    parser.add_argument("--output", default="")
    return parser.parse_args(argv)


async def _run(prompt: str, model: str) -> str:
    from gwd import execute_task

    from remote_dev_ctrl.server.inference import (
        build_client,
        resolve_hosted_model,
        source_for_model,
        wire_model_id,
    )

    chosen = resolve_hosted_model(model)
    wire_id = wire_model_id(chosen)
    client = _coding_client(build_client(source_for_model(chosen)))
    project_path = os.getcwd()
    print(f"Hosted goal with {chosen}", flush=True)

    async def on_step(step) -> None:
        kind = getattr(step, "type", "")
        if kind == "tool_call":
            name = getattr(step, "tool_name", "") or "tool"
            print(f"→ {name}", flush=True)
        elif kind == "status" and getattr(step, "content", ""):
            print(step.content, flush=True)
        elif kind == "error":
            print(f"error: {getattr(step, 'content', '')}", flush=True)

    return await execute_task(
        task=prompt,
        project_path=project_path,
        client=client,
        model=wire_id,
        on_step=on_step,
    )


class _CodingClient:
    """Raise the token budget, and keep GLM reasoning short enough to finish tool calls."""

    def __init__(self, inner):
        self._inner = inner

    @property
    def chat(self):
        return self

    @property
    def completions(self):
        return self

    def create(self, **kwargs):
        model = str(kwargs.get("model") or "")
        kwargs["max_tokens"] = max(int(kwargs.get("max_tokens") or 0), 8192)
        if model.startswith("glm-"):
            extra = dict(kwargs.get("extra_body") or {})
            template = dict(extra.get("chat_template_kwargs") or {})
            template.setdefault("reasoning_effort", "low")
            extra["chat_template_kwargs"] = template
            kwargs["extra_body"] = extra
        return self._inner.chat.completions.create(**kwargs)


def _coding_client(inner):
    return _CodingClient(inner)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        result = asyncio.run(_run(args.prompt, args.model))
    except Exception as exc:
        print(f"Hosted goal failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    text = result or ""
    if args.output:
        Path(args.output).write_text(text)
    if text and not text.endswith("\n"):
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
