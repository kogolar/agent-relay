"""Link a job to the chat that started it: the orchestrator (ADR-0040)."""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import os
import re
from typing import Any

# Session IDs are UUIDs. The check also keeps glob characters out of the transcript paths.
SESSION_ID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
# Each host gives these variables to the shell commands of its agent. The first valid one wins.
# An Antigravity subagent has its own conversation, so the root conversation comes first.
SESSION_VARIABLES = {
    "claude": ("CLAUDE_CODE_SESSION_ID",),
    "codex": ("CODEX_THREAD_ID",),
    "gemini": ("ANTIGRAVITY_ROOT_CONVERSATION_ID", "ANTIGRAVITY_CONVERSATION_ID"),
}


def host_session_id(provider: str | None, env: Mapping[str, str] | None = None) -> str | None:
    """Only the variables of the host provider count, because a nested CLI inherits the others."""
    variables = os.environ if env is None else env
    for name in SESSION_VARIABLES.get(provider or "", ()):
        value = variables.get(name, "")
        if SESSION_ID.fullmatch(value):
            return value
    return None


def without_host_session(env: Mapping[str, str]) -> dict[str, str]:
    """The user starts a dashboard command, so it does not belong to the chat that opened the dashboard."""
    names = {name for group in SESSION_VARIABLES.values() for name in group}
    return {key: value for key, value in env.items() if key not in names}


def host_chat_key(job: dict[str, Any]) -> str | None:
    """A stable key that groups the jobs of one chat and does not show the session ID to the browser."""
    provider, session = job.get("host_provider"), job.get("host_session_id")
    if (not isinstance(provider, str) or provider not in SESSION_VARIABLES
            or not isinstance(session, str) or not SESSION_ID.fullmatch(session)):
        return None
    return hashlib.sha256(f"{provider}:{session}".encode()).hexdigest()[:16]
