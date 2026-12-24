"""The prompt and final answer of a job, kept apart from the job record (ADR-0022).

Job records go to `jobs` output, the VS Code extension and the supervising AI. This file is read
only by the dashboard, for one selected job.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any

from runtime_state import atomic_json, get_cache_dir

TEXT_LIMIT = 20_000
# A workflow producer's answer is its result, and ADR-0019 keeps that content out of every record.
# ADR-0047: the runner saves it here only when a step waits for the user's approval of that result.
PRODUCER_ANSWER = "workflow_result"


def text_path(key: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}", key):
        raise ValueError("Invalid job ID.")
    return get_cache_dir() / "job-text" / (key + ".json")


def capped(text: str, limit: int = TEXT_LIMIT) -> tuple[str, bool]:
    return (text, False) if len(text) <= limit else (text[:limit], True)


def answer_text(summary: object) -> str | None:
    if summary is None or summary == "":
        return None
    if isinstance(summary, str):
        return summary
    return json.dumps(summary, indent=2, ensure_ascii=False)


def save_job_text(key: str, *, prompt: str | None = None, answer: object = None,
                  attempt: int | None = None, withheld: str | None = None) -> None:
    """Merge the given parts into the saved text of a job. Parts left as None stay as they are.

    A failed retry gives no answer, so the answer of an earlier attempt stays. `answer_attempt`
    tells the reader which attempt gave it.
    """
    path = text_path(key)
    data = load_job_text(key) or {"version": 1}
    if prompt is not None:
        data["prompt"], data["prompt_truncated"] = capped(prompt)
    text = answer_text(answer)
    if text is not None:
        data["answer"], data["answer_truncated"] = capped(text)
        data["answer_attempt"] = attempt
        data.pop("answer_withheld", None)
    if withheld is not None:
        data["answer_withheld"] = withheld
    data["saved_at"] = datetime.now(timezone.utc).isoformat()
    atomic_json(path, data)


def load_job_text(key: str) -> dict[str, Any] | None:
    try:
        data = json.loads(text_path(key).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("Invalid saved job text.")
    return data
