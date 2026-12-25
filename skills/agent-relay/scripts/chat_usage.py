"""Count the tokens of chats outside Relay from the local logs of Claude Code and Codex (ADR-0052).

The logs hold prompts and answers. This module keeps only times, models, token counts, session IDs and folders.
An index saves the counts, because the logs are large. It also keeps the counts of logs that a CLI deleted.
agy saves no token counts in a documented format, so its chats are not included.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator
from datetime import date, datetime
import json
import os
from pathlib import Path
import sys
from typing import Any, NamedTuple

import orchestrator_settings
from attention import parse_time
from routing import MODEL_CATALOG
from runtime_state import atomic_json, exclusive_file_lock, get_cache_dir, session_file

PROVIDERS = ("claude", "codex")
NOT_COUNTED = ("gemini",)
INDEX_VERSION = 1
COUNTS = ("fresh", "cached", "write_5m", "write_1h", "output", "requests")
# https://platform.claude.com/docs/en/about-claude/pricing. All are factors of the base input price. The catalog
# has no cached rate for Claude (ADR-0043), because Claude Code reports the cost of a Relay job itself.
CLAUDE_CACHE_READ = {"claude-opus-5-6": .05, "claude-opus-5-5": .05, "claude-sonnet-5-6": .05, "claude-sonnet-5-5": .05,
                     "claude-haiku-5-5": .1}
CLAUDE_WRITE_5M, CLAUDE_WRITE_1H, CLAUDE_FAST = 1.25, 2, 2
CLAUDE_LONG = {"claude-haiku-5-5": (100_000, 5)}
# https://developers.openai.com/api/docs/pricing. The long rates apply to all tokens of the request.
CODEX_LONG_TOKENS, CODEX_LONG_INPUT, CODEX_LONG_OUTPUT = 272_000, 2, 1.5


class ChatRow(NamedTuple):
    """The requests of one session, day, model and price tier. The cost is None for a model without a price."""
    provider: str
    day: date
    model: str
    cost: float | None
    input: int
    cached: int
    output: int
    requests: int


class ChatLog(NamedTuple):
    rows: list[ChatRow]
    unreadable: int


def _count(value: object) -> int:
    return value if type(value) is int and value > 0 else 0


def _logged_at(entry: dict[str, Any]) -> datetime | None:
    value = entry.get("timestamp")
    # Python 3.10 does not read the short form of UTC.
    return parse_time(value.replace("Z", "+00:00")) if isinstance(value, str) else None


def _price(provider: str, model: str, tier: str, counts: dict[str, int]) -> float | None:
    rates = MODEL_CATALOG.get(model)
    if not rates or rates["provider"] != provider or rates.get("input_per_1m") is None or rates.get("output_per_1m") is None:
        return None
    if provider == "claude":
        if model not in CLAUDE_CACHE_READ:
            return None
        units = (counts["fresh"] + counts["cached"] * CLAUDE_CACHE_READ[model] + counts["write_5m"] * CLAUDE_WRITE_5M
                 + counts["write_1h"] * CLAUDE_WRITE_1H)
        factor = CLAUDE_LONG[model][1] if tier == "long" else CLAUDE_FAST if tier == "fast" else 1
        return factor * (units * rates["input_per_1m"] + counts["output"] * rates["output_per_1m"]) / 1_000_000
    if rates.get("cached_input_per_1m") is None:
        return None
    into = counts["fresh"] * rates["input_per_1m"] + counts["cached"] * rates["cached_input_per_1m"]
    out = counts["output"] * rates["output_per_1m"]
    return (into * CODEX_LONG_INPUT + out * CODEX_LONG_OUTPUT if tier == "long" else into + out) / 1_000_000


def _add(log: dict[str, Any], entry: dict[str, Any], model: str, tier: str, **counts: int) -> None:
    at = _logged_at(entry)
    # Codex writes an empty count in an imported chat.
    if at is None or not any(counts.values()):
        return
    log["started_at"] = log["started_at"] or at.isoformat()
    row = log["rows"].setdefault(f"{at.astimezone().date().isoformat()}|{tier}|{model}", [0] * len(COUNTS))
    for index, name in enumerate(COUNTS):
        row[index] += 1 if name == "requests" else counts.get(name, 0)


def _read_claude(log: dict[str, Any], entry: dict[str, Any]) -> None:
    message = entry.get("message")
    if entry.get("type") != "assistant" or not isinstance(message, dict) or not isinstance(message.get("usage"), dict):
        return
    log["session"] = log["session"] or entry.get("sessionId")
    log["cwd"] = log["cwd"] or entry.get("cwd")
    log["headless"] = log["headless"] or entry.get("entrypoint") == "sdk-cli"
    model, usage = message.get("model"), message["usage"]
    # Claude Code writes one line for each part of an answer, and each line repeats the usage of the request.
    if message.get("id") == log["last"] or not isinstance(model, str) or model == "<synthetic>":
        return
    log["last"] = message.get("id")
    written, parts = _count(usage.get("cache_creation_input_tokens")), usage.get("cache_creation")
    hour = min(written, _count(parts.get("ephemeral_1h_input_tokens"))) if isinstance(parts, dict) else 0
    fresh, cached = _count(usage.get("input_tokens")), _count(usage.get("cache_read_input_tokens"))
    long = model in CLAUDE_LONG and fresh + cached + written > CLAUDE_LONG[model][0]
    _add(log, entry, model, "long" if long else "fast" if usage.get("speed") == "fast" else "", fresh=fresh, cached=cached,
         write_5m=written - hour, write_1h=hour, output=_count(usage.get("output_tokens")))


def _read_codex(log: dict[str, Any], entry: dict[str, Any]) -> None:
    payload = entry.get("payload")
    if not isinstance(payload, dict):
        return
    if entry.get("type") == "session_meta" and not log["session"]:
        log.update(session=payload.get("id"), parent=payload.get("parent_thread_id"), cwd=payload.get("cwd"),
                   headless=payload.get("originator") == "codex_exec")
    elif entry.get("type") == "turn_context" and isinstance(payload.get("model"), str):
        log["model"] = payload["model"]
    elif payload.get("type") == "token_count" and isinstance(payload.get("info"), dict):
        total, usage = payload["info"].get("total_token_usage"), payload["info"].get("last_token_usage")
        # Codex repeats the last count, for example when only the quota changed.
        if not isinstance(total, dict) or not isinstance(usage, dict) or total.get("total_tokens") == log["last"]:
            return
        log["last"] = total.get("total_tokens")
        into = _count(usage.get("input_tokens"))
        cached = min(into, _count(usage.get("cached_input_tokens")))
        _add(log, entry, log["model"] or "", "long" if into > CODEX_LONG_TOKENS else "", fresh=into - cached, cached=cached,
             output=_count(usage.get("output_tokens")))


# A line needs one of these words, so most lines need no JSON parser.
READERS = {"claude": (_read_claude, (b'"usage"',)),
           "codex": (_read_codex, (b'"session_meta"', b'"turn_context"', b'"token_count"'))}


def _log_files() -> Iterator[tuple[str, Path]]:
    claude = Path(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude").expanduser()
    codex = Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser()
    for provider, root in (("claude", claude / "projects"), ("codex", codex / "sessions"), ("codex", codex / "archived_sessions")):
        for folder, _, names in os.walk(root):
            for name in names:
                if name.endswith(".jsonl") and (provider == "claude" or name.startswith("rollout-")):
                    # Codex moves a log when the user archives it, but the name stays.
                    yield f"{provider}/{(Path(folder) / name).relative_to(root) if provider == 'claude' else name}", Path(folder) / name


def _update(logs: dict[str, dict[str, Any]], key: str, path: Path) -> bool:
    """Read the lines that a CLI added since the last time. Return whether the entry changed."""
    if path.is_symlink():
        return False
    state, log = path.stat(), logs.get(key)
    if log and log["file"] == state.st_ino and log["offset"] <= state.st_size:
        if log["size"] == state.st_size:
            return False
    else:
        log = logs[key] = {"file": state.st_ino, "offset": 0, "session": None, "parent": None, "cwd": None, "headless": False,
                           "started_at": None, "model": None, "last": None, "rows": {}}
    read, words = READERS[key.split("/", 1)[0]]
    log["size"] = state.st_size
    with path.open("rb") as handle:
        handle.seek(log["offset"])
        for line in handle:
            if not line.endswith(b"\n"):
                break  # The CLI still writes this line.
            log["offset"] += len(line)
            if any(word in line for word in words):
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue  # A crash can cut a line. It has no complete count.
                if isinstance(entry, dict):
                    read(log, entry)
    return True


def _index() -> tuple[dict[str, dict[str, Any]], int]:
    path = get_cache_dir() / "chat-usage.json"
    with exclusive_file_lock(path.with_suffix(".lock")):
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            logs = saved["logs"] if saved["version"] == INDEX_VERSION else {}
        except (FileNotFoundError, ValueError, KeyError, TypeError):
            logs = {}  # The logs are the source, so read them again.
        changed, unreadable = False, 0
        for key, file in _log_files():
            try:
                changed = _update(logs, key, file) or changed
            except FileNotFoundError:
                continue  # The CLI deleted or moved the log during the search.
            except OSError:
                unreadable += 1
        if changed:
            atomic_json(path, {"version": INDEX_VERSION, "logs": logs})
    return logs, unreadable


def _relay_sessions(logs: dict[str, dict[str, Any]], jobs: list[dict[str, Any]]) -> set[str]:
    """The logs of Relay workers. The job records already have their cost."""
    sessions, times = set(), defaultdict(list)
    for job in jobs:
        rows = job.get("attempts")
        used = [row.get("provider") for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
        for provider in {job.get("provider"), *used}:
            sessions.add((provider, job.get("session_id")))
            times[provider, job.get("cwd")].append((parse_time(job.get("started_at")), parse_time(job.get("updated_at"))))
    cache = str(get_cache_dir()) + os.sep

    def is_relay(provider: str, log: dict[str, Any]) -> bool:
        for session in (log["session"], log["parent"]):
            if isinstance(session, str) and session and ((provider, session) in sessions or session_file(provider, session).exists()):
                return True
        start = parse_time(log["started_at"])
        if not log["headless"] or start is None:
            return False
        # A review or a stopped worker has no session ID in its record, so compare the folder and the time.
        return str(log["cwd"]).startswith(cache) or any(
            begin and end and begin <= start <= end for begin, end in times.get((provider, log["cwd"]), ()))

    return {key for key, log in logs.items() if is_relay(key.split("/", 1)[0], log)}


def read_chats(jobs: list[dict[str, Any]]) -> ChatLog | None:
    """All chats outside Relay, or None when the user turned this off or the index is not available."""
    try:
        if not orchestrator_settings.count_chats():
            return None
        logs, unreadable = _index()
    except (OSError, ValueError) as exc:
        print(f"Warning: Relay cannot count the chats outside Relay: {type(exc).__name__}.", file=sys.stderr)
        return None
    relay, rows = _relay_sessions(logs, jobs), []
    for key, log in logs.items():
        if key in relay:
            continue
        provider = key.split("/", 1)[0]
        for name, values in log["rows"].items():
            day, tier, model = name.split("|", 2)
            counts = dict(zip(COUNTS, values))
            cached = counts["cached"]
            rows.append(ChatRow(provider, date.fromisoformat(day), model or "unknown", _price(provider, model, tier, counts),
                                counts["fresh"] + cached + counts["write_5m"] + counts["write_1h"], cached, counts["output"],
                                counts["requests"]))
    return ChatLog(rows, unreadable)


def _sum(rows: Iterable[ChatRow]) -> dict[str, Any]:
    rows = list(rows)
    return {"cost_usd": sum(row.cost for row in rows if row.cost is not None),
            "unpriced_requests": sum(row.requests for row in rows if row.cost is None),
            "requests": sum(row.requests for row in rows), "input_tokens": sum(row.input for row in rows),
            "cache_read_tokens": sum(row.cached for row in rows), "output_tokens": sum(row.output for row in rows)}


def chat_report(chats: ChatLog, starts: list[date], first: date, today: date,
                provider: str | None = None) -> dict[str, Any]:
    """The chats in the bars of the usage report. `starts` holds the first day of each bar."""
    rows = [row for row in chats.rows if first <= row.day <= today and provider in (None, row.provider)]
    bars: dict[date, list[ChatRow]] = {start: [] for start in starts}
    models: dict[tuple[str, str], list[ChatRow]] = defaultdict(list)
    for row in rows:
        bars[max(start for start in starts if start <= row.day)].append(row)
        models[row.provider, row.model].append(row)
    return {
        "not_counted": list(NOT_COUNTED), "unreadable_logs": chats.unreadable,
        "totals": _sum(rows), "today": _sum(row for row in rows if row.day == today),
        "points": [{"start": start.isoformat(), **_sum(group), "providers": {
            name: _sum(row for row in group if row.provider == name)["cost_usd"] for name in PROVIDERS}}
            for start, group in bars.items()],
        "models": sorted(({"provider": name, "model": model, **_sum(group)} for (name, model), group in models.items()),
                         key=lambda row: (-row["cost_usd"], row["model"])),
    }
