"""Read the work trace of a job from the provider's own session transcript (ADR-0022).

The transcript formats are private to each CLI and can change. So this reader keeps only a few
well-known fields and reports a clear reason when it cannot read a transcript. It never stores
what it reads.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any, Iterator

MAX_STEPS = 400
MESSAGE_LIMIT = 4000
INPUT_LIMIT = 1000
OUTPUT_LIMIT = 2000
# Claude and Codex session IDs are UUIDs. The check also keeps glob characters out of the paths.
SESSION_ID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
# Short keys that say what a Claude tool call did, in order of preference.
INPUT_KEYS = ("command", "file_path", "pattern", "path", "url", "query", "description", "prompt")
UNREADABLE = {
    "gemini": "Gemini (Antigravity) stores its sessions in a format that Relay cannot read.",
}


def short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + f"\n… ({len(text) - limit} more characters)"


def claude_home() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def transcript_path(provider: str, session_id: str) -> Path | None:
    if not SESSION_ID.fullmatch(session_id):
        return None
    if provider == "claude":
        matches = (claude_home() / "projects").glob(f"*/{session_id}.jsonl")
    elif provider == "codex":
        matches = (codex_home() / "sessions").glob(f"*/*/*/rollout-*-{session_id}.jsonl")
    else:
        return None
    return next(iter(sorted(matches)), None)


def records(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue  # A transcript that is still being written can end in a partial line.
            if isinstance(record, dict):
                yield record


def block_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for block in content:
        if isinstance(block, dict) and isinstance(block.get("text"), str):
            parts.append(block["text"])
        elif isinstance(block, dict) and block.get("type") == "image":
            parts.append("[image]")
    return "\n".join(parts)


def claude_input(value: object) -> str:
    if isinstance(value, dict):
        for key in INPUT_KEYS:
            if isinstance(value.get(key), str):
                return value[key]
    return json.dumps(value, ensure_ascii=False)


def claude_steps(path: Path) -> tuple[list[dict[str, Any]], int]:
    steps: list[dict[str, Any]] = []
    calls: dict[str, dict[str, Any]] = {}
    hidden = 0
    for record in records(path):
        message = record.get("message")
        # Sidechain lines belong to subagents. Their own transcripts hold that work.
        if record.get("isSidechain") or not isinstance(message, dict):
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if record.get("type") == "assistant" and kind == "text" and block.get("text", "").strip():
                steps.append({"kind": "message", "text": short(block["text"], MESSAGE_LIMIT)})
            elif record.get("type") == "assistant" and kind == "thinking":
                hidden += not block.get("thinking")
            elif record.get("type") == "assistant" and kind == "tool_use":
                step = {"kind": "tool", "name": str(block.get("name") or "tool"),
                        "input": short(claude_input(block.get("input")), INPUT_LIMIT), "output": None, "error": False}
                steps.append(step)
                calls[str(block.get("id"))] = step
            elif record.get("type") == "user" and kind == "tool_result":
                step = calls.get(str(block.get("tool_use_id")))
                if step is not None:
                    step.update(output=short(block_text(block.get("content")), OUTPUT_LIMIT),
                                error=bool(block.get("is_error")))
    return steps, hidden


def codex_steps(path: Path) -> tuple[list[dict[str, Any]], int]:
    steps: list[dict[str, Any]] = []
    calls: dict[str, dict[str, Any]] = {}
    hidden = 0
    for record in records(path):
        payload = record.get("payload")
        if record.get("type") != "response_item" or not isinstance(payload, dict):
            continue
        kind = payload.get("type")
        if kind == "message" and payload.get("role") == "assistant":
            text = block_text(payload.get("content"))
            if text.strip():
                steps.append({"kind": "message", "text": short(text, MESSAGE_LIMIT)})
        elif kind == "reasoning":
            hidden += not any(isinstance(item, dict) and item.get("text") for item in payload.get("summary") or [])
        elif kind in ("custom_tool_call", "function_call"):
            value = payload.get("input") if kind == "custom_tool_call" else payload.get("arguments")
            step = {"kind": "tool", "name": str(payload.get("name") or "tool"),
                    "input": short(value if isinstance(value, str) else json.dumps(value), INPUT_LIMIT),
                    "output": None, "error": False}
            steps.append(step)
            calls[str(payload.get("call_id"))] = step
        elif kind in ("custom_tool_call_output", "function_call_output"):
            step = calls.get(str(payload.get("call_id")))
            if step is not None:
                output = payload.get("output")
                step["output"] = short(block_text(output) if not isinstance(output, dict)
                                       else json.dumps(output), OUTPUT_LIMIT)
    return steps, hidden


def read_trace(provider: str | None, session_id: str | None) -> dict[str, Any]:
    if provider in UNREADABLE:
        return {"available": False, "reason": UNREADABLE[provider]}
    if provider not in ("claude", "codex") or not session_id:
        return {"available": False, "reason": "This job has no provider session to read."}
    path = transcript_path(provider, session_id)
    if path is None:
        return {"available": False, "reason": "The provider's session transcript is not on this computer."}
    steps, hidden = (claude_steps if provider == "claude" else codex_steps)(path)
    return {"available": True, "provider": provider, "steps": steps[:MAX_STEPS],
            "truncated": len(steps) > MAX_STEPS, "hidden_reasoning": hidden}
