"""Read the work trace of a job from the provider's own session transcript (ADR-0022).

The transcript formats are private to each CLI and can change. So this reader keeps only a few
well-known fields and reports a clear reason when it cannot read a transcript. It never stores
what it reads. The same reader shows the chat that started a job (ADR-0040).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Iterator

from host_session import SESSION_ID

MAX_STEPS = 400
MESSAGE_LIMIT = 4000
INPUT_LIMIT = 1000
OUTPUT_LIMIT = 2000
# Short keys that say what a Claude tool call did, in order of preference.
INPUT_KEYS = ("command", "file_path", "pattern", "path", "url", "query", "description", "prompt")
GEMINI_INPUT_KEYS = ("CommandLine", "Path", "query", "focus", "Prompt", "Message", "intention")
# Antigravity starts each tool result with these lines.
GEMINI_RESULT_HEADERS = ("Created At:", "Completed At:")


def short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + f"\n… ({len(text) - limit} more characters)"


def claude_home() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def gemini_home() -> Path:
    return Path.home() / ".gemini"


def transcript_path(provider: str, session_id: str) -> Path | None:
    if not SESSION_ID.fullmatch(session_id):
        return None
    if provider == "claude":
        matches = (claude_home() / "projects").glob(f"*/{session_id}.jsonl")
    elif provider == "codex":
        matches = (codex_home() / "sessions").glob(f"*/*/*/rollout-*-{session_id}.jsonl")
    elif provider == "gemini":
        # The CLI and the editor have their own folders. A backup folder can hold an old copy.
        found = gemini_home().glob(f"antigravity*/brain/{session_id}/.system_generated/logs/transcript.jsonl")
        return max(found, key=lambda path: path.stat().st_mtime, default=None)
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


def gemini_input(value: object) -> str:
    if not isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    for key in GEMINI_INPUT_KEYS:
        text = value.get(key)
        if isinstance(text, str):
            try:
                decoded = json.loads(text)  # Antigravity can store an argument as a JSON string.
            except json.JSONDecodeError:
                return text
            return decoded if isinstance(decoded, str) else text
    return json.dumps(value, ensure_ascii=False)


def gemini_output(content: object) -> str:
    lines = block_text(content).split("\n")
    while lines and lines[0].startswith(GEMINI_RESULT_HEADERS):
        lines.pop(0)
    return "\n".join(lines)


def gemini_steps(path: Path) -> tuple[list[dict[str, Any]], int]:
    steps: list[dict[str, Any]] = []
    waiting: list[dict[str, Any]] = []
    hidden = 0
    for record in records(path):
        kind = record.get("type")
        if kind == "PLANNER_RESPONSE":
            # The results have no call ID. They follow their response, in the order of its calls.
            waiting = []
            # Here the reasoning is readable text. Relay counts it and never shows it (ADR-0022).
            hidden += bool(record.get("thinking"))
            text = block_text(record.get("content"))
            if text.strip():
                steps.append({"kind": "message", "text": short(text, MESSAGE_LIMIT)})
            calls = record.get("tool_calls")
            for call in calls if isinstance(calls, list) else []:
                if not isinstance(call, dict):
                    continue
                step = {"kind": "tool", "name": str(call.get("name") or "tool"),
                        "input": short(gemini_input(call.get("args")), INPUT_LIMIT), "output": None, "error": False}
                steps.append(step)
                waiting.append(step)
        elif kind == "GENERIC" and waiting:
            waiting.pop(0).update(output=short(gemini_output(record.get("content")), OUTPUT_LIMIT),
                                  error=record.get("status") == "ERROR" or record.get("exit_code") not in (None, 0))
    return steps, hidden


READERS = {"claude": claude_steps, "codex": codex_steps, "gemini": gemini_steps}


def read_trace(provider: str | None, session_id: str | None, *, latest: bool = False) -> dict[str, Any]:
    """The steps of a session: the first ones, or the last ones with `latest`."""
    if provider not in READERS or not session_id:
        return {"available": False, "reason": "This job has no provider session to read."}
    path = transcript_path(provider, session_id)
    if path is None:
        return {"available": False, "reason": "The provider's session transcript is not on this computer."}
    steps, hidden = READERS[provider](path)
    return {"available": True, "provider": provider, "latest": latest,
            "steps": steps[-MAX_STEPS:] if latest else steps[:MAX_STEPS],
            "truncated": len(steps) > MAX_STEPS, "hidden_reasoning": hidden}
