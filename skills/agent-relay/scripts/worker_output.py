"""Parse provider responses and classify errors."""
from __future__ import annotations

import json
import re
from typing import Any

RATE_LIMIT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:you'?ve\s+hit\s+your|hit\s+your|exceeded\s+your|reached\s+your)\s+(?:(?:usage|spending|claude|chatgpt|codex|session|5-hour|weekly|monthly|extra\s+usage)\s+)?limit\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:usage|spending|claude|codex|5-hour|weekly|monthly)\s+(?:limit|cap)\s+(?:reached|exceeded)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\blimit\s+reached\s*[·•-]\s*resets\b", re.IGNORECASE),
    re.compile(
        r"\b(?:rate_limit_error|rate_limit_exceeded|usage_limit_reached|rate\s+limit\s+(?:exceeded|reached)|too\s+many\s+requests)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:credit\s+balance\s+is\s+too\s+low|insufficient[_\s](?:credits|quota|funds)|quota[_\s]exceeded|out\s+of\s+(?:credits|(?:extra\s+)?usage)|no\s+(?:claude|codex|openai)?\s*credits\s+remaining)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\boverloaded_error\b", re.IGNORECASE),
    re.compile(
        r"(?:\b(?:http|status|error)\s*[:=]?\s*(?:402|429|529)\b|\b(?:429|529)\b[^\n]{0,60}\b(?:rate|limit|too\s+many|quota|throttl|overload))",
        re.IGNORECASE,
    ),
)

RATE_LIMIT_ERROR_CODES = {
    "rate_limit",
    "rate_limit_error",
    "rate_limit_exceeded",
    "usage_limit_reached",
    "overloaded_error",
    "billing_error",
    "quota_exceeded",
    "insufficient_quota",
    "insufficient_credits",
}

RATE_LIMIT_HTTP_STATUSES = {402, 429, 529}

AUTH_ERROR_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:not\s+logged\s+in|please\s+run\s+(?:/login|claude\s+auth\s+login|codex\s+login)|authentication_error|invalid[_\s-]api[_\s-]?key|oauth\s+token\s+(?:expired|invalid|revoked)|unauthorized|login\s+required)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:http|status|error)\s*[:=]?\s*401\b", re.IGNORECASE),
)

AUTH_ERROR_CODES = {
    "authentication_error",
    "invalid_api_key",
    "unauthorized",
    "not_logged_in",
}

BUDGET_ERROR_SUBTYPES = {
    "error_max_budget_usd",
    "max_budget_usd",
}

def agy_denials(value: object) -> list[dict[str, str]]:
    """Return the tools that headless agy denied, without entries of an unexpected shape."""
    denials = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        names = {key: item[key].strip() for key in ("action", "display_name")
                 if isinstance(item.get(key), str) and item[key].strip()}
        if names:
            denials.append(names)
    return denials


def parse_agy_json(stdout: str) -> dict[str, Any] | None:
    """Normalize `agy --output-format json` payload into unified orchestrator diagnostics."""
    parsed = maybe_parse_json(stdout)
    if not isinstance(parsed, dict):
        return None

    def _as_int(val: Any) -> int:
        return val if isinstance(val, int) and not isinstance(val, bool) else 0

    status = str(parsed.get("status") or "").strip().upper()
    is_error = bool(status and status != "SUCCESS") or bool(parsed.get("error"))
    raw_usage = parsed.get("usage")
    usage: dict[str, int] | None = None
    if isinstance(raw_usage, dict):
        inp = _as_int(raw_usage.get("input_tokens"))
        cache_read = _as_int(raw_usage.get("cache_read_tokens") or raw_usage.get("cache_read_input_tokens"))
        cache_create = _as_int(raw_usage.get("cache_creation_input_tokens"))
        usage = {
            "input_tokens": inp,
            "cache_creation_input_tokens": cache_create,
            "cache_read_input_tokens": cache_read,
            # agy reports more cached than input tokens, so its input count excludes the cached part.
            "total_input_tokens": inp + cache_read + cache_create,
            "output_tokens": _as_int(raw_usage.get("output_tokens")),
            "thinking_tokens": _as_int(raw_usage.get("thinking_tokens")),
        }

    normalized = {
        "session_id": parsed.get("conversation_id") or parsed.get("session_id"),
        "result": parsed.get("response") if parsed.get("response") is not None else parsed.get("result"),
        "status": status or None,
        "is_error": is_error,
        "error": parsed.get("error"),
        "num_turns": parsed.get("num_turns"),
        "usage": usage,
    }
    if parsed.get("structured_output") is not None:
        normalized["structured_output"] = parsed["structured_output"]
    if denials := agy_denials(parsed.get("denied_actions")):
        normalized["permission_denials"] = denials
    return normalized


def extract_result(provider: str, parsed: object, stdout: str) -> object | None:
    """Return the structured answer of a producer, or None when there is no answer.

    Text that is not JSON comes back unchanged, so the result validator rejects it.
    """
    if not isinstance(parsed, dict):
        # Codex answers only in an agent message. Raw output without events is not an answer.
        return None if provider == "codex" else stdout.strip() or None
    if provider == "claude":
        return parsed.get("structured_output")
    if provider == "gemini" and parsed.get("structured_output") is not None:
        return parsed["structured_output"]
    answer = parsed.get("result")
    if not isinstance(answer, str):
        return answer
    if not answer.strip():
        return None
    try:
        return json.loads(answer)
    except (ValueError, RecursionError):
        return answer


# ---------------------------------------------------------------------------
# Subprocess execution, git inspection, and output parsing
# ---------------------------------------------------------------------------


def maybe_parse_json(text: str) -> Any | None:
    stripped = text.strip()
    if not stripped:
        return None
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass

    fallback_obj: dict[str, Any] | None = None
    for line in reversed(stripped.splitlines()):
        candidate = line.strip()
        if not candidate or not candidate.startswith("{"):
            continue
        try:
            obj = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            if obj.get("type") == "result" or "session_id" in obj or "is_error" in obj:
                return obj
            if fallback_obj is None:
                fallback_obj = obj
    return fallback_obj


def parse_codex_jsonl(stdout: str) -> dict[str, Any] | None:
    """Parse `codex exec --json` JSONL events into a normalized result dict."""
    if not stdout.strip():
        return None

    events: list[dict[str, Any]] = []
    for line in stdout.splitlines():
        candidate = line.strip()
        if not candidate or not candidate.startswith("{"):
            continue
        try:
            obj = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            events.append(obj)

    if not events:
        return None

    session_id: str | None = None
    messages: list[str] = []
    warnings: list[str] = []
    errors: list[str] = []
    turn_completed = 0
    turn_failed = False
    usage_totals = {
        "input_tokens": 0,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
        "output_tokens": 0,
        "thinking_tokens": 0,
    }
    has_usage = False

    def _as_int(val: Any) -> int:
        return val if isinstance(val, int) and not isinstance(val, bool) else 0

    for ev in events:
        ev_type = str(ev.get("type") or "")
        if ev_type == "thread.started" and ev.get("thread_id"):
            session_id = str(ev["thread_id"])
        elif ev_type == "turn.completed":
            turn_completed += 1
            raw_usage = ev.get("usage")
            if isinstance(raw_usage, dict):
                has_usage = True
                usage_totals["input_tokens"] += _as_int(raw_usage.get("input_tokens"))
                usage_totals["cache_read_input_tokens"] += _as_int(raw_usage.get("cached_input_tokens"))
                usage_totals["cache_creation_input_tokens"] += _as_int(raw_usage.get("cache_write_input_tokens"))
                usage_totals["output_tokens"] += _as_int(raw_usage.get("output_tokens"))
                usage_totals["thinking_tokens"] += _as_int(raw_usage.get("reasoning_output_tokens"))
        elif ev_type in ("turn.failed", "error"):
            turn_failed = True
            err_obj = ev.get("error")
            if isinstance(err_obj, dict):
                msg = str(err_obj.get("message") or err_obj.get("type") or err_obj)
                errors.append(msg)
            elif isinstance(err_obj, str) and err_obj.strip():
                errors.append(err_obj.strip())
            elif ev.get("message"):
                errors.append(str(ev["message"]))
        elif ev_type == "item.completed":
            item = ev.get("item")
            if not isinstance(item, dict):
                continue
            item_type = str(item.get("type") or "")
            if item_type == "agent_message" and isinstance(item.get("text"), str):
                if item.get("phase") != "commentary":
                    messages.append(item["text"])
            elif item_type == "error" and isinstance(item.get("message"), str):
                msg = item["message"]
                # Non-fatal advisory warnings (e.g. skills context budget) are kept separate unless fatal
                if "Exceeded skills context budget" in msg or "Under-development features enabled" in msg:
                    warnings.append(msg)
                else:
                    warnings.append(msg)

    usage: dict[str, int] | None = None
    if has_usage:
        usage = dict(usage_totals)
        # Note: Codex input_tokens already includes cached_input_tokens on Responses API;
        # expose total_input_tokens cleanly as max(input_tokens, input + cache).
        usage["total_input_tokens"] = max(
            usage["input_tokens"],
            usage["cache_read_input_tokens"] + usage["cache_creation_input_tokens"],
        )

    return {
        "session_id": session_id,
        "result": messages[-1] if messages else "",
        "messages": messages,
        "warnings": warnings,
        "errors": errors,
        "is_error": turn_failed,
        "num_turns": turn_completed if turn_completed > 0 else None,
        "usage": usage,
        "event_count": len(events),
    }


def _find_pattern_match(text: str, patterns: tuple[re.Pattern[str], ...]) -> str | None:
    if not text:
        return None
    for line in text.splitlines():
        cleaned = line.strip()
        if not cleaned:
            continue
        for pattern in patterns:
            if pattern.search(cleaned):
                return cleaned[:240]
    return None


def _extract_error_context(parsed: Any, *, ok: bool | None) -> tuple[bool, list[str], int | None]:
    is_error = ok is False
    structured_texts: list[str] = []
    api_status: int | None = None

    if isinstance(parsed, dict):
        if parsed.get("is_error") is True or parsed.get("type") == "error":
            is_error = True
        raw_status = parsed.get("api_error_status")
        if isinstance(raw_status, int) and not isinstance(raw_status, bool):
            api_status = raw_status
            if raw_status >= 400:
                is_error = True

        err_val = parsed.get("error")
        if isinstance(err_val, str) and err_val.strip():
            is_error = True
            structured_texts.append(err_val)
        elif isinstance(err_val, dict):
            is_error = True
            for k in ("type", "code", "message"):
                v = str(err_val.get(k) or "").strip()
                if v:
                    structured_texts.append(v)

        errors_list = parsed.get("errors")
        if isinstance(errors_list, list):
            for item in errors_list:
                if item:
                    is_error = True
                    structured_texts.append(str(item))

        if is_error:
            for key in ("result", "message", "subtype", "terminal_reason"):
                val = parsed.get(key)
                if isinstance(val, str) and val.strip():
                    structured_texts.append(val)
            warnings_list = parsed.get("warnings")
            if isinstance(warnings_list, list):
                for w in warnings_list:
                    if w:
                        structured_texts.append(str(w))

    return is_error, structured_texts, api_status


def detect_rate_limit(
    parsed: Any = None,
    *,
    ok: bool | None = None,
    stdout: str = "",
    stderr: str = "",
    logs: str = "",
    producer: bool = False,
) -> dict[str, Any]:
    def limited(detail: object) -> dict[str, Any]:
        reason = "rate_limited" if producer else str(detail).strip()[:240]
        return {"rate_limited": True, "rate_limit_reason": reason}

    is_error, structured_texts, api_status = _extract_error_context(parsed, ok=ok)

    if isinstance(parsed, dict):
        err_val = parsed.get("error")
        if isinstance(err_val, str) and err_val.strip().lower() in RATE_LIMIT_ERROR_CODES:
            detail = parsed.get("result") or parsed.get("message") or err_val
            return limited(detail)
        if isinstance(err_val, dict):
            err_type = str(err_val.get("type") or err_val.get("code") or "").strip().lower()
            err_msg = str(err_val.get("message") or "").strip()
            if err_type in RATE_LIMIT_ERROR_CODES:
                return limited(err_msg or err_type)
        if api_status in RATE_LIMIT_HTTP_STATUSES:
            detail = parsed.get("result") or parsed.get("message") or f"API error status {api_status}"
            return limited(detail)

    candidates: list[str] = list(structured_texts)
    if stderr:
        candidates.append(stderr)
    if is_error and stdout:
        candidates.append(stdout)
    if logs:
        candidates.append(logs)

    for text in candidates:
        matched = _find_pattern_match(text, RATE_LIMIT_PATTERNS)
        if matched:
            return limited(matched)

    return {"rate_limited": False, "rate_limit_reason": None}


def detect_auth_error(
    parsed: Any = None,
    *,
    ok: bool | None = None,
    stdout: str = "",
    stderr: str = "",
    logs: str = "",
) -> dict[str, Any]:
    is_error, structured_texts, api_status = _extract_error_context(parsed, ok=ok)

    if isinstance(parsed, dict):
        err_val = parsed.get("error")
        if isinstance(err_val, str) and err_val.strip().lower() in AUTH_ERROR_CODES:
            detail = parsed.get("result") or parsed.get("message") or err_val
            return {"auth_error": True, "auth_error_reason": str(detail).strip()[:240]}
        if isinstance(err_val, dict):
            err_type = str(err_val.get("type") or err_val.get("code") or "").strip().lower()
            err_msg = str(err_val.get("message") or "").strip()
            if err_type in AUTH_ERROR_CODES:
                return {"auth_error": True, "auth_error_reason": (err_msg or err_type)[:240]}
        if api_status == 401:
            detail = parsed.get("result") or parsed.get("message") or "API authentication error (401)"
            return {"auth_error": True, "auth_error_reason": str(detail).strip()[:240]}

    candidates: list[str] = list(structured_texts)
    if stderr:
        candidates.append(stderr)
    if is_error and stdout:
        candidates.append(stdout)
    if logs:
        candidates.append(logs)

    for text in candidates:
        matched = _find_pattern_match(text, AUTH_ERROR_PATTERNS)
        if matched:
            return {"auth_error": True, "auth_error_reason": matched}

    return {"auth_error": False, "auth_error_reason": None}


def detect_budget_exceeded(parsed: Any = None) -> bool:
    if not isinstance(parsed, dict):
        return False
    subtype = str(parsed.get("subtype") or "").strip().lower()
    terminal = str(parsed.get("terminal_reason") or "").strip().lower()
    return subtype in BUDGET_ERROR_SUBTYPES or terminal in BUDGET_ERROR_SUBTYPES


def extract_claude_usage(parsed: Any) -> dict[str, int] | None:
    if not isinstance(parsed, dict):
        return None
    raw_usage = parsed.get("usage")
    if not isinstance(raw_usage, dict):
        return None

    def _as_int(value: Any) -> int:
        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    input_tokens = _as_int(raw_usage.get("input_tokens"))
    cache_creation = _as_int(raw_usage.get("cache_creation_input_tokens"))
    cache_read = _as_int(raw_usage.get("cache_read_input_tokens"))
    output_tokens = _as_int(raw_usage.get("output_tokens"))
    output_details = raw_usage.get("output_tokens_details")
    thinking_tokens = (
        _as_int(output_details.get("thinking_tokens")) if isinstance(output_details, dict) else 0
    )
    return {
        "input_tokens": input_tokens,
        "cache_creation_input_tokens": cache_creation,
        "cache_read_input_tokens": cache_read,
        "total_input_tokens": input_tokens + cache_creation + cache_read,
        "output_tokens": output_tokens,
        "thinking_tokens": thinking_tokens,
    }
