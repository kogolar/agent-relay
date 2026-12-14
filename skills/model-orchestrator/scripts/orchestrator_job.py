#!/usr/bin/env python3
"""Multi-model orchestrator runner for Antigravity (Claude CLI + Codex CLI + Native Gemini routing).

Supports:
- Unified execution across Claude CLI and Codex CLI with lean token defaults.
- Hard reasoning floor: rejects `low` reasoning and overrides Codex's hidden `low` default.
- Native Antigravity Gemini 4 routing (never spawns `gemini` CLI).
- Live Codex model discovery from ~/.codex/models_cache.json and provider cooldown tracking.
- On-demand shared skill injection (`--skill <name>`) across local skill directories.
- Mid-task usage-limit detection, reset-time parsing, Handoff Packet generation, and `handoff`.
- Mixed-provider parallel execution with per-provider circuit breakers and git worktrees.
- Claude background session lifecycle (`bg`, `list`, `logs`, `wait`, `unblock`, `stop`, `rm`, `review`).

Uses Python standard library only.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any

VALID_PROVIDERS = ("claude", "codex", "gemini")
VALID_GEMINI_BACKENDS = ("auto", "agy", "gemini-cli")
VALID_EFFORTS = ("medium", "high", "xhigh", "max")
DEFAULT_EFFORT = "medium"
WAIT_RESUME_THRESHOLD_MINUTES = 30
WORKER_ENV_FLAG = "AGY_ORCHESTRATOR_WORKER"

DEFAULT_CLAUDE_PERMISSION_MODE = "auto"
DEFAULT_CLAUDE_LEAN_SETTING_SOURCES = "project,local"
VALID_CLAUDE_PERMISSION_MODES = (
    "auto",
    "bypassPermissions",
    "acceptEdits",
    "plan",
    "dontAsk",
    "manual",
)
VALID_CLAUDE_PERMISSION_PROMPTS = ("host", "none")
VALID_CLAUDE_OUTPUT_FORMATS = ("text", "json", "stream-json")

VALID_CODEX_SANDBOX_MODES = ("read-only", "workspace-write", "danger-full-access")
VALID_CODEX_APPROVAL_POLICIES = ("untrusted", "on-failure", "on-request", "never")
DEFAULT_CODEX_SANDBOX = "workspace-write"

DEFAULT_UNBLOCK_PROMPT = (
    "The user reviewed and approved the previously blocked action. "
    "Continue from where you stopped without redoing completed work."
)

DEFAULT_GUARDRAILS = (
    "Orchestrator safety constraints: "
    "Never read, print, log, or commit secrets (.env files except .env.example, "
    ".env.ai, and .env.local; private keys; service-account JSON; API tokens). "
    "Never run destructive git commands (force-push, hard reset, branch deletion) "
    "or outward-facing deploys/publishes unless the user prompt explicitly states "
    "that the user authorized that exact action. "
    "Never add Co-Authored-By or any Claude, OpenAI, or AI attribution/branding "
    "to commit messages, PR titles, or PR descriptions. "
    "If any tool call or action is denied or blocked by permissions, stop "
    "immediately instead of retrying or working around the block, and state the "
    "exact blocked command/tool and why it is needed."
)

ACTIVE_BG_STATES = {"running", "working", "starting", "queued", "active"}

# Exact verified late-2026 model catalog
MODEL_CATALOG: dict[str, dict[str, Any]] = {
    # Native Antigravity Gemini 4 models
    "gemini-4-hydrogen": {
        "provider": "gemini",
        "execution": "native_antigravity",
        "antigravity_tier": "flash",
        "display_name": "Gemini 4 Hydrogen",
        "input_per_1m": 1.50,
        "output_per_1m": 7.50,
    },
    "gemini-4-neon": {
        "provider": "gemini",
        "execution": "native_antigravity",
        "antigravity_tier": "inherit",
        "display_name": "Gemini 4 Neon",
        "input_per_1m": 3.00,
        "output_per_1m": 15.00,
    },
    "gemini-4-carbon": {
        "provider": "gemini",
        "execution": "native_antigravity",
        "antigravity_tier": "pro",
        "display_name": "Gemini 4 Carbon",
        "input_per_1m": 4.00,
        "output_per_1m": 20.00,
    },
    # Claude CLI models
    "claude-haiku-5-5": {
        "provider": "claude",
        "execution": "cli",
        "display_name": "Claude Haiku 5.5",
        "input_per_1m": 0.10,
        "output_per_1m": 0.50,
    },
    "claude-sonnet-5-5": {
        "provider": "claude",
        "execution": "cli",
        "display_name": "Claude Sonnet 5.5",
        "input_per_1m": 2.00,
        "output_per_1m": 10.00,
    },
    "claude-opus-5-5": {
        "provider": "claude",
        "execution": "cli",
        "display_name": "Claude Opus 5.5",
        "input_per_1m": 8.00,
        "output_per_1m": 40.00,
    },
    "claude-fable-5-2": {
        "provider": "claude",
        "execution": "cli",
        "display_name": "Claude Fable 5.2",
        "input_per_1m": None,
        "output_per_1m": None,
    },
    # Codex CLI / OpenAI GPT-6 models
    "gpt-6-luna": {
        "provider": "codex",
        "execution": "cli",
        "display_name": "GPT-6 Luna",
        "input_per_1m": 0.10,
        "output_per_1m": 0.50,
    },
    "gpt-6.1-terra": {
        "provider": "codex",
        "execution": "cli",
        "display_name": "GPT-6.1 Terra",
        "input_per_1m": 1.00,
        "output_per_1m": 5.00,
    },
    "gpt-6.2-sol": {
        "provider": "codex",
        "execution": "cli",
        "display_name": "GPT-6.2 Sol",
        "input_per_1m": 2.00,
        "output_per_1m": 10.00,
    },
    "gpt-6.3-astra": {
        "provider": "codex",
        "execution": "cli",
        "display_name": "GPT-6.3 Astra",
        "input_per_1m": 8.00,
        "output_per_1m": 40.00,
    },
}

DEFAULT_MODEL_BY_PROVIDER: dict[str, str] = {
    "claude": "claude-sonnet-5-5",
    "codex": "gpt-6.2-sol",
    "gemini": "gemini-4-neon",
}

TASK_ROUTES: dict[str, dict[str, Any]] = {
    "orchestration": {
        "effort": "medium",
        "reason": "Native Gemini 4 Neon has zero CLI overhead and direct access to Antigravity tools, MCP, GCP/Firebase, and git.",
        "chain": ["gemini-4-neon", "claude-sonnet-5-5", "gpt-6.2-sol"],
    },
    "ui_prototype": {
        "effort": "medium",
        "reason": "Native Gemini 4 Neon excels at rapid multimodal UI/CSS/SVG prototyping; Claude Sonnet 5.5 backs stateful UI logic.",
        "chain": ["gemini-4-neon", "claude-sonnet-5-5", "gpt-6.1-terra"],
    },
    "coding": {
        "effort": "medium",
        "reason": "Claude Sonnet 5.5 leads multi-file coding and low-regression debugging loops; GPT-6.2 Sol is a fast equal-cost peer.",
        "chain": ["claude-sonnet-5-5", "gpt-6.2-sol", "gemini-4-neon"],
    },
    "tests_fast": {
        "effort": "medium",
        "reason": "GPT-6.2 Sol delivers fast, economical unit tests, scripts, and parallel coding batches.",
        "chain": ["gpt-6.2-sol", "claude-sonnet-5-5", "gemini-4-hydrogen"],
    },
    "scan_triage": {
        "effort": "medium",
        "reason": "Claude Haiku 5.5 and GPT-6 Luna ($0.10/$0.50) handle scans, extraction, and triage cheaply with a medium reasoning floor.",
        "chain": ["claude-haiku-5-5", "gpt-6-luna", "gemini-4-hydrogen"],
    },
    "visual_budget": {
        "effort": "medium",
        "reason": "GPT-6.1 Terra ($1/$5) is tuned for visual understanding and screenshot inspection at half mid-tier cost.",
        "chain": ["gpt-6.1-terra", "gemini-4-neon", "claude-sonnet-5-5"],
    },
    "migration_terminal": {
        "effort": "high",
        "reason": "GPT-6.3 Astra leads terminal automation, large code migrations, and data/math pipelines with low token burn per task.",
        "chain": ["gpt-6.3-astra", "claude-opus-5-5", "gemini-4-carbon"],
    },
    "architecture_refactor": {
        "effort": "high",
        "reason": "Claude Opus 5.5 excels at clean multi-file architectural refactors and nuanced iterative design.",
        "chain": ["claude-opus-5-5", "gpt-6.3-astra", "gemini-4-carbon"],
    },
    "security_long_context": {
        "effort": "high",
        "reason": "Native Gemini 4 Carbon leads cybersecurity vulnerability auditing and deep 1M-token long-context retrieval.",
        "chain": ["gemini-4-carbon", "gpt-6.3-astra", "claude-opus-5-5"],
    },
    "review": {
        "effort": "high",
        "reason": "Cross-provider second-opinion review catches blind spots from the authoring model.",
        "chain": ["gpt-6.3-astra", "claude-opus-5-5", "gemini-4-carbon"],
    },
    "extreme_debug": {
        "effort": "xhigh",
        "reason": "Reserved for extreme deadlocks, gnarly concurrency, security proofs, or bugs where high reasoning failed.",
        "chain": ["claude-fable-5-2", "gpt-6.3-astra", "claude-opus-5-5", "gemini-4-carbon"],
    },
}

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

CODEX_APPROVAL_BLOCK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bapproval\s+request(?:s)?\s+(?:rejected|denied|blocked)\b", re.IGNORECASE),
    re.compile(r"\bcommand\s+(?:rejected|denied)\s+by\s+(?:approval|policy|reviewer)\b", re.IGNORECASE),
    re.compile(r"\brequires\s+user\s+approval\b", re.IGNORECASE),
)

CLAUDE_ONLY_SKILL_NAMES = {
    "claude-code-expert",
    "claude-code-guide",
    "claude-in-chrome-troubleshooting",
    "claude-monitor",
    "claude-settings-audit",
    "claude-speed-reader",
}

CLAUDE_ONLY_CONTENT_MARKERS = (
    "mcp__claude-in-chrome__",
    "~/.claude/settings.json",
    ".claude/settings.json",
    "claude_job.py",
    "claude-code-hooks",
)

CONTAINER_SYMLINK_SKIP = {"claude-local", "claude-synced", "claude-marketplaces"}


def get_cache_dir() -> Path:
    """Return the orchestrator runtime cache directory."""
    override = os.environ.get("AGY_ORCHESTRATOR_CACHE_DIR")
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / ".cache" / "agy-orchestrator").resolve()


def get_cooldowns_path() -> Path:
    return get_cache_dir() / "cooldowns.json"


def get_handoffs_dir() -> Path:
    return get_cache_dir() / "handoffs"


def validate_effort(effort: str | None) -> str:
    """Validate reasoning effort, strictly forbidding `low`."""
    resolved = (effort or DEFAULT_EFFORT).strip().lower()
    if resolved == "low":
        raise ValueError(
            "Reasoning effort 'low' is forbidden by orchestrator policy. "
            "Use 'medium' (default), 'high', or reserve 'xhigh'/'max' for extreme problems."
        )
    if resolved not in VALID_EFFORTS:
        raise ValueError(
            f"Invalid reasoning effort '{effort}'. Allowed values: {', '.join(VALID_EFFORTS)}."
        )
    return resolved


def validate_provider(provider: str) -> str:
    cleaned = provider.strip().lower()
    if cleaned not in VALID_PROVIDERS:
        raise ValueError(
            f"Unsupported provider '{provider}'. Use one of: {', '.join(VALID_PROVIDERS)}."
        )
    return cleaned


def enforce_not_nested_worker(*, allow_nested: bool = False) -> None:
    """Block accidental recursive worker delegation when Claude/Codex also have this skill."""
    if not allow_nested and os.environ.get(WORKER_ENV_FLAG) == "1":
        raise RuntimeError(
            "Refusing nested orchestrator delegation inside an active worker subprocess "
            f"({WORKER_ENV_FLAG}=1). Complete the assigned task directly or pass --allow-nested."
        )


def validate_positive(value: int | float | None, name: str) -> None:
    if value is not None and value <= 0:
        raise ValueError(f"{name} must be greater than 0 (got {value}).")


def resolve_bin(env_var: str, binary_name: str, fallbacks: list[Path]) -> str:
    """Locate a local CLI binary via env var, PATH, or standard macOS/Linux fallback paths."""
    env_bin = os.environ.get(env_var)
    if env_bin:
        candidate = Path(env_bin).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
        raise FileNotFoundError(f"{env_var} is not executable: {env_bin}")

    found = shutil.which(binary_name)
    if found:
        return found

    for path in fallbacks:
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)

    raise FileNotFoundError(f"Could not find `{binary_name}` CLI binary in PATH or standard locations.")


def resolve_claude_bin() -> str:
    return resolve_bin(
        "CLAUDE_BIN",
        "claude",
        [
            Path.home() / ".local" / "bin" / "claude",
            Path("/opt/homebrew/bin/claude"),
            Path("/usr/local/bin/claude"),
        ],
    )


def resolve_codex_bin() -> str:
    return resolve_bin(
        "CODEX_BIN",
        "codex",
        [
            Path("/opt/homebrew/bin/codex"),
            Path("/usr/local/bin/codex"),
            Path.home() / ".local" / "bin" / "codex",
        ],
    )


def resolve_agy_bin() -> str:
    return resolve_bin(
        "AGY_BIN",
        "agy",
        [
            Path.home() / ".local" / "bin" / "agy",
            Path("/opt/homebrew/bin/agy"),
            Path("/usr/local/bin/agy"),
        ],
    )


def resolve_gemini_bin() -> str:
    return resolve_bin(
        "GEMINI_BIN",
        "gemini",
        [
            Path("/opt/homebrew/bin/gemini"),
            Path("/usr/local/bin/gemini"),
            Path.home() / ".local" / "bin" / "gemini",
        ],
    )


def has_gemini_api_key_auth() -> bool:
    """Return True when Gemini CLI has independent API-key or Vertex AI auth configured."""
    return bool(
        os.environ.get("GEMINI_API_KEY")
        or os.environ.get("GOOGLE_API_KEY")
        or (
            os.environ.get("GOOGLE_GENAI_USE_VERTEXAI", "").strip().lower() in ("1", "true", "yes")
            and os.environ.get("GOOGLE_CLOUD_PROJECT")
        )
    )


def select_gemini_backend(
    requested: str = "auto",
    *,
    cooldowns: dict[str, dict[str, Any]] | None = None,
) -> tuple[str, str]:
    """Select the outside-Antigravity CLI backend for Gemini (`agy` or `gemini-cli`)."""
    choice = (requested or "auto").strip().lower()
    if choice not in VALID_GEMINI_BACKENDS:
        raise ValueError(
            f"Invalid --gemini-backend '{requested}'. Allowed: {', '.join(VALID_GEMINI_BACKENDS)}."
        )

    active_cd = cooldowns if cooldowns is not None else load_active_cooldowns()
    agy_cooled = ("gemini" in active_cd) or ("agy" in active_cd)

    if choice == "agy":
        return "agy", resolve_agy_bin()

    if choice == "gemini-cli":
        gbin = resolve_gemini_bin()
        if not has_gemini_api_key_auth():
            raise RuntimeError(
                "Gemini CLI personal OAuth is unsupported for individuals. "
                "Set GEMINI_API_KEY (Google AI Studio) or Vertex AI env vars, or use --gemini-backend agy."
            )
        return "gemini-cli", gbin

    # auto: prefer agy when not on cooldown; fall back to gemini-cli if independent API auth exists
    agy_bin: str | None = None
    try:
        agy_bin = resolve_agy_bin()
    except FileNotFoundError:
        agy_bin = None

    if agy_bin and not agy_cooled:
        return "agy", agy_bin

    if has_gemini_api_key_auth():
        try:
            return "gemini-cli", resolve_gemini_bin()
        except FileNotFoundError:
            pass

    if agy_bin:
        return "agy", agy_bin

    raise FileNotFoundError(
        "No usable outside-Antigravity Gemini CLI backend found. "
        "Install `agy` (Antigravity CLI) or install `gemini` with GEMINI_API_KEY set."
    )


def resolve_agy_model_slug(model: str | None, effort: str) -> str:
    """Map canonical Gemini 4 model ID + effort into an `agy --model` slug."""
    eff = validate_effort(effort)
    raw = (model or DEFAULT_MODEL_BY_PROVIDER["gemini"]).strip().lower()
    if re.search(r"-(medium|high|xhigh|max)$", raw):
        return raw
    if raw == "gemini-4-carbon":
        # `agy models` exposes gemini-4-carbon-medium and gemini-4-carbon-high
        mapped_eff = "medium" if eff == "medium" else "high"
        return f"gemini-4-carbon-{mapped_eff}"
    if raw in ("gemini-4-neon", "gemini-4-hydrogen"):
        mapped_eff = "xhigh" if eff in ("xhigh", "max") else eff
        return f"{raw}-{mapped_eff}"
    return raw


def resolve_dir(path_str: str | None, *, label: str = "cwd") -> Path:
    target = Path(path_str).expanduser().resolve() if path_str else Path.cwd().resolve()
    if not target.exists():
        raise FileNotFoundError(f"Target {label} does not exist: {target}")
    if not target.is_dir():
        raise NotADirectoryError(f"Target {label} is not a directory: {target}")
    return target


def read_prompt(prompt: str | None, prompt_file: str | None) -> str:
    if prompt is not None and prompt_file is not None:
        raise ValueError("Specify either --prompt or --prompt-file, not both.")
    if prompt_file is not None:
        path = Path(prompt_file).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Prompt file does not exist: {path}")
        text = path.read_text(encoding="utf-8")
    elif prompt == "-":
        text = sys.stdin.read()
    elif prompt is not None:
        text = prompt
    else:
        raise ValueError("A prompt is required via --prompt, --prompt-file, or '--prompt -'.")

    if not text.strip():
        raise ValueError("Prompt text is empty.")
    return text


def normalize_str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    raise ValueError(f"Expected string or list of strings, got {type(value).__name__}")


def slugify(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", text.strip()).strip("-")
    return cleaned[:48] or "job"


def read_codex_models_cache(cache_path: Path | None = None) -> dict[str, Any]:
    """Read available Codex models from ~/.codex/models_cache.json."""
    target = cache_path or (Path.home() / ".codex" / "models_cache.json")
    if not target.is_file():
        return {
            "exists": False,
            "path": str(target),
            "fetched_at": None,
            "visible_models": [],
            "all_models": [],
            "models": {},
        }
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "exists": True,
            "path": str(target),
            "error": str(exc),
            "fetched_at": None,
            "visible_models": [],
            "all_models": [],
            "models": {},
        }

    models_list = raw.get("models", []) if isinstance(raw, dict) else []
    visible: list[str] = []
    all_slugs: list[str] = []
    details: dict[str, dict[str, Any]] = {}
    for entry in models_list:
        if not isinstance(entry, dict):
            continue
        slug = str(entry.get("slug") or entry.get("id") or "").strip()
        if not slug:
            continue
        all_slugs.append(slug)
        vis = entry.get("visibility")
        if vis != "hide":
            visible.append(slug)
        efforts = [
            e.get("effort") if isinstance(e, dict) else str(e)
            for e in (entry.get("supported_reasoning_levels") or [])
        ]
        details[slug] = {
            "visibility": vis,
            "default_reasoning_level": entry.get("default_reasoning_level"),
            "supported_efforts": [e for e in efforts if e],
            "description": entry.get("description") or "",
        }
    return {
        "exists": True,
        "path": str(target),
        "fetched_at": raw.get("fetched_at") if isinstance(raw, dict) else None,
        "visible_models": visible,
        "all_models": all_slugs,
        "models": details,
    }


# ---------------------------------------------------------------------------
# Reset-time parsing and provider cooldown tracking
# ---------------------------------------------------------------------------


def parse_reset_time(
    text: str | None, *, now: datetime | None = None
) -> tuple[str | None, float | None]:
    """Extract quota reset time from provider error text.

    Returns (reset_at_iso_utc, reset_in_minutes). Returns (None, None) when unknown.
    """
    if not text:
        return None, None
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)

    # 1. Explicit relative duration: "in 1h 15m", "in 25m", "in 18 minutes", "retry after 900s"
    hm_match = re.search(
        r"\b(?:resets?\s+in|try\s+again\s+in|retry\s+(?:after|in)|available\s+in|wait)\s+"
        r"(?:(\d+)\s*(?:h|hr|hrs|hour|hours))?\s*"
        r"(?:(\d+)\s*(?:m|min|mins|minute|minutes))?\s*"
        r"(?:(\d+)\s*(?:s|sec|secs|second|seconds))?\b",
        text,
        re.IGNORECASE,
    )
    if hm_match and any(hm_match.groups()):
        hours = int(hm_match.group(1) or 0)
        minutes = int(hm_match.group(2) or 0)
        seconds = int(hm_match.group(3) or 0)
        total_seconds = hours * 3600 + minutes * 60 + seconds
        if total_seconds > 0:
            reset_at = current + timedelta(seconds=total_seconds)
            return reset_at.isoformat(), round(total_seconds / 60.0, 2)

    # 2. ISO-8601 timestamp in text
    iso_match = re.search(
        r"\b(20\d{2}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2}))\b",
        text,
    )
    if iso_match:
        raw_iso = iso_match.group(1).replace("Z", "+00:00")
        try:
            parsed_dt = datetime.fromisoformat(raw_iso)
            if parsed_dt.tzinfo is None:
                parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
            delta_min = (parsed_dt - current).total_seconds() / 60.0
            if delta_min > 0:
                return parsed_dt.astimezone(timezone.utc).isoformat(), round(delta_min, 2)
        except ValueError:
            pass

    # 3. Clock time: "resets 2:30pm", "resets at 14:30", "resets 5pm"
    clock_match = re.search(
        r"\bresets?\s+(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b",
        text,
        re.IGNORECASE,
    )
    if clock_match:
        hour = int(clock_match.group(1))
        minute = int(clock_match.group(2) or 0)
        ampm = (clock_match.group(3) or "").lower()
        if ampm == "pm" and hour < 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            local_now = current.astimezone()
            candidate = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if candidate <= local_now:
                candidate += timedelta(days=1)
            delta_min = (candidate - local_now).total_seconds() / 60.0
            return candidate.astimezone(timezone.utc).isoformat(), round(delta_min, 2)

    return None, None


def load_active_cooldowns(*, now: datetime | None = None) -> dict[str, dict[str, Any]]:
    """Load non-expired provider cooldown entries."""
    path = get_cooldowns_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}

    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)

    active: dict[str, dict[str, Any]] = {}
    for provider, info in data.items():
        if not isinstance(info, dict):
            continue
        reset_at_raw = info.get("reset_at")
        if isinstance(reset_at_raw, str):
            try:
                reset_dt = datetime.fromisoformat(reset_at_raw.replace("Z", "+00:00"))
                if reset_dt.tzinfo is None:
                    reset_dt = reset_dt.replace(tzinfo=timezone.utc)
                remaining_min = (reset_dt - current).total_seconds() / 60.0
                if remaining_min <= 0:
                    continue
                enriched = dict(info)
                enriched["reset_in_minutes"] = round(remaining_min, 2)
                active[provider] = enriched
                continue
            except ValueError:
                pass
        # If no reset_at was parseable, treat a cooldown as active for 15 minutes from recorded_at.
        recorded_raw = info.get("recorded_at")
        if isinstance(recorded_raw, str):
            try:
                rec_dt = datetime.fromisoformat(recorded_raw.replace("Z", "+00:00"))
                if rec_dt.tzinfo is None:
                    rec_dt = rec_dt.replace(tzinfo=timezone.utc)
                fallback_expiry = rec_dt + timedelta(minutes=15)
                remaining_min = (fallback_expiry - current).total_seconds() / 60.0
                if remaining_min > 0:
                    enriched = dict(info)
                    enriched["reset_in_minutes"] = None
                    enriched["cooldown_expires_in_minutes"] = round(remaining_min, 2)
                    active[provider] = enriched
            except ValueError:
                pass
    return active


def record_cooldown(
    provider: str,
    *,
    reason: str | None,
    reset_at: str | None,
    reset_in_minutes: float | None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Persist a provider cooldown timestamp in ~/.cache/agy-orchestrator/cooldowns.json."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    path = get_cooldowns_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = load_active_cooldowns(now=current)
    entry = {
        "provider": provider,
        "reason": (reason or "rate_limited")[:240],
        "recorded_at": current.isoformat(),
        "reset_at": reset_at,
        "reset_in_minutes": reset_in_minutes,
    }
    existing[provider] = entry
    path.write_text(json.dumps(existing, indent=2), encoding="utf-8")
    return entry


def clear_cooldowns(provider: str | None = None) -> dict[str, Any]:
    """Clear all or one provider's cooldown."""
    path = get_cooldowns_path()
    if not path.is_file():
        return {"cleared": provider or "all", "remaining": {}}
    if provider is None:
        path.unlink(missing_ok=True)
        return {"cleared": "all", "remaining": {}}
    existing = load_active_cooldowns()
    existing.pop(provider, None)
    path.write_text(json.dumps(existing, indent=2), encoding="utf-8")
    return {"cleared": provider, "remaining": existing}


# ---------------------------------------------------------------------------
# On-demand shared skill discovery & injection
# ---------------------------------------------------------------------------


def parse_skill_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Split optional YAML frontmatter from a SKILL.md document."""
    if not text.startswith("---"):
        return {}, text
    lines = text.splitlines()
    end_idx = None
    for idx in range(1, min(len(lines), 80)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return {}, text

    meta: dict[str, str] = {}
    current_key: str | None = None
    for line in lines[1:end_idx]:
        if ":" in line and not line.startswith((" ", "\t")):
            key, val = line.split(":", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if val in (">-", ">", "|", "|-"):
                val = ""
            meta[key] = val
            current_key = key
        elif current_key and line.startswith((" ", "\t")):
            meta[current_key] = (meta[current_key] + " " + line.strip()).strip()
    body = "\n".join(lines[end_idx + 1 :]).strip()
    return meta, body


def classify_skill_compatibility(name: str, text: str) -> str:
    """Tag a skill as `claude-only` or `all` (portable across Gemini, Claude, Codex)."""
    lowered_name = name.strip().lower()
    if lowered_name in CLAUDE_ONLY_SKILL_NAMES:
        return "claude-only"
    lowered_text = text.lower()
    if any(marker in lowered_text for marker in CLAUDE_ONLY_CONTENT_MARKERS):
        return "claude-only"
    return "all"


def get_skill_search_roots() -> list[tuple[str, Path, bool]]:
    """Return ordered (source_label, directory, recursive_marketplace) tuples."""
    override = os.environ.get("AGY_ORCHESTRATOR_SKILL_ROOTS")
    if override:
        roots: list[tuple[str, Path, bool]] = []
        for idx, raw in enumerate(override.split(os.pathsep)):
            if raw.strip():
                roots.append((f"custom-{idx}", Path(raw.strip()).expanduser(), False))
        return roots

    home = Path.home()
    return [
        ("agents", home / ".agents" / "skills", False),
        ("claude", home / ".claude" / "skills", False),
        ("gemini", home / ".gemini" / "config" / "skills", False),
        ("gemini-plugins", home / ".gemini" / "config" / "plugins", True),
        ("claude-marketplaces", home / ".claude" / "plugins" / "marketplaces", True),
    ]


def _scan_direct_skill_dir(root: Path, source: str, seen: dict[str, dict[str, Any]]) -> None:
    if not root.is_dir():
        return
    try:
        children = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return
    for child in children:
        if child.name.startswith(".") or child.name in CONTAINER_SYMLINK_SKIP:
            continue
        # Guard against broken or self-referential symlinks
        try:
            if not child.exists() or not child.is_dir():
                continue
        except OSError:
            continue
        skill_md = child / "SKILL.md"
        if not skill_md.is_file():
            continue
        try:
            content = skill_md.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        meta, _ = parse_skill_frontmatter(content)
        skill_name = (meta.get("name") or child.name).strip()
        key = skill_name.lower()
        if key in seen:
            continue
        seen[key] = {
            "name": skill_name,
            "dir_name": child.name,
            "source": source,
            "path": str(skill_md.resolve()),
            "description": (meta.get("description") or "")[:200],
            "compatibility": classify_skill_compatibility(skill_name, content),
        }


def _scan_recursive_skills(
    root: Path, source: str, seen: dict[str, dict[str, Any]], *, max_depth: int = 5
) -> None:
    if not root.is_dir():
        return
    base_parts = len(root.parts)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        depth = len(current.parts) - base_parts
        dirnames[:] = [
            d for d in sorted(dirnames) if not d.startswith(".") and d not in ("node_modules", "__pycache__")
        ]
        if depth >= max_depth:
            dirnames[:] = []
        if "SKILL.md" not in filenames:
            continue
        skill_md = current / "SKILL.md"
        try:
            content = skill_md.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        meta, _ = parse_skill_frontmatter(content)
        skill_name = (meta.get("name") or current.name).strip()
        key = skill_name.lower()
        if key in seen:
            continue
        seen[key] = {
            "name": skill_name,
            "dir_name": current.name,
            "source": source,
            "path": str(skill_md.resolve()),
            "description": (meta.get("description") or "")[:200],
            "compatibility": classify_skill_compatibility(skill_name, content),
        }


def discover_skills(*, include_marketplaces: bool = False) -> list[dict[str, Any]]:
    """Discover deduplicated skills across local roots."""
    seen: dict[str, dict[str, Any]] = {}
    for source, root, is_recursive in get_skill_search_roots():
        if source == "claude-marketplaces" and not include_marketplaces:
            continue
        if is_recursive:
            max_depth = 4 if source == "gemini-plugins" else 5
            _scan_recursive_skills(root, source, seen, max_depth=max_depth)
        else:
            _scan_direct_skill_dir(root, source, seen)
    return sorted(seen.values(), key=lambda item: item["name"].lower())


def resolve_skills_for_injection(
    skill_names: list[str],
    *,
    provider: str,
    allow_claude_only: bool = False,
    max_chars_per_skill: int = 24000,
) -> tuple[str, list[dict[str, Any]], list[str]]:
    """Resolve requested skills by name and build a compact prompt injection block."""
    if not skill_names:
        return "", [], []

    catalog = {s["name"].lower(): s for s in discover_skills(include_marketplaces=False)}
    by_dir = {s["dir_name"].lower(): s for s in catalog.values()}

    missing = [
        name for name in skill_names if name.strip().lower() not in catalog and name.strip().lower() not in by_dir
    ]
    if missing:
        # Lazily scan marketplaces only when a requested skill is not in primary roots
        full = discover_skills(include_marketplaces=True)
        catalog = {s["name"].lower(): s for s in full}
        by_dir = {s["dir_name"].lower(): s for s in full}

    blocks: list[str] = []
    attached: list[dict[str, Any]] = []
    warnings: list[str] = []
    for raw_name in skill_names:
        lookup = raw_name.strip().lower()
        entry = catalog.get(lookup) or by_dir.get(lookup)
        if not entry:
            raise FileNotFoundError(
                f"Skill '{raw_name}' was not found in local skill roots. "
                "Run `orchestrator_job.py skills search <query>` to check available skill names."
            )
        if entry["compatibility"] == "claude-only" and provider != "claude":
            if not allow_claude_only:
                raise ValueError(
                    f"Skill '{entry['name']}' is tagged 'claude-only' and incompatible with provider '{provider}'. "
                    "Pass --allow-claude-only-skill to force injection."
                )
            warnings.append(
                f"Injected claude-only skill '{entry['name']}' into provider '{provider}'."
            )

        raw_text = Path(entry["path"]).read_text(encoding="utf-8", errors="replace")
        _, body = parse_skill_frontmatter(raw_text)
        truncated = False
        if len(body) > max_chars_per_skill:
            body = body[:max_chars_per_skill] + "\n...[truncated by orchestrator_job.py]..."
            truncated = True
        blocks.append(
            f'<attached_skill name="{entry["name"]}" source="{entry["source"]}" path="{entry["path"]}">\n'
            f"{body}\n"
            "</attached_skill>"
        )
        attached.append(
            {
                "name": entry["name"],
                "source": entry["source"],
                "path": entry["path"],
                "compatibility": entry["compatibility"],
                "truncated": truncated,
            }
        )

    header = (
        "The orchestrator attached the following skill instructions on demand. "
        "Follow them where they apply to this task:\n\n"
    )
    return header + "\n\n".join(blocks), attached, warnings


# ---------------------------------------------------------------------------
# Command builders (Claude CLI & Codex CLI)
# ---------------------------------------------------------------------------


def combine_append_system_prompt(
    user_append: str | None, *, include_default_guardrails: bool = True
) -> str | None:
    parts: list[str] = []
    if include_default_guardrails:
        parts.append(DEFAULT_GUARDRAILS)
    if user_append and user_append.strip():
        parts.append(user_append.strip())
    return "\n\n".join(parts) if parts else None


def build_effective_prompt(
    prompt: str,
    *,
    provider: str,
    skill_block: str = "",
    include_default_guardrails: bool = True,
) -> str:
    """Assemble final prompt with optional on-demand skills (and guardrails for Codex/Gemini)."""
    parts: list[str] = []
    if provider in ("codex", "gemini") and include_default_guardrails:
        parts.append(DEFAULT_GUARDRAILS)
    if skill_block:
        parts.append(skill_block)
    parts.append(prompt)
    return "\n\n".join(parts)


def build_claude_command(
    *,
    claude_bin: str,
    mode: str,
    prompt: str | None = None,
    permission_mode: str | None = DEFAULT_CLAUDE_PERMISSION_MODE,
    permission_prompts: str | None = None,
    restricted: bool = False,
    add_dirs: list[str] | None = None,
    allowed_tools: list[str] | None = None,
    disallowed_tools: list[str] | None = None,
    tools: str | None = None,
    model: str | None = None,
    fallback_model: str | None = None,
    effort: str = DEFAULT_EFFORT,
    worktree: str | bool | None = None,
    output_format: str | None = None,
    json_schema: str | None = None,
    max_budget_usd: float | None = None,
    resume: str | None = None,
    continue_last: bool = False,
    fork_session: bool = False,
    session_id: str | None = None,
    no_session_persistence: bool = False,
    agent: str | None = None,
    agents: str | None = None,
    mcp_configs: list[str] | None = None,
    strict_mcp_config: bool = False,
    lean: bool = True,
    safe_mode: bool = False,
    disable_slash_commands: bool = False,
    setting_sources: str | None = None,
    exclude_dynamic_system_prompt_sections: bool = False,
    bare: bool = False,
    system_prompt: str | None = None,
    append_system_prompt: str | None = None,
    include_default_guardrails: bool = True,
    name: str | None = None,
    extra_args: list[str] | None = None,
) -> list[str]:
    if mode not in ("print", "bg"):
        raise ValueError(f"Unsupported Claude mode: {mode}")
    validated_effort = validate_effort(effort)

    cmd: list[str] = [claude_bin]
    cmd.append("-p" if mode == "print" else "--bg")

    if restricted:
        cmd.append("--restricted")
        if permission_mode and permission_mode != "bypassPermissions":
            if permission_mode not in VALID_CLAUDE_PERMISSION_MODES:
                raise ValueError(f"Invalid Claude permission mode: {permission_mode}")
            cmd.extend(["--permission-mode", permission_mode])
    elif permission_mode:
        if permission_mode not in VALID_CLAUDE_PERMISSION_MODES:
            raise ValueError(f"Invalid Claude permission mode: {permission_mode}")
        cmd.extend(["--permission-mode", permission_mode])

    if model:
        cmd.extend(["--model", model])
    if fallback_model:
        cmd.extend(["--fallback-model", fallback_model])
    cmd.extend(["--effort", validated_effort])
    if name:
        cmd.extend(["--name", name])

    if worktree is True or worktree == "__AUTO__":
        cmd.append("-w")
    elif isinstance(worktree, str) and worktree.strip():
        cmd.extend(["-w", worktree.strip()])

    if resume:
        cmd.extend(["--resume", resume])
    elif continue_last:
        cmd.append("--continue")
    if fork_session:
        cmd.append("--fork-session")
    if session_id:
        cmd.extend(["--session-id", session_id])

    if agent:
        cmd.extend(["--agent", agent])
    if agents:
        cmd.extend(["--agents", agents])
    if bare:
        cmd.append("--bare")
    if safe_mode:
        cmd.append("--safe-mode")

    effective_strict_mcp = strict_mcp_config or (lean and not bare and not safe_mode)
    effective_disable_slash = disable_slash_commands or (lean and not bare and not safe_mode)
    effective_setting_sources = setting_sources
    if effective_setting_sources is None and lean and not bare and not safe_mode and not restricted:
        effective_setting_sources = DEFAULT_CLAUDE_LEAN_SETTING_SOURCES
    effective_exclude_dynamic = (
        exclude_dynamic_system_prompt_sections or (lean and not bare)
    ) and not system_prompt

    if effective_strict_mcp:
        cmd.append("--strict-mcp-config")
    if effective_disable_slash:
        cmd.append("--disable-slash-commands")
    if effective_setting_sources:
        cmd.extend(["--setting-sources", effective_setting_sources])
    if effective_exclude_dynamic:
        cmd.append("--exclude-dynamic-system-prompt-sections")

    if system_prompt:
        cmd.extend(["--system-prompt", system_prompt])

    combined_append = combine_append_system_prompt(
        append_system_prompt,
        include_default_guardrails=include_default_guardrails,
    )
    if combined_append:
        cmd.extend(["--append-system-prompt", combined_append])

    if mode == "print":
        if permission_prompts:
            if permission_prompts not in VALID_CLAUDE_PERMISSION_PROMPTS:
                raise ValueError(f"Invalid permission prompts target: {permission_prompts}")
            cmd.extend(["--permission-prompts", permission_prompts])
        if output_format:
            if output_format not in VALID_CLAUDE_OUTPUT_FORMATS:
                raise ValueError(f"Invalid Claude output format: {output_format}")
            cmd.extend(["--output-format", output_format])
        if json_schema:
            cmd.extend(["--json-schema", json_schema])
        if max_budget_usd is not None:
            cmd.extend(["--max-budget-usd", str(max_budget_usd)])
        if no_session_persistence:
            cmd.append("--no-session-persistence")

    if tools is not None:
        cmd.extend(["--tools", tools])

    for d in add_dirs or []:
        resolved = resolve_dir(d, label="add-dir")
        cmd.extend(["--add-dir", str(resolved)])

    for cfg in mcp_configs or []:
        cmd.extend(["--mcp-config", cfg])

    if allowed_tools:
        cmd.append("--allowedTools")
        cmd.extend(allowed_tools)

    if disallowed_tools:
        cmd.append("--disallowedTools")
        cmd.extend(disallowed_tools)

    if extra_args:
        cmd.extend(extra_args)

    if prompt is not None:
        cmd.append("--")
        cmd.append(prompt)

    return cmd


def build_codex_command(
    *,
    codex_bin: str,
    prompt: str,
    model: str | None = None,
    effort: str = DEFAULT_EFFORT,
    cwd: Path | None = None,
    sandbox: str = DEFAULT_CODEX_SANDBOX,
    approval_policy: str | None = None,
    restricted: bool = False,
    worktree: str | bool | None = None,
    add_dirs: list[str] | None = None,
    resume: str | None = None,
    lean: bool = True,
    json_output: bool = True,
    ephemeral: bool = False,
    skip_git_repo_check: bool = False,
    output_schema: str | None = None,
    images: list[str] | None = None,
    extra_args: list[str] | None = None,
) -> list[str]:
    """Build a verified `codex exec` or `codex exec resume` command."""
    validated_effort = validate_effort(effort)
    effective_model = model or DEFAULT_MODEL_BY_PROVIDER["codex"]
    is_resume = bool(resume and resume.strip())

    cmd: list[str] = [codex_bin, "exec"]
    if is_resume:
        cmd.append("resume")

    cmd.extend(["-m", effective_model])
    cmd.extend(["-c", f'model_reasoning_effort="{validated_effort}"'])

    if lean:
        cmd.append("--ignore-user-config")
        cmd.extend(["--disable", "plugins", "--disable", "apps"])

    effective_sandbox = "read-only" if restricted else sandbox
    if effective_sandbox not in VALID_CODEX_SANDBOX_MODES:
        raise ValueError(f"Invalid Codex sandbox mode: {effective_sandbox}")

    if not is_resume:
        if cwd is not None:
            cmd.extend(["-C", str(cwd)])
        if effective_sandbox == "read-only":
            cmd.extend(["-s", "read-only", "-c", 'approval_policy="never"'])
        elif approval_policy:
            if approval_policy not in VALID_CODEX_APPROVAL_POLICIES:
                raise ValueError(f"Invalid Codex approval policy: {approval_policy}")
            cmd.extend(["-s", effective_sandbox, "-c", f'approval_policy="{approval_policy}"'])
        elif effective_sandbox == "workspace-write":
            # Automatic approval review inside workspace-write sandbox
            cmd.append("--approve-for-me")
        else:
            cmd.extend(["-s", effective_sandbox])
        for d in add_dirs or []:
            resolved = resolve_dir(d, label="add-dir")
            cmd.extend(["--add-dir", str(resolved)])
    else:
        if effective_sandbox == "read-only":
            cmd.extend(["-c", 'approval_policy="never"'])
        elif approval_policy:
            if approval_policy not in VALID_CODEX_APPROVAL_POLICIES:
                raise ValueError(f"Invalid Codex approval policy: {approval_policy}")
            cmd.extend(["-c", f'approval_policy="{approval_policy}"'])
        else:
            cmd.extend(["-c", 'approvals_reviewer="auto_review"'])

    if worktree:
        cmd.append("--worktree")
    if ephemeral:
        cmd.append("--ephemeral")
    if skip_git_repo_check:
        cmd.append("--skip-git-repo-check")
    if output_schema:
        cmd.extend(["--output-schema", output_schema])
    if json_output:
        cmd.append("--json")
    for img in images or []:
        cmd.extend(["-i", img])
    if extra_args:
        cmd.extend(extra_args)

    if is_resume:
        cmd.append(str(resume).strip())
    cmd.append(prompt)
    return cmd


def build_agy_command(
    *,
    agy_bin: str,
    prompt: str,
    model: str | None = None,
    effort: str = DEFAULT_EFFORT,
    restricted: bool = False,
    add_dirs: list[str] | None = None,
    resume: str | None = None,
    lean: bool = True,
    sandbox: bool = False,
    json_schema: str | None = None,
    extra_args: list[str] | None = None,
) -> list[str]:
    """Build a verified `agy` print-mode command for outside-Antigravity Gemini 4 runs."""
    validated_effort = validate_effort(effort)
    model_slug = resolve_agy_model_slug(model, validated_effort)

    cmd: list[str] = [agy_bin, "--model", model_slug, "--output-format", "json"]
    if restricted:
        cmd.extend(["--mode", "plan"])
    else:
        cmd.extend(["--mode", "accept-edits"])
        if lean:
            cmd.append("--disable-slash-commands")
    if sandbox:
        cmd.append("--sandbox")
    if resume and resume.strip():
        cmd.extend(["--resume", resume.strip()])
    if json_schema:
        cmd.extend(["--json-schema", json_schema])
    for d in add_dirs or []:
        resolved = resolve_dir(d, label="add-dir")
        cmd.extend(["--add-dir", str(resolved)])
    if extra_args:
        cmd.extend(extra_args)
    cmd.extend(["-p", prompt])
    return cmd


def build_gemini_cli_command(
    *,
    gemini_bin: str,
    prompt: str,
    model: str | None = None,
    effort: str = DEFAULT_EFFORT,
    restricted: bool = False,
    worktree: str | bool | None = None,
    add_dirs: list[str] | None = None,
    resume: str | None = None,
    extra_args: list[str] | None = None,
) -> list[str]:
    """Build a verified `gemini` CLI headless command (requires GEMINI_API_KEY or Vertex auth)."""
    validate_effort(effort)
    effective_model = model or DEFAULT_MODEL_BY_PROVIDER["gemini"]
    cmd: list[str] = [
        gemini_bin,
        "-m",
        effective_model,
        "-o",
        "json",
        "--skip-trust",
        "--approval-mode",
        "plan" if restricted else "auto_edit",
    ]
    if worktree is True or worktree == "__AUTO__":
        cmd.append("-w")
    elif isinstance(worktree, str) and worktree.strip():
        cmd.extend(["-w", worktree.strip()])
    if resume and resume.strip():
        cmd.extend(["-r", resume.strip()])
    for d in add_dirs or []:
        resolved = resolve_dir(d, label="add-dir")
        cmd.extend(["--include-directories", str(resolved)])
    if extra_args:
        cmd.extend(extra_args)
    cmd.extend(["-p", prompt])
    return cmd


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
            "total_input_tokens": max(inp, cache_read + cache_create),
            "output_tokens": _as_int(raw_usage.get("output_tokens")),
            "thinking_tokens": _as_int(raw_usage.get("thinking_tokens")),
        }

    return {
        "session_id": parsed.get("conversation_id") or parsed.get("session_id"),
        "result": parsed.get("response") if parsed.get("response") is not None else parsed.get("result"),
        "status": status or None,
        "is_error": is_error,
        "error": parsed.get("error"),
        "num_turns": parsed.get("num_turns"),
        "usage": usage,
    }


# ---------------------------------------------------------------------------
# Subprocess execution, git inspection, and output parsing
# ---------------------------------------------------------------------------


def execute_subprocess(
    cmd: list[str],
    cwd: Path,
    timeout: int | None = None,
    *,
    mark_as_worker: bool = False,
) -> dict[str, Any]:
    start = time.monotonic()
    env = None
    if mark_as_worker:
        env = dict(os.environ)
        env[WORKER_ENV_FLAG] = "1"
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            check=False,
        )
        duration = round(time.monotonic() - start, 3)
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "timed_out": False,
            "duration_sec": duration,
            "cwd": str(cwd),
            "stdout": proc.stdout,
            "stderr": proc.stderr,
        }
    except subprocess.TimeoutExpired as exc:
        duration = round(time.monotonic() - start, 3)
        stdout = (
            exc.stdout.decode("utf-8", errors="replace")
            if isinstance(exc.stdout, bytes)
            else (exc.stdout or "")
        )
        stderr = (
            exc.stderr.decode("utf-8", errors="replace")
            if isinstance(exc.stderr, bytes)
            else (exc.stderr or "")
        )
        return {
            "ok": False,
            "returncode": 124,
            "timed_out": True,
            "duration_sec": duration,
            "cwd": str(cwd),
            "stdout": stdout,
            "stderr": stderr or f"Timed out after {timeout}s",
        }
    except OSError as exc:
        duration = round(time.monotonic() - start, 3)
        return {
            "ok": False,
            "returncode": 127,
            "timed_out": False,
            "duration_sec": duration,
            "cwd": str(cwd),
            "stdout": "",
            "stderr": f"Failed to execute command: {exc}",
        }


def inspect_git_dirty_files(cwd: Path, *, limit: int = 100) -> list[str] | None:
    if not cwd.exists() or not cwd.is_dir():
        return None
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    return lines[:limit]


def capture_git_diff(cwd: Path, *, max_chars: int = 24000) -> str | None:
    """Capture bounded tracked git diff for mid-task Handoff Packets."""
    if not cwd.exists() or not cwd.is_dir():
        return None
    try:
        proc = subprocess.run(
            ["git", "diff", "HEAD"],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    diff_text = proc.stdout
    if len(diff_text) > max_chars:
        return diff_text[:max_chars] + "\n...[diff truncated by orchestrator_job.py]..."
    return diff_text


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
) -> dict[str, Any]:
    is_error, structured_texts, api_status = _extract_error_context(parsed, ok=ok)

    if isinstance(parsed, dict):
        err_val = parsed.get("error")
        if isinstance(err_val, str) and err_val.strip().lower() in RATE_LIMIT_ERROR_CODES:
            detail = parsed.get("result") or parsed.get("message") or err_val
            return {"rate_limited": True, "rate_limit_reason": str(detail).strip()[:240]}
        if isinstance(err_val, dict):
            err_type = str(err_val.get("type") or err_val.get("code") or "").strip().lower()
            err_msg = str(err_val.get("message") or "").strip()
            if err_type in RATE_LIMIT_ERROR_CODES:
                return {"rate_limited": True, "rate_limit_reason": (err_msg or err_type)[:240]}
        if api_status in RATE_LIMIT_HTTP_STATUSES:
            detail = parsed.get("result") or parsed.get("message") or f"API error status {api_status}"
            return {"rate_limited": True, "rate_limit_reason": str(detail).strip()[:240]}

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
            return {"rate_limited": True, "rate_limit_reason": matched}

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


def recommend_limit_action(
    *, failure_stage: str | None, reset_in_minutes: float | None
) -> str | None:
    """Apply the smart limit policy: before_start -> fallback_now; mid_task < 30m -> wait_and_resume; else handoff_fallback."""
    if failure_stage is None:
        return None
    if failure_stage == "before_start":
        return "fallback_now"
    if reset_in_minutes is not None and reset_in_minutes < WAIT_RESUME_THRESHOLD_MINUTES:
        return "wait_and_resume"
    return "handoff_fallback"


def suggest_fallback_models(provider: str, model: str | None) -> list[dict[str, str]]:
    """Suggest equal-tier fallback models across other providers."""
    m = (model or "").strip().lower()
    mapping: dict[str, list[str]] = {
        "claude-haiku-5-5": ["gpt-6-luna", "gemini-4-hydrogen"],
        "claude-sonnet-5-5": ["gpt-6.2-sol", "gemini-4-neon"],
        "claude-opus-5-5": ["gpt-6.3-astra", "gemini-4-carbon"],
        "claude-fable-5-2": ["gpt-6.3-astra", "claude-opus-5-5", "gemini-4-carbon"],
        "gpt-6-luna": ["claude-haiku-5-5", "gemini-4-hydrogen"],
        "gpt-6.1-terra": ["gemini-4-neon", "claude-sonnet-5-5"],
        "gpt-6.2-sol": ["claude-sonnet-5-5", "gemini-4-neon"],
        "gpt-6.3-astra": ["claude-opus-5-5", "gemini-4-carbon"],
    }
    if m in mapping:
        candidates = mapping[m]
    elif provider == "claude":
        candidates = ["gpt-6.2-sol", "gemini-4-neon"]
    else:
        candidates = ["claude-sonnet-5-5", "gemini-4-neon"]

    result: list[dict[str, str]] = []
    for slug in candidates:
        info = MODEL_CATALOG.get(slug, {})
        result.append(
            {
                "model": slug,
                "provider": str(info.get("provider") or "unknown"),
                "execution": str(info.get("execution") or "cli"),
                "display_name": str(info.get("display_name") or slug),
            }
        )
    return result


def save_handoff_packet(
    *,
    provider: str,
    model: str | None,
    effort: str,
    cwd: Path,
    original_prompt: str,
    skills: list[str],
    session_id: str | None,
    resumable: bool,
    dirty_files: list[str] | None,
    stdout: str,
    stderr: str,
    failure_reason: str | None,
    reset_at: str | None,
    reset_in_minutes: float | None,
    recommended_action: str | None,
) -> str:
    """Persist a compact mid-task Handoff Packet JSON file and return its path."""
    handoffs_dir = get_handoffs_dir()
    handoffs_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    handoff_id = f"{stamp}_{provider}_{slugify(cwd.name)}"
    path = handoffs_dir / f"{handoff_id}.json"

    combined_logs = "\n".join(part for part in (stdout.strip(), stderr.strip()) if part)
    tail_lines = combined_logs.splitlines()[-40:] if combined_logs else []
    diff_text = capture_git_diff(cwd)

    packet = {
        "handoff_id": handoff_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source_provider": provider,
        "source_model": model,
        "source_effort": effort,
        "source_session_id": session_id,
        "resumable": resumable,
        "cwd": str(cwd),
        "original_prompt": original_prompt,
        "skills": skills,
        "dirty_files": dirty_files or [],
        "git_diff": diff_text or "",
        "worker_log_tail": "\n".join(tail_lines),
        "failure_reason": failure_reason,
        "reset_at": reset_at,
        "reset_in_minutes": reset_in_minutes,
        "recommended_action": recommended_action,
        "suggested_fallbacks": suggest_fallback_models(provider, model),
    }
    path.write_text(json.dumps(packet, indent=2), encoding="utf-8")
    return str(path)


def extract_run_diagnostics(
    parsed: Any,
    *,
    provider: str,
    model: str | None,
    effort: str,
    ok: bool | None,
    stdout: str = "",
    stderr: str = "",
    cwd: Path | None = None,
    timed_out: bool = False,
    no_session_persistence: bool = False,
    original_prompt: str | None = None,
    skills: list[str] | None = None,
    persist_state: bool = True,
) -> dict[str, Any]:
    """Normalize diagnostics across Claude and Codex runs, recording cooldowns and Handoff Packets."""
    rate_info = detect_rate_limit(parsed, ok=ok, stdout=stdout, stderr=stderr)
    auth_info = detect_auth_error(parsed, ok=ok, stdout=stdout, stderr=stderr)
    budget_exceeded = detect_budget_exceeded(parsed)
    parsed_is_error = isinstance(parsed, dict) and (
        parsed.get("is_error") is True or parsed.get("type") == "error"
    )
    effective_ok = (
        (ok is not False)
        and not parsed_is_error
        and not rate_info["rate_limited"]
        and not auth_info["auth_error"]
        and not budget_exceeded
    )

    denials: list[Any] = []
    models_used: list[str] = []
    session_id: str | None = None
    total_cost_usd: float | None = None
    num_turns: int | None = None
    usage: dict[str, int] | None = None

    if isinstance(parsed, dict):
        session_id = parsed.get("session_id")
        num_turns = parsed.get("num_turns")
        if provider == "claude":
            raw_denials = parsed.get("permission_denials")
            denials = raw_denials if isinstance(raw_denials, list) else []
            model_usage = parsed.get("modelUsage")
            models_used = sorted(model_usage.keys()) if isinstance(model_usage, dict) else []
            total_cost_usd = parsed.get("total_cost_usd")
            usage = extract_claude_usage(parsed)
        else:
            models_used = [model] if model else []
            raw_usage = parsed.get("usage")
            usage = raw_usage if isinstance(raw_usage, dict) else None
            # Detect Codex approval rejections in errors/stderr
            if not effective_ok:
                block_hit = _find_pattern_match(
                    "\n".join(parsed.get("errors") or []) + "\n" + stderr,
                    CODEX_APPROVAL_BLOCK_PATTERNS,
                )
                if block_hit:
                    denials = [{"reason": block_hit}]

    blocked = len(denials) > 0
    dirty_files: list[str] | None = None
    if cwd is not None and (not effective_ok or blocked or timed_out):
        dirty_files = inspect_git_dirty_files(cwd)

    has_dirty = bool(dirty_files)
    has_turns = isinstance(num_turns, int) and num_turns > 1
    has_spend = (
        isinstance(total_cost_usd, (int, float))
        and not isinstance(total_cost_usd, bool)
        and total_cost_usd > 0
    )
    has_codex_tokens = (
        provider == "codex"
        and isinstance(usage, dict)
        and int(usage.get("output_tokens", 0)) > 0
        and isinstance(num_turns, int)
        and num_turns >= 1
        and has_dirty
    )
    partial_work = has_dirty or has_turns or has_spend or has_codex_tokens

    failure_stage: str | None = None
    if not effective_ok:
        failure_stage = "mid_task" if partial_work else "before_start"

    reset_at: str | None = None
    reset_in_minutes: float | None = None
    recommended_action: str | None = None
    handoff_file: str | None = None
    resumable = bool(session_id and not no_session_persistence)

    if rate_info["rate_limited"]:
        reset_source = "\n".join(
            part for part in (rate_info.get("rate_limit_reason") or "", stderr, stdout) if part
        )
        reset_at, reset_in_minutes = parse_reset_time(reset_source)
        recommended_action = recommend_limit_action(
            failure_stage=failure_stage,
            reset_in_minutes=reset_in_minutes,
        )
        if persist_state:
            record_cooldown(
                provider,
                reason=rate_info.get("rate_limit_reason"),
                reset_at=reset_at,
                reset_in_minutes=reset_in_minutes,
            )

    if (
        persist_state
        and cwd is not None
        and original_prompt
        and partial_work
        and (rate_info["rate_limited"] or budget_exceeded or timed_out)
    ):
        handoff_file = save_handoff_packet(
            provider=provider,
            model=model,
            effort=effort,
            cwd=cwd,
            original_prompt=original_prompt,
            skills=skills or [],
            session_id=session_id,
            resumable=resumable,
            dirty_files=dirty_files,
            stdout=stdout,
            stderr=stderr,
            failure_reason=rate_info.get("rate_limit_reason")
            or ("budget_exceeded" if budget_exceeded else "timed_out"),
            reset_at=reset_at,
            reset_in_minutes=reset_in_minutes,
            recommended_action=recommended_action,
        )

    return {
        "effective_ok": effective_ok,
        "provider": provider,
        "model": model,
        "effort": effort,
        "session_id": session_id,
        "resumable": resumable,
        "blocked": blocked,
        "permission_denials": denials,
        "budget_exceeded": budget_exceeded,
        "total_cost_usd": total_cost_usd,
        "num_turns": num_turns,
        "models_used": models_used,
        "usage": usage,
        "dirty_files": dirty_files,
        "partial_work": partial_work,
        "failure_stage": failure_stage,
        "reset_at": reset_at,
        "reset_in_minutes": reset_in_minutes,
        "recommended_action": recommended_action,
        "handoff_file": handoff_file,
        "suggested_fallbacks": (
            suggest_fallback_models(provider, model)
            if (rate_info["rate_limited"] or auth_info["auth_error"] or budget_exceeded)
            else []
        ),
        **rate_info,
        **auth_info,
    }


# ---------------------------------------------------------------------------
# Subcommand handlers
# ---------------------------------------------------------------------------


def execute_single_run(
    *,
    provider: str,
    cwd: Path,
    prompt: str,
    model: str | None,
    effort: str,
    skills: list[str],
    allow_claude_only_skill: bool,
    lean: bool,
    include_default_guardrails: bool,
    worktree: str | bool | None = None,
    add_dirs: list[str] | None = None,
    restricted: bool = False,
    resume: str | None = None,
    timeout: int | None = None,
    dry_run: bool = False,
    allow_nested: bool = False,
    # Claude-specific options
    permission_mode: str | None = DEFAULT_CLAUDE_PERMISSION_MODE,
    permission_mode_explicit: bool = False,
    permission_prompts: str | None = None,
    allowed_tools: list[str] | None = None,
    disallowed_tools: list[str] | None = None,
    tools: str | None = None,
    fallback_model: str | None = None,
    output_format: str | None = None,
    json_schema: str | None = None,
    max_budget_usd: float | None = None,
    continue_last: bool = False,
    fork_session: bool = False,
    session_id: str | None = None,
    no_session_persistence: bool = False,
    agent: str | None = None,
    agents: str | None = None,
    mcp_configs: list[str] | None = None,
    strict_mcp_config: bool = False,
    safe_mode: bool = False,
    disable_slash_commands: bool = False,
    setting_sources: str | None = None,
    exclude_dynamic_system_prompt_sections: bool = False,
    bare: bool = False,
    system_prompt: str | None = None,
    append_system_prompt: str | None = None,
    name: str | None = None,
    # Codex-specific options
    sandbox: str = DEFAULT_CODEX_SANDBOX,
    approval_policy: str | None = None,
    ephemeral: bool = False,
    skip_git_repo_check: bool = False,
    output_schema: str | None = None,
    images: list[str] | None = None,
    # Gemini outside-Antigravity options
    gemini_backend: str = "auto",
    extra_args: list[str] | None = None,
    wrap_json: bool = True,
) -> tuple[int, dict[str, Any]]:
    """Build and execute a single Claude, Codex, or outside-Antigravity Gemini run."""
    enforce_not_nested_worker(allow_nested=allow_nested)
    prov = validate_provider(provider)
    eff = validate_effort(effort)
    effective_model = model or DEFAULT_MODEL_BY_PROVIDER[prov]
    resolved_gemini_backend: str | None = None

    skill_block, attached_skills, skill_warnings = resolve_skills_for_injection(
        skills,
        provider=prov,
        allow_claude_only=allow_claude_only_skill,
    )
    final_prompt = build_effective_prompt(
        prompt,
        provider=prov,
        skill_block=skill_block,
        include_default_guardrails=include_default_guardrails,
    )

    if prov == "claude":
        claude_bin = resolve_claude_bin()
        eff_output_format = output_format or ("json" if wrap_json else None)
        cmd = build_claude_command(
            claude_bin=claude_bin,
            mode="print",
            prompt=final_prompt,
            permission_mode=None if (restricted and not permission_mode_explicit) else permission_mode,
            permission_prompts=permission_prompts,
            restricted=restricted,
            add_dirs=add_dirs,
            allowed_tools=allowed_tools,
            disallowed_tools=disallowed_tools,
            tools=tools,
            model=effective_model,
            fallback_model=fallback_model,
            effort=eff,
            worktree=worktree,
            output_format=eff_output_format,
            json_schema=json_schema,
            max_budget_usd=max_budget_usd,
            resume=resume,
            continue_last=continue_last,
            fork_session=fork_session,
            session_id=session_id,
            no_session_persistence=no_session_persistence,
            agent=agent,
            agents=agents,
            mcp_configs=mcp_configs,
            strict_mcp_config=strict_mcp_config,
            lean=lean,
            safe_mode=safe_mode,
            disable_slash_commands=disable_slash_commands,
            setting_sources=setting_sources,
            exclude_dynamic_system_prompt_sections=exclude_dynamic_system_prompt_sections,
            bare=bare,
            system_prompt=system_prompt,
            append_system_prompt=append_system_prompt,
            include_default_guardrails=include_default_guardrails,
            name=name,
            extra_args=extra_args,
        )
    elif prov == "codex":
        codex_bin = resolve_codex_bin()
        cmd = build_codex_command(
            codex_bin=codex_bin,
            prompt=final_prompt,
            model=effective_model,
            effort=eff,
            cwd=cwd,
            sandbox=sandbox,
            approval_policy=approval_policy,
            restricted=restricted,
            worktree=worktree,
            add_dirs=add_dirs,
            resume=resume,
            lean=lean,
            json_output=True,
            ephemeral=ephemeral or no_session_persistence,
            skip_git_repo_check=skip_git_repo_check,
            output_schema=output_schema,
            images=images,
            extra_args=extra_args,
        )
    else:
        resolved_gemini_backend, gbin = select_gemini_backend(gemini_backend)
        if resolved_gemini_backend == "agy":
            cmd = build_agy_command(
                agy_bin=gbin,
                prompt=final_prompt,
                model=effective_model,
                effort=eff,
                restricted=restricted,
                add_dirs=add_dirs,
                resume=resume,
                lean=lean,
                json_schema=json_schema,
                extra_args=extra_args,
            )
        else:
            cmd = build_gemini_cli_command(
                gemini_bin=gbin,
                prompt=final_prompt,
                model=effective_model,
                effort=eff,
                restricted=restricted,
                worktree=worktree,
                add_dirs=add_dirs,
                resume=resume,
                extra_args=extra_args,
            )

    if dry_run:
        preview: dict[str, Any] = {
            "dry_run": True,
            "provider": prov,
            "model": effective_model,
            "effort": eff,
            "lean": lean,
            "cwd": str(cwd),
            "attached_skills": attached_skills,
            "skill_warnings": skill_warnings,
            "cmd": cmd,
        }
        if resolved_gemini_backend:
            preview["gemini_backend"] = resolved_gemini_backend
        return 0, preview

    result = execute_subprocess(cmd, cwd, timeout=timeout, mark_as_worker=True)
    if prov == "claude":
        parsed = maybe_parse_json(result["stdout"])
    elif prov == "codex":
        parsed = parse_codex_jsonl(result["stdout"])
    elif resolved_gemini_backend == "agy":
        parsed = parse_agy_json(result["stdout"])
    else:
        parsed = maybe_parse_json(result["stdout"])

    diag = extract_run_diagnostics(
        parsed,
        provider=prov,
        model=effective_model,
        effort=eff,
        ok=result["ok"],
        stdout=result["stdout"],
        stderr=result["stderr"],
        cwd=cwd,
        timed_out=result["timed_out"],
        no_session_persistence=no_session_persistence or ephemeral,
        original_prompt=prompt,
        skills=skills,
        persist_state=True,
    )
    effective_ok = bool(diag.pop("effective_ok"))

    payload: dict[str, Any] = dict(result)
    payload["ok"] = effective_ok
    if resolved_gemini_backend:
        payload["gemini_backend"] = resolved_gemini_backend
    payload["attached_skills"] = attached_skills
    if skill_warnings:
        payload["skill_warnings"] = skill_warnings
    if parsed is not None:
        payload["parsed"] = parsed
    payload.update(diag)
    rc = 0 if effective_ok else int(result["returncode"] or 1)
    return rc, payload


def cmd_run(args: argparse.Namespace) -> int:
    validate_positive(args.timeout, "--timeout")
    validate_positive(args.max_budget_usd, "--max-budget-usd")
    cwd = resolve_dir(args.cwd)
    prompt = read_prompt(args.prompt, args.prompt_file)
    output_format = args.output_format
    if args.json and not output_format:
        output_format = "json"

    rc, payload = execute_single_run(
        provider=args.provider,
        cwd=cwd,
        prompt=prompt,
        model=args.model,
        effort=args.effort,
        skills=args.skill,
        allow_claude_only_skill=args.allow_claude_only_skill,
        lean=not args.full_context,
        include_default_guardrails=not args.no_default_guardrails,
        worktree=args.worktree,
        add_dirs=args.add_dir,
        restricted=args.restricted,
        resume=args.resume,
        timeout=args.timeout,
        dry_run=args.dry_run,
        permission_mode=args.permission_mode,
        permission_mode_explicit=args.permission_mode_explicit,
        permission_prompts=getattr(args, "permission_prompts", None),
        allowed_tools=args.allowed_tools,
        disallowed_tools=args.disallowed_tools,
        tools=args.tools,
        fallback_model=args.fallback_model,
        output_format=output_format,
        json_schema=args.json_schema,
        max_budget_usd=args.max_budget_usd,
        continue_last=args.continue_last,
        fork_session=args.fork_session,
        session_id=args.session_id,
        no_session_persistence=args.no_session_persistence,
        agent=args.agent,
        agents=args.agents,
        mcp_configs=args.mcp_config,
        strict_mcp_config=args.strict_mcp_config,
        safe_mode=args.safe_mode,
        disable_slash_commands=args.disable_slash_commands,
        setting_sources=args.setting_sources,
        exclude_dynamic_system_prompt_sections=args.exclude_dynamic_system_prompt_sections,
        bare=args.bare,
        system_prompt=args.system_prompt,
        append_system_prompt=args.append_system_prompt,
        name=args.name,
        sandbox=args.sandbox,
        approval_policy=args.approval_policy,
        ephemeral=args.ephemeral,
        skip_git_repo_check=args.skip_git_repo_check,
        output_schema=args.output_schema,
        images=args.image,
        gemini_backend=args.gemini_backend,
        allow_nested=args.allow_nested,
        extra_args=args.extra_arg,
        wrap_json=args.wrap_json,
    )

    if args.dry_run or args.wrap_json:
        print(json.dumps(payload, indent=2))
    else:
        if payload.get("stdout"):
            sys.stdout.write(str(payload["stdout"]))
            if not str(payload["stdout"]).endswith("\n"):
                sys.stdout.write("\n")
        if payload.get("stderr"):
            sys.stderr.write(str(payload["stderr"]))
            if not str(payload["stderr"]).endswith("\n"):
                sys.stderr.write("\n")
    return rc


def build_handoff_prompt(packet: dict[str, Any], extra_note: str | None = None) -> str:
    """Compose a concise, zero-waste continuation prompt from a saved Handoff Packet."""
    dirty = packet.get("dirty_files") or []
    dirty_block = "\n".join(dirty) if dirty else "(no tracked/untracked dirty files reported)"
    diff_block = (packet.get("git_diff") or "").strip() or "(no tracked diff)"
    log_tail = (packet.get("worker_log_tail") or "").strip() or "(no log tail)"
    parts = [
        "MID-TASK HANDOFF FROM ANOTHER MODEL.",
        f"Previous worker: {packet.get('source_provider')} / {packet.get('source_model')} "
        f"(effort: {packet.get('source_effort')}).",
        f"Stop reason: {packet.get('failure_reason')}.",
        "INSTRUCTIONS: Keep all valid existing edits already on disk. Do NOT redo completed work. "
        "Inspect the current files, finish only the remaining requirements, and run verification.",
        f"## Original Task\n{packet.get('original_prompt', '').strip()}",
        f"## Current Dirty Files (`git status --porcelain`)\n```\n{dirty_block}\n```",
        f"## Current Tracked Diff (`git diff HEAD`)\n```diff\n{diff_block}\n```",
        f"## Previous Worker Log Tail\n```\n{log_tail}\n```",
    ]
    if extra_note and extra_note.strip():
        parts.append(f"## Additional Orchestrator Guidance\n{extra_note.strip()}")
    return "\n\n".join(parts)


def cmd_handoff(args: argparse.Namespace) -> int:
    """Continue a mid-task stopped job on a fallback provider using its saved Handoff Packet."""
    packet_path = Path(args.handoff_file).expanduser().resolve()
    if not packet_path.is_file():
        raise FileNotFoundError(f"Handoff Packet does not exist: {packet_path}")
    packet = json.loads(packet_path.read_text(encoding="utf-8"))
    if not isinstance(packet, dict):
        raise ValueError("Handoff Packet must be a JSON object.")

    cwd = resolve_dir(args.cwd or packet.get("cwd"))
    handoff_prompt = build_handoff_prompt(packet, extra_note=args.note)
    skills = args.skill if args.skill else normalize_str_list(packet.get("skills"))

    rc, payload = execute_single_run(
        provider=args.provider,
        cwd=cwd,
        prompt=handoff_prompt,
        model=args.model,
        effort=args.effort,
        skills=skills,
        allow_claude_only_skill=args.allow_claude_only_skill,
        lean=not args.full_context,
        include_default_guardrails=not args.no_default_guardrails,
        restricted=args.restricted,
        timeout=args.timeout,
        dry_run=args.dry_run,
        permission_mode=args.permission_mode,
        permission_mode_explicit=args.permission_mode_explicit,
        allowed_tools=args.allowed_tools,
        sandbox=args.sandbox,
        approval_policy=args.approval_policy,
        skip_git_repo_check=args.skip_git_repo_check,
        gemini_backend=args.gemini_backend,
        allow_nested=args.allow_nested,
        wrap_json=True,
    )
    payload["handoff_source"] = str(packet_path)
    print(json.dumps(payload, indent=2))
    return rc


def cmd_resume(args: argparse.Namespace) -> int:
    prov = validate_provider(args.provider)
    args.resume = args.session
    args.continue_last = False
    args.session_id = None
    if args.bg:
        if prov != "claude":
            raise ValueError("Detached `--bg` resume is only supported for provider 'claude'.")
        return cmd_bg(args)
    return cmd_run(args)


def cmd_unblock(args: argparse.Namespace) -> int:
    """Resume a blocked Claude session with user-approved tools or permissions."""
    args.provider = "claude"
    args.resume = args.session
    args.continue_last = False
    args.session_id = None
    if not args.prompt and not args.prompt_file:
        args.prompt = DEFAULT_UNBLOCK_PROMPT
    if args.bg:
        return cmd_bg(args)
    if not args.output_format and not args.json:
        args.json = True
    return cmd_run(args)


def parse_bg_session_id(output: str) -> str | None:
    text = output.strip()
    if not text:
        return None
    if re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F-]{27})?", text):
        return text
    patterns = [
        r"\b([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})\b",
        r"(?:id|session)\s*[:=#]?\s*([0-9a-fA-F]{8})\b",
        r"\b([0-9a-fA-F]{8})\b",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return match.group(1)
    return None


def cmd_bg(args: argparse.Namespace) -> int:
    """Launch a detached Claude background session (`claude --bg`)."""
    enforce_not_nested_worker(allow_nested=getattr(args, "allow_nested", False))
    validate_positive(args.timeout, "--timeout")
    effort = validate_effort(args.effort)
    claude_bin = resolve_claude_bin()
    cwd = resolve_dir(args.cwd)
    prompt = read_prompt(args.prompt, args.prompt_file) if (args.prompt or args.prompt_file) else None
    if prompt is None and not args.resume:
        raise ValueError("Provide --prompt / --prompt-file, or pass --resume <session-id>.")

    skill_block, attached_skills, skill_warnings = resolve_skills_for_injection(
        args.skill,
        provider="claude",
        allow_claude_only=args.allow_claude_only_skill,
    )
    final_prompt = (
        build_effective_prompt(
            prompt, provider="claude", skill_block=skill_block, include_default_guardrails=False
        )
        if prompt is not None
        else None
    )

    cmd = build_claude_command(
        claude_bin=claude_bin,
        mode="bg",
        prompt=final_prompt,
        permission_mode=None if (args.restricted and not args.permission_mode_explicit) else args.permission_mode,
        restricted=args.restricted,
        add_dirs=args.add_dir,
        allowed_tools=args.allowed_tools,
        disallowed_tools=args.disallowed_tools,
        tools=args.tools,
        model=args.model or DEFAULT_MODEL_BY_PROVIDER["claude"],
        fallback_model=args.fallback_model,
        effort=effort,
        worktree=args.worktree,
        resume=args.resume,
        fork_session=args.fork_session,
        session_id=args.session_id,
        agent=args.agent,
        agents=args.agents,
        mcp_configs=args.mcp_config,
        strict_mcp_config=args.strict_mcp_config,
        lean=not args.full_context,
        safe_mode=args.safe_mode,
        disable_slash_commands=args.disable_slash_commands,
        setting_sources=args.setting_sources,
        exclude_dynamic_system_prompt_sections=args.exclude_dynamic_system_prompt_sections,
        bare=args.bare,
        system_prompt=args.system_prompt,
        append_system_prompt=args.append_system_prompt,
        include_default_guardrails=not args.no_default_guardrails,
        name=args.name,
        extra_args=args.extra_arg,
    )

    if args.dry_run:
        print(
            json.dumps(
                {
                    "dry_run": True,
                    "provider": "claude",
                    "effort": effort,
                    "cwd": str(cwd),
                    "attached_skills": attached_skills,
                    "skill_warnings": skill_warnings,
                    "cmd": cmd,
                },
                indent=2,
            )
        )
        return 0

    result = execute_subprocess(cmd, cwd, timeout=args.timeout)
    session_id = parse_bg_session_id(result["stdout"]) or parse_bg_session_id(result["stderr"])
    rate_info = detect_rate_limit(ok=result["ok"], stdout=result["stdout"], stderr=result["stderr"])
    auth_info = detect_auth_error(ok=result["ok"], stdout=result["stdout"], stderr=result["stderr"])
    effective_ok = bool(result["ok"] and not rate_info["rate_limited"] and not auth_info["auth_error"])
    if rate_info["rate_limited"]:
        reset_at, reset_min = parse_reset_time(
            (rate_info.get("rate_limit_reason") or "") + "\n" + result["stderr"]
        )
        record_cooldown(
            "claude",
            reason=rate_info.get("rate_limit_reason"),
            reset_at=reset_at,
            reset_in_minutes=reset_min,
        )
    payload = {
        "ok": effective_ok,
        "provider": "claude",
        "returncode": result["returncode"],
        "session_id": session_id,
        "name": args.name,
        "cwd": str(cwd),
        "stdout": result["stdout"].strip(),
        "stderr": result["stderr"].strip(),
        "failure_stage": None if effective_ok else "before_start",
        **rate_info,
        **auth_info,
    }
    print(json.dumps(payload, indent=2))
    return 0 if effective_ok else int(result["returncode"] or 1)


def load_jobs_spec(args: argparse.Namespace) -> list[dict[str, Any]]:
    if bool(args.jobs_file) == bool(args.jobs_json):
        raise ValueError("Provide exactly one of --jobs-file or --jobs-json.")
    if args.jobs_file:
        path = Path(args.jobs_file).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Jobs file does not exist: {path}")
        raw = path.read_text(encoding="utf-8")
    else:
        raw = args.jobs_json

    data = json.loads(raw)
    if not isinstance(data, list) or not data:
        raise ValueError("Jobs specification must be a non-empty JSON array.")
    for idx, item in enumerate(data):
        if not isinstance(item, dict):
            raise ValueError(f"Job at index {idx} must be a JSON object.")
        if not item.get("prompt") and not item.get("prompt_file") and not item.get("resume"):
            raise ValueError(
                f"Job at index {idx} must include 'prompt', 'prompt_file', or 'resume'."
            )
    return data


def cmd_parallel(args: argparse.Namespace) -> int:
    """Execute mixed Claude, Codex, and outside-Antigravity Gemini jobs concurrently."""
    enforce_not_nested_worker(allow_nested=args.allow_nested)
    validate_positive(args.max_workers, "--max-workers")
    validate_positive(args.timeout, "--timeout")
    default_effort = validate_effort(args.effort)
    specs = load_jobs_spec(args)

    plans: list[dict[str, Any]] = []
    for idx, spec in enumerate(specs):
        prov = validate_provider(str(spec.get("provider") or args.provider))
        eff = validate_effort(spec.get("effort") or default_effort)
        cwd = resolve_dir(spec.get("cwd") or args.default_cwd)
        prompt = read_prompt(spec.get("prompt"), spec.get("prompt_file"))
        skills = normalize_str_list(spec.get("skills") or spec.get("skill"))
        lean = not bool(spec.get("full_context")) if "full_context" in spec else (not args.full_context)
        plans.append(
            {
                "index": idx,
                "name": str(spec.get("name") or f"{prov}-job-{idx + 1}"),
                "provider": prov,
                "model": spec.get("model") or args.model or DEFAULT_MODEL_BY_PROVIDER[prov],
                "effort": eff,
                "cwd": cwd,
                "prompt": prompt,
                "skills": skills,
                "allow_claude_only_skill": bool(spec.get("allow_claude_only_skill", False)),
                "lean": lean,
                "worktree": spec.get("worktree"),
                "add_dirs": normalize_str_list(spec.get("add_dirs")),
                "restricted": bool(spec.get("restricted", False)),
                "resume": spec.get("resume"),
                "timeout": spec.get("timeout", args.timeout),
                "permission_mode": spec.get("permission_mode") or args.permission_mode,
                "permission_mode_explicit": "permission_mode" in spec,
                "allowed_tools": normalize_str_list(spec.get("allowed_tools")),
                "disallowed_tools": normalize_str_list(spec.get("disallowed_tools")),
                "tools": spec.get("tools"),
                "max_budget_usd": spec.get("max_budget_usd"),
                "sandbox": spec.get("sandbox") or DEFAULT_CODEX_SANDBOX,
                "approval_policy": spec.get("approval_policy"),
                "skip_git_repo_check": bool(spec.get("skip_git_repo_check", False)),
                "gemini_backend": str(spec.get("gemini_backend") or args.gemini_backend),
                "extra_args": normalize_str_list(spec.get("extra_args")),
                "include_default_guardrails": bool(
                    spec.get("include_default_guardrails", not args.no_default_guardrails)
                ),
            }
        )

    if args.dry_run:
        previews = []
        for plan in plans:
            _, preview = execute_single_run(
                provider=plan["provider"],
                cwd=plan["cwd"],
                prompt=plan["prompt"],
                model=plan["model"],
                effort=plan["effort"],
                skills=plan["skills"],
                allow_claude_only_skill=plan["allow_claude_only_skill"],
                lean=plan["lean"],
                include_default_guardrails=plan["include_default_guardrails"],
                worktree=plan["worktree"],
                add_dirs=plan["add_dirs"],
                restricted=plan["restricted"],
                resume=plan["resume"],
                permission_mode=plan["permission_mode"],
                permission_mode_explicit=plan["permission_mode_explicit"],
                allowed_tools=plan["allowed_tools"],
                disallowed_tools=plan["disallowed_tools"],
                tools=plan["tools"],
                max_budget_usd=plan["max_budget_usd"],
                sandbox=plan["sandbox"],
                approval_policy=plan["approval_policy"],
                skip_git_repo_check=plan["skip_git_repo_check"],
                gemini_backend=plan["gemini_backend"],
                allow_nested=args.allow_nested,
                extra_args=plan["extra_args"],
                dry_run=True,
            )
            preview["index"] = plan["index"]
            preview["name"] = plan["name"]
            previews.append(preview)
        print(json.dumps({"dry_run": True, "jobs": previews}, indent=2))
        return 0

    out_dir: Path | None = None
    if args.out_dir:
        out_dir = Path(args.out_dir).expanduser().resolve()
        out_dir.mkdir(parents=True, exist_ok=True)

    # Per-provider circuit breakers: a Claude rate limit pauses only queued Claude jobs!
    breakers: dict[str, threading.Event] = {p: threading.Event() for p in VALID_PROVIDERS}
    breaker_lock = threading.Lock()
    breaker_info: dict[str, dict[str, Any]] = {}

    def trip_breaker(prov: str, kind: str, reason: str | None) -> None:
        with breaker_lock:
            if prov not in breaker_info:
                breaker_info[prov] = {"kind": kind, "reason": reason}
            breakers[prov].set()

    def run_one(plan: dict[str, Any]) -> dict[str, Any]:
        prov = plan["provider"]
        if breakers[prov].is_set():
            with breaker_lock:
                info = breaker_info.get(prov, {"kind": "rate_limited", "reason": None})
            return {
                "index": plan["index"],
                "name": plan["name"],
                "provider": prov,
                "model": plan["model"],
                "effort": plan["effort"],
                "cwd": str(plan["cwd"]),
                "ok": False,
                "returncode": None,
                "timed_out": False,
                "duration_sec": 0.0,
                "skipped": True,
                "skip_reason": f"Aborted before launch because an earlier {prov} job hit {info['kind']}.",
                "session_id": None,
                "resumable": False,
                "blocked": False,
                "permission_denials": [],
                "budget_exceeded": False,
                "total_cost_usd": None,
                "num_turns": None,
                "models_used": [],
                "usage": None,
                "dirty_files": None,
                "partial_work": False,
                "failure_stage": "before_start",
                "rate_limited": info["kind"] == "rate_limited",
                "rate_limit_reason": info["reason"] if info["kind"] == "rate_limited" else None,
                "auth_error": info["kind"] == "auth_error",
                "auth_error_reason": info["reason"] if info["kind"] == "auth_error" else None,
                "recommended_action": "fallback_now" if info["kind"] == "rate_limited" else None,
                "handoff_file": None,
            }

        _, entry = execute_single_run(
            provider=prov,
            cwd=plan["cwd"],
            prompt=plan["prompt"],
            model=plan["model"],
            effort=plan["effort"],
            skills=plan["skills"],
            allow_claude_only_skill=plan["allow_claude_only_skill"],
            lean=plan["lean"],
            include_default_guardrails=plan["include_default_guardrails"],
            worktree=plan["worktree"],
            add_dirs=plan["add_dirs"],
            restricted=plan["restricted"],
            resume=plan["resume"],
            timeout=plan["timeout"],
            permission_mode=plan["permission_mode"],
            permission_mode_explicit=plan["permission_mode_explicit"],
            allowed_tools=plan["allowed_tools"],
            disallowed_tools=plan["disallowed_tools"],
            tools=plan["tools"],
            max_budget_usd=plan["max_budget_usd"],
            sandbox=plan["sandbox"],
            approval_policy=plan["approval_policy"],
            skip_git_repo_check=plan["skip_git_repo_check"],
            gemini_backend=plan["gemini_backend"],
            allow_nested=args.allow_nested,
            extra_args=plan["extra_args"],
            dry_run=False,
        )
        entry["index"] = plan["index"]
        entry["name"] = plan["name"]
        entry["skipped"] = False

        if entry.get("rate_limited"):
            trip_breaker(prov, "rate_limited", entry.get("rate_limit_reason"))
        elif entry.get("auth_error"):
            trip_breaker(prov, "auth_error", entry.get("auth_error_reason"))

        if out_dir is not None:
            prefix = f"{plan['index'] + 1:02d}_{slugify(plan['name'])}"
            stdout_path = out_dir / f"{prefix}.stdout.txt"
            stderr_path = out_dir / f"{prefix}.stderr.txt"
            meta_path = out_dir / f"{prefix}.meta.json"
            stdout_path.write_text(str(entry.get("stdout") or ""), encoding="utf-8")
            stderr_path.write_text(str(entry.get("stderr") or ""), encoding="utf-8")
            meta_path.write_text(json.dumps(entry, indent=2), encoding="utf-8")
            entry["stdout_file"] = str(stdout_path)
            entry["stderr_file"] = str(stderr_path)
        return entry

    max_workers = max(1, min(args.max_workers, len(plans)))
    results: list[dict[str, Any]] = []
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {executor.submit(run_one, plan): plan for plan in plans}
        for future in as_completed(futures):
            plan = futures[future]
            try:
                results.append(future.result())
            except Exception as exc:  # pragma: no cover
                results.append(
                    {
                        "index": plan["index"],
                        "name": plan["name"],
                        "provider": plan["provider"],
                        "cwd": str(plan["cwd"]),
                        "ok": False,
                        "returncode": 1,
                        "skipped": False,
                        "stderr": f"Worker error: {exc}",
                        "rate_limited": False,
                        "auth_error": False,
                        "blocked": False,
                    }
                )

    results.sort(key=lambda item: item["index"])
    succeeded = sum(1 for r in results if r.get("ok"))
    failed = len(results) - succeeded

    def _agg_usage(items: list[dict[str, Any]]) -> dict[str, int] | None:
        usages = [r["usage"] for r in items if isinstance(r.get("usage"), dict)]
        if not usages:
            return None
        keys = (
            "input_tokens",
            "cache_creation_input_tokens",
            "cache_read_input_tokens",
            "total_input_tokens",
            "output_tokens",
            "thinking_tokens",
        )
        return {k: sum(int(u.get(k, 0)) for u in usages) for k in keys}

    by_provider: dict[str, dict[str, Any]] = {}
    for prov in VALID_PROVIDERS:
        group = [r for r in results if r.get("provider") == prov]
        if not group:
            continue
        by_provider[prov] = {
            "total": len(group),
            "succeeded": sum(1 for r in group if r.get("ok")),
            "failed": sum(1 for r in group if not r.get("ok")),
            "skipped": sum(1 for r in group if r.get("skipped")),
            "circuit_broken": breakers[prov].is_set(),
            "usage_totals": _agg_usage(group),
        }

    costs = [
        r["total_cost_usd"]
        for r in results
        if isinstance(r.get("total_cost_usd"), (int, float))
        and not isinstance(r.get("total_cost_usd"), bool)
    ]
    summary = {
        "total": len(results),
        "succeeded": succeeded,
        "failed": failed,
        "by_provider": by_provider,
        "blocked_jobs": [
            {
                "index": r["index"],
                "name": r["name"],
                "provider": r.get("provider"),
                "session_id": r.get("session_id"),
                "permission_denials": r.get("permission_denials", []),
            }
            for r in results
            if r.get("blocked")
        ],
        "rate_limited_jobs": [
            {
                "index": r["index"],
                "name": r["name"],
                "provider": r.get("provider"),
                "model": r.get("model"),
                "session_id": r.get("session_id"),
                "skipped": bool(r.get("skipped", False)),
                "failure_stage": r.get("failure_stage"),
                "partial_work": bool(r.get("partial_work", False)),
                "reset_in_minutes": r.get("reset_in_minutes"),
                "recommended_action": r.get("recommended_action"),
                "handoff_file": r.get("handoff_file"),
                "rate_limit_reason": r.get("rate_limit_reason"),
            }
            for r in results
            if r.get("rate_limited")
        ],
        "auth_error_jobs": [
            {
                "index": r["index"],
                "name": r["name"],
                "provider": r.get("provider"),
                "skipped": bool(r.get("skipped", False)),
                "auth_error_reason": r.get("auth_error_reason"),
            }
            for r in results
            if r.get("auth_error")
        ],
        "total_cost_usd": round(sum(costs), 6) if costs else None,
        "usage_totals": _agg_usage(results),
        "duration_sec": round(time.monotonic() - started, 3),
        "jobs": results,
    }
    print(json.dumps(summary, indent=2))
    return 0 if failed == 0 else 1


def _probe_outside_antigravity_gemini(cooldowns: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Inspect outside-Antigravity Gemini CLI backends (agy + API-key gemini-cli)."""
    agy_bin: str | None = None
    try:
        agy_bin = resolve_agy_bin()
    except FileNotFoundError:
        pass
    gemini_bin: str | None = None
    try:
        gemini_bin = resolve_gemini_bin()
    except FileNotFoundError:
        pass
    api_key_ready = has_gemini_api_key_auth()
    agy_cooled = ("gemini" in cooldowns) or ("agy" in cooldowns)

    preferred_backend: str | None = None
    ready = False
    reason: str | None = None
    if agy_bin and not agy_cooled:
        preferred_backend = "agy"
        ready = True
    elif gemini_bin and api_key_ready:
        preferred_backend = "gemini-cli"
        ready = True
    elif agy_bin and agy_cooled:
        reason = "Antigravity CLI (`agy`) is on cooldown and GEMINI_API_KEY is unset."
    else:
        reason = (
            "Neither `agy` nor API-key-authenticated `gemini` CLI is available "
            "(personal Google OAuth on gemini-cli is unsupported for individuals)."
        )

    return {
        "ready": ready,
        "preferred_backend": preferred_backend,
        "agy_bin": agy_bin,
        "agy_on_cooldown": agy_cooled,
        "gemini_bin": gemini_bin,
        "api_key_configured": api_key_ready,
        "reason": reason,
    }


def cmd_route(args: argparse.Namespace) -> int:
    """Offline smart routing recommender respecting live models, environment, and cooldowns."""
    task_type = args.task_type
    route_def = TASK_ROUTES[task_type]
    effort = route_def["effort"]
    if args.complexity == "complex" and effort == "medium":
        effort = "high"
    elif args.complexity == "extreme":
        effort = "xhigh"

    chain = list(route_def["chain"])
    if task_type == "review" and args.author_provider:
        author = args.author_provider.strip().lower()
        other = [m for m in chain if MODEL_CATALOG[m]["provider"] != author]
        same = [m for m in chain if MODEL_CATALOG[m]["provider"] == author]
        chain = other + same

    cooldowns = load_active_cooldowns()
    codex_cache = read_codex_models_cache()
    codex_available = set(codex_cache.get("all_models") or [])
    outside_agy = bool(args.outside_antigravity)
    gemini_cli_status = _probe_outside_antigravity_gemini(cooldowns) if outside_agy else None

    evaluated: list[dict[str, Any]] = []
    selected: dict[str, Any] | None = None
    for slug in chain:
        info = MODEL_CATALOG[slug]
        prov = info["provider"]
        cooldown = cooldowns.get(prov)
        available = True
        unavailable_reason: str | None = None
        execution = info["execution"]
        gemini_backend: str | None = None

        if prov == "gemini" and outside_agy:
            execution = "cli"
            assert gemini_cli_status is not None
            if gemini_cli_status["ready"]:
                gemini_backend = gemini_cli_status["preferred_backend"]
            else:
                available = False
                unavailable_reason = gemini_cli_status["reason"]
        elif cooldown is not None:
            available = False
            rem = cooldown.get("reset_in_minutes")
            unavailable_reason = (
                f"Provider '{prov}' is on cooldown (resets in {rem} min)."
                if rem is not None
                else f"Provider '{prov}' is on cooldown."
            )
        elif prov == "codex" and codex_cache.get("exists") and codex_available and slug not in codex_available:
            available = False
            unavailable_reason = (
                f"Model '{slug}' is not listed in local ~/.codex/models_cache.json."
            )

        item: dict[str, Any] = {
            "model": slug,
            "display_name": info["display_name"],
            "provider": prov,
            "execution": execution,
            "antigravity_tier": None if outside_agy else info.get("antigravity_tier"),
            "effort": effort,
            "available": available,
            "unavailable_reason": unavailable_reason,
            "input_per_1m": info.get("input_per_1m"),
            "output_per_1m": info.get("output_per_1m"),
        }
        if gemini_backend:
            item["gemini_backend"] = gemini_backend
        evaluated.append(item)
        if available and selected is None:
            selected = item

    report = {
        "task_type": task_type,
        "complexity": args.complexity,
        "environment": "outside_antigravity" if outside_agy else "antigravity",
        "reason": route_def["reason"],
        "selected": selected,
        "fallback_chain": evaluated,
        "active_cooldowns": cooldowns,
    }
    print(json.dumps(report, indent=2))
    return 0 if selected is not None else 1


def cmd_preflight(args: argparse.Namespace) -> int:
    """Zero-token health check for Claude CLI, Codex CLI, local models, and cooldowns."""
    claude_report: dict[str, Any] = {
        "ready": False,
        "bin": None,
        "version": None,
        "logged_in": False,
        "subscription_type": None,
        "errors": [],
    }
    try:
        cbin = resolve_claude_bin()
        claude_report["bin"] = cbin
        ver = execute_subprocess([cbin, "--version"], Path.cwd(), timeout=10)
        if ver["ok"]:
            claude_report["version"] = ver["stdout"].strip()
        auth = execute_subprocess([cbin, "auth", "status", "--json"], Path.cwd(), timeout=10)
        parsed = maybe_parse_json(auth["stdout"])
        if isinstance(parsed, dict):
            claude_report["logged_in"] = bool(parsed.get("loggedIn"))
            claude_report["subscription_type"] = parsed.get("subscriptionType")
            claude_report["auth_method"] = parsed.get("authMethod")
        if not claude_report["logged_in"]:
            claude_report["errors"].append("Claude CLI is not logged in. Run `claude auth login`.")
    except FileNotFoundError as exc:
        claude_report["errors"].append(str(exc))
    claude_report["ready"] = bool(claude_report["bin"] and claude_report["logged_in"])

    codex_report: dict[str, Any] = {
        "ready": False,
        "bin": None,
        "version": None,
        "logged_in": False,
        "login_status": None,
        "visible_models": [],
        "models_cache_fetched_at": None,
        "errors": [],
    }
    try:
        xbin = resolve_codex_bin()
        codex_report["bin"] = xbin
        ver = execute_subprocess([xbin, "--version"], Path.cwd(), timeout=10)
        if ver["ok"]:
            codex_report["version"] = ver["stdout"].strip()
        login = execute_subprocess([xbin, "login", "status"], Path.cwd(), timeout=10)
        status_text = (login["stdout"] + " " + login["stderr"]).strip()
        codex_report["login_status"] = status_text
        codex_report["logged_in"] = login["ok"] and ("logged in" in status_text.lower())
        if not codex_report["logged_in"]:
            codex_report["errors"].append("Codex CLI is not logged in. Run `codex login`.")
        cache = read_codex_models_cache()
        codex_report["visible_models"] = cache.get("visible_models", [])
        codex_report["models_cache_fetched_at"] = cache.get("fetched_at")
    except FileNotFoundError as exc:
        codex_report["errors"].append(str(exc))
    codex_report["ready"] = bool(codex_report["bin"] and codex_report["logged_in"])

    cwd_report: dict[str, Any] | None = None
    cwd_ok = True
    if args.cwd:
        try:
            resolved = resolve_dir(args.cwd)
            dirty = inspect_git_dirty_files(resolved)
            cwd_report = {
                "cwd": str(resolved),
                "is_git_repo": dirty is not None,
                "dirty_file_count": len(dirty) if dirty is not None else None,
            }
        except (FileNotFoundError, NotADirectoryError) as exc:
            cwd_ok = False
            cwd_report = {"error": str(exc)}

    cooldowns = load_active_cooldowns()
    gemini_outside = _probe_outside_antigravity_gemini(cooldowns)
    report = {
        "ready": bool(
            (claude_report["ready"] or codex_report["ready"] or gemini_outside["ready"]) and cwd_ok
        ),
        "gemini": {
            "in_antigravity": {
                "execution": "native_antigravity",
                "models": ["gemini-4-hydrogen", "gemini-4-neon", "gemini-4-carbon"],
            },
            "outside_antigravity": gemini_outside,
        },
        "claude": claude_report,
        "codex": codex_report,
        "active_cooldowns": cooldowns,
        "cwd": cwd_report,
    }
    print(json.dumps(report, indent=2))
    return 0 if report["ready"] else 1


def cmd_skills(args: argparse.Namespace) -> int:
    if args.skills_action == "list":
        items = discover_skills(include_marketplaces=args.include_marketplaces)
        if args.compatibility:
            items = [s for s in items if s["compatibility"] == args.compatibility]
        print(json.dumps({"count": len(items), "skills": items}, indent=2))
        return 0
    if args.skills_action == "search":
        q = args.query.strip().lower()
        items = discover_skills(include_marketplaces=args.include_marketplaces)
        matches = [
            s
            for s in items
            if q in s["name"].lower()
            or q in s["dir_name"].lower()
            or q in s["description"].lower()
        ]
        print(json.dumps({"query": args.query, "count": len(matches), "skills": matches[: args.limit]}, indent=2))
        return 0
    raise ValueError(f"Unknown skills action: {args.skills_action}")


def cmd_cooldowns(args: argparse.Namespace) -> int:
    if args.cooldowns_action == "list":
        print(json.dumps({"active_cooldowns": load_active_cooldowns()}, indent=2))
        return 0
    if args.cooldowns_action == "clear":
        prov = validate_provider(args.provider) if args.provider else None
        print(json.dumps(clear_cooldowns(prov), indent=2))
        return 0
    raise ValueError(f"Unknown cooldowns action: {args.cooldowns_action}")


# ---------------------------------------------------------------------------
# Claude background session lifecycle helpers (kept for parity)
# ---------------------------------------------------------------------------


def fetch_agents_list(
    claude_bin: str, *, include_all: bool = True, cwd_filter: str | None = None
) -> list[dict[str, Any]]:
    cmd = [claude_bin, "agents", "--json"]
    if include_all:
        cmd.append("--all")
    if cwd_filter:
        cmd.extend(["--cwd", str(resolve_dir(cwd_filter))])
    res = execute_subprocess(cmd, Path.cwd())
    if not res["ok"]:
        raise RuntimeError(f"`claude agents` failed ({res['returncode']}): {res['stderr'].strip()}")
    data = maybe_parse_json(res["stdout"])
    if not isinstance(data, list):
        raise RuntimeError(f"Unexpected `claude agents --json` output: {res['stdout'][:300]}")
    return data


def cmd_list(args: argparse.Namespace) -> int:
    claude_bin = resolve_claude_bin()
    sessions = fetch_agents_list(claude_bin, include_all=not args.active_only, cwd_filter=args.cwd)
    if args.kind:
        sessions = [s for s in sessions if s.get("kind") == args.kind]
    if args.state:
        sessions = [s for s in sessions if (s.get("state") or s.get("status")) == args.state]
    if args.format == "table":
        if not sessions:
            print("No matching Claude sessions.")
            return 0
        header = f"{'ID':10}  {'KIND':11}  {'STATE':10}  {'NAME':30}  CWD"
        print(header)
        print("-" * len(header))
        for s in sessions:
            print(
                f"{str(s.get('id') or '-')[:10]:10}  "
                f"{str(s.get('kind') or '-')[:11]:11}  "
                f"{str(s.get('state') or s.get('status') or '-')[:10]:10}  "
                f"{str(s.get('name') or '-')[:30]:30}  "
                f"{str(s.get('cwd') or '-')}"
            )
    else:
        print(json.dumps(sessions, indent=2))
    return 0


def read_session_logs(claude_bin: str, target: str, tail: int | None = None) -> dict[str, Any]:
    res = execute_subprocess([claude_bin, "logs", target], Path.cwd())
    text = res["stdout"]
    if tail is not None and tail > 0 and text:
        text = "\n".join(text.splitlines()[-tail:])
    return {
        "ok": res["ok"],
        "returncode": res["returncode"],
        "target": target,
        "logs": text,
        "stderr": res["stderr"].strip(),
    }


def cmd_logs(args: argparse.Namespace) -> int:
    claude_bin = resolve_claude_bin()
    res = read_session_logs(claude_bin, args.target, tail=args.tail)
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        if res["logs"]:
            print(res["logs"])
        if res["stderr"]:
            print(res["stderr"], file=sys.stderr)
    return 0 if res["ok"] else int(res["returncode"] or 1)


def cmd_wait(args: argparse.Namespace) -> int:
    validate_positive(args.interval, "--interval")
    validate_positive(args.timeout, "--timeout")
    claude_bin = resolve_claude_bin()
    watched = list(args.ids)
    deadline = time.monotonic() + args.timeout
    final_states: dict[str, dict[str, Any]] = {}
    early_exit_reason: str | None = None
    consecutive_errors = 0

    while True:
        try:
            sessions = fetch_agents_list(claude_bin, include_all=True)
            consecutive_errors = 0
        except RuntimeError:
            consecutive_errors += 1
            if consecutive_errors >= 3 or time.monotonic() >= deadline:
                raise
            time.sleep(min(args.interval, 1))
            continue

        by_id: dict[str, dict[str, Any]] = {}
        for s in sessions:
            if s.get("id"):
                by_id[str(s["id"])] = s
            if s.get("sessionId"):
                by_id[str(s["sessionId"])] = s

        still_running: list[str] = []
        any_blocked = False
        for sid in watched:
            match = by_id.get(sid)
            if not match:
                final_states[sid] = {"id": sid, "state": "not_found"}
                continue
            state = str(match.get("state") or match.get("status") or "unknown").lower()
            final_states[sid] = {
                "id": match.get("id", sid),
                "sessionId": match.get("sessionId"),
                "name": match.get("name"),
                "cwd": match.get("cwd"),
                "state": state,
            }
            if state == "blocked":
                any_blocked = True
            if state in ACTIVE_BG_STATES:
                still_running.append(sid)

        if any_blocked:
            timed_out = False
            early_exit_reason = "blocked"
            break
        if not still_running:
            timed_out = False
            break
        if time.monotonic() >= deadline:
            timed_out = True
            break
        time.sleep(args.interval)

    for sid, info in final_states.items():
        logs_text = ""
        state = info.get("state")
        if state != "not_found":
            log_res = read_session_logs(
                claude_bin, str(info.get("id", sid)), tail=args.tail if args.tail > 0 else 40
            )
            logs_text = log_res["logs"]
            if args.tail > 0:
                info["logs_tail"] = logs_text
        is_clean_done = state in {"completed", "succeeded", "done"}
        scan_logs = "" if is_clean_done else logs_text
        info.update(detect_rate_limit(ok=is_clean_done, logs=scan_logs))
        info.update(detect_auth_error(ok=is_clean_done, logs=scan_logs))
        session_cwd = info.get("cwd")
        if isinstance(session_cwd, str) and session_cwd.strip() and not is_clean_done:
            dirty = inspect_git_dirty_files(Path(session_cwd))
            info["dirty_files"] = dirty
            info["partial_work"] = bool(dirty)
            if info.get("rate_limited"):
                reset_at, reset_min = parse_reset_time(logs_text)
                info["reset_at"] = reset_at
                info["reset_in_minutes"] = reset_min
                info["recommended_action"] = recommend_limit_action(
                    failure_stage="mid_task" if dirty else "before_start",
                    reset_in_minutes=reset_min,
                )

    ordered = [final_states[sid] for sid in watched]
    output = {
        "timed_out": timed_out,
        "early_exit_reason": early_exit_reason,
        "has_blocked": any(s.get("state") == "blocked" for s in ordered),
        "has_rate_limited": any(s.get("rate_limited") for s in ordered),
        "has_auth_error": any(s.get("auth_error") for s in ordered),
        "sessions": ordered,
    }
    print(json.dumps(output, indent=2))
    return 124 if timed_out else 0


def cmd_stop(args: argparse.Namespace) -> int:
    claude_bin = resolve_claude_bin()
    results = []
    failed = 0
    for sid in args.ids:
        res = execute_subprocess([claude_bin, "stop", sid], Path.cwd())
        if not res["ok"]:
            failed += 1
        results.append(
            {
                "id": sid,
                "ok": res["ok"],
                "returncode": res["returncode"],
                "stdout": res["stdout"].strip(),
                "stderr": res["stderr"].strip(),
            }
        )
    print(json.dumps({"results": results}, indent=2))
    return 0 if failed == 0 else 1


def cmd_rm(args: argparse.Namespace) -> int:
    claude_bin = resolve_claude_bin()
    cmd = [claude_bin, "rm", args.id]
    if args.discard_unpushed:
        cmd.extend(["--discard-unpushed", args.discard_unpushed])
    if args.force_remove_worktree:
        cmd.extend(["--force-remove-worktree", args.force_remove_worktree])
    if args.dry_run:
        print(json.dumps({"dry_run": True, "cmd": cmd}, indent=2))
        return 0
    res = execute_subprocess(cmd, Path.cwd())
    print(
        json.dumps(
            {
                "id": args.id,
                "ok": res["ok"],
                "returncode": res["returncode"],
                "stdout": res["stdout"].strip(),
                "stderr": res["stderr"].strip(),
            },
            indent=2,
        )
    )
    return 0 if res["ok"] else int(res["returncode"] or 1)


def cmd_review(args: argparse.Namespace) -> int:
    validate_positive(args.timeout, "--timeout")
    cwd = resolve_dir(args.cwd)
    prov = validate_provider(args.provider)
    if prov == "claude":
        claude_bin = resolve_claude_bin()
        cmd = [claude_bin, "ultrareview"]
        if args.target:
            cmd.append(args.target)
    else:
        codex_bin = resolve_codex_bin()
        eff = validate_effort(args.effort or "high")
        cmd = [
            codex_bin,
            "exec",
            "review",
            "-m",
            args.model or "gpt-6.3-astra",
            "-c",
            f'model_reasoning_effort="{eff}"',
            "--ignore-user-config",
            "--disable",
            "plugins",
            "--disable",
            "apps",
            "--json",
        ]
        if args.target:
            cmd.extend(["--base", args.target])
    if args.dry_run:
        print(json.dumps({"dry_run": True, "provider": prov, "cwd": str(cwd), "cmd": cmd}, indent=2))
        return 0
    res = execute_subprocess(cmd, cwd, timeout=args.timeout)
    if res["stdout"]:
        sys.stdout.write(res["stdout"])
        if not res["stdout"].endswith("\n"):
            sys.stdout.write("\n")
    if res["stderr"]:
        sys.stderr.write(res["stderr"])
        if not res["stderr"].endswith("\n"):
            sys.stderr.write("\n")
    return 0 if res["ok"] else int(res["returncode"] or 1)


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------


class TrackPermissionModeAction(argparse.Action):
    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        setattr(namespace, self.dest, values)
        setattr(namespace, "permission_mode_explicit", True)


def add_common_execution_args(parser: argparse.ArgumentParser, *, include_provider: bool = True) -> None:
    if include_provider:
        parser.add_argument(
            "--provider",
            choices=VALID_PROVIDERS,
            required=True,
            help="CLI provider to execute: claude or codex (Gemini runs natively in Antigravity).",
        )
    parser.add_argument("--cwd", help="Working directory (default: current directory).")
    parser.add_argument("--add-dir", action="append", default=[], help="Extra accessible directory (repeatable).")
    parser.add_argument("--prompt", help="Prompt text, or '-' for stdin.")
    parser.add_argument("--prompt-file", help="File containing the prompt text.")
    parser.add_argument("--model", help="Exact model ID (e.g. claude-sonnet-5-5, gpt-6.2-sol, gpt-6.3-astra).")
    parser.add_argument(
        "--effort",
        default=DEFAULT_EFFORT,
        help="Reasoning effort (medium, high, xhigh, max). 'low' is rejected.",
    )
    parser.add_argument(
        "--skill",
        action="append",
        default=[],
        help="On-demand shared skill name to inject into this run (repeatable).",
    )
    parser.add_argument(
        "--allow-claude-only-skill",
        action="store_true",
        help="Allow injecting a claude-only skill into a non-Claude provider.",
    )
    parser.add_argument(
        "-w",
        "--worktree",
        nargs="?",
        const="__AUTO__",
        default=None,
        help="Run inside an isolated git worktree (optional name for Claude; managed flag for Codex).",
    )
    parser.add_argument("--restricted", action="store_true", help="Read-only restricted execution.")
    parser.add_argument(
        "--full-context",
        action="store_true",
        help="Disable default lean mode and load global MCP servers/plugins/skills.",
    )
    parser.add_argument("--no-default-guardrails", action="store_true", help="Skip default safety guardrails.")
    parser.add_argument("--extra-arg", action="append", default=[], help="Extra raw CLI argument (repeatable).")
    parser.add_argument("--timeout", type=int, help="Hard timeout in seconds.")
    parser.add_argument("--dry-run", action="store_true", help="Print resolved command without running.")

    # Claude-specific options
    parser.add_argument(
        "--permission-mode",
        choices=VALID_CLAUDE_PERMISSION_MODES,
        default=DEFAULT_CLAUDE_PERMISSION_MODE,
        action=TrackPermissionModeAction,
        help=f"Claude permission mode (default: {DEFAULT_CLAUDE_PERMISSION_MODE}).",
    )
    parser.set_defaults(permission_mode_explicit=False)
    parser.add_argument("--permission-prompts", choices=VALID_CLAUDE_PERMISSION_PROMPTS)
    parser.add_argument("--allowed-tools", nargs="+", default=[], help="Claude allowed tools.")
    parser.add_argument("--disallowed-tools", nargs="+", default=[], help="Claude disallowed tools.")
    parser.add_argument("--tools", help="Claude built-in tools set.")
    parser.add_argument("--fallback-model", help="Claude fallback model(s), comma-separated.")
    parser.add_argument("--name", help="Claude display name for the session.")
    parser.add_argument("--fork-session", action="store_true", help="Claude fork session on resume.")
    parser.add_argument("--agent", help="Claude custom agent name.")
    parser.add_argument("--agents", help="Claude custom agents JSON/file.")
    parser.add_argument("--mcp-config", action="append", default=[], help="Claude MCP config(s).")
    parser.add_argument("--strict-mcp-config", action="store_true")
    parser.add_argument("--safe-mode", action="store_true", help="Claude --safe-mode.")
    parser.add_argument("--disable-slash-commands", action="store_true")
    parser.add_argument("--setting-sources")
    parser.add_argument("--exclude-dynamic-system-prompt-sections", action="store_true")
    parser.add_argument("--bare", action="store_true")
    parser.add_argument("--system-prompt")
    parser.add_argument("--append-system-prompt")
    parser.add_argument("--output-format", choices=VALID_CLAUDE_OUTPUT_FORMATS)
    parser.add_argument("--json", action="store_true", help="Shortcut for Claude --output-format json.")
    parser.add_argument("--wrap-json", action="store_true", help="Emit unified JSON diagnostics envelope.")
    parser.add_argument("--json-schema", help="Claude JSON Schema string.")
    parser.add_argument("--max-budget-usd", type=float, help="Claude hard USD spend cap.")
    parser.add_argument("--no-session-persistence", action="store_true")

    # Codex-specific options
    parser.add_argument(
        "--sandbox",
        choices=VALID_CODEX_SANDBOX_MODES,
        default=DEFAULT_CODEX_SANDBOX,
        help=f"Codex sandbox mode (default: {DEFAULT_CODEX_SANDBOX}).",
    )
    parser.add_argument("--approval-policy", choices=VALID_CODEX_APPROVAL_POLICIES)
    parser.add_argument("--ephemeral", action="store_true", help="Codex ephemeral run without session persistence.")
    parser.add_argument("--skip-git-repo-check", action="store_true", help="Allow Codex outside git repos.")
    parser.add_argument("--output-schema", help="Codex JSON Schema file path.")
    parser.add_argument("--image", action="append", default=[], help="Codex input image path (repeatable).")
    parser.add_argument(
        "--gemini-backend",
        choices=VALID_GEMINI_BACKENDS,
        default="auto",
        help="Outside-Antigravity Gemini CLI backend: auto (agy -> gemini-cli with API key), agy, or gemini-cli.",
    )
    parser.add_argument(
        "--allow-nested",
        action="store_true",
        help="Override recursion guard if intentionally invoking from inside a worker.",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="orchestrator_job.py",
        description="Unified multi-model orchestrator for Claude CLI, Codex CLI, and Gemini.",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    # preflight
    p_pre = sub.add_parser("preflight", help="Zero-token check for Claude, Codex, Gemini backends, and cooldowns.")
    p_pre.add_argument("--cwd", help="Optional target folder to verify.")
    p_pre.set_defaults(func=cmd_preflight)

    # route
    p_route = sub.add_parser("route", help="Recommend optimal model, effort, and fallback chain.")
    p_route.add_argument("--task-type", choices=sorted(TASK_ROUTES.keys()), required=True)
    p_route.add_argument(
        "--complexity",
        choices=("standard", "complex", "extreme"),
        default="standard",
    )
    p_route.add_argument(
        "--author-provider",
        choices=("gemini", "claude", "codex"),
        help="For --task-type review, avoid selecting the authoring provider.",
    )
    p_route.add_argument(
        "--outside-antigravity",
        action="store_true",
        help="Evaluate routing when running from Claude Code, Codex CLI, or terminal outside Antigravity.",
    )
    p_route.set_defaults(func=cmd_route)

    # run
    p_run = sub.add_parser("run", help="Run a single foreground job on Claude, Codex, or outside-Antigravity Gemini.")
    add_common_execution_args(p_run, include_provider=True)
    p_run.add_argument("--resume", help="Resume an existing session ID.")
    p_run.add_argument("-c", "--continue", dest="continue_last", action="store_true")
    p_run.add_argument("--session-id", help="Explicit Claude session UUID.")
    p_run.set_defaults(func=cmd_run)

    # resume
    p_res = sub.add_parser("resume", help="Resume a warm Claude, Codex, or Gemini session.")
    p_res.add_argument("session", help="Session/thread/conversation ID to resume.")
    p_res.add_argument("--bg", action="store_true", help="Resume Claude in background mode.")
    add_common_execution_args(p_res, include_provider=True)
    p_res.set_defaults(func=cmd_resume)

    # handoff
    p_ho = sub.add_parser("handoff", help="Continue a mid-task stopped job from a Handoff Packet.")
    p_ho.add_argument("handoff_file", help="Path to saved Handoff Packet JSON.")
    p_ho.add_argument("--provider", choices=VALID_PROVIDERS, required=True)
    p_ho.add_argument("--model", help="Exact fallback model ID.")
    p_ho.add_argument("--effort", default=DEFAULT_EFFORT, help="medium, high, xhigh, or max (no low).")
    p_ho.add_argument("--cwd", help="Override working directory from Handoff Packet.")
    p_ho.add_argument("--note", help="Extra orchestrator instructions for the fallback worker.")
    p_ho.add_argument("--skill", action="append", default=[])
    p_ho.add_argument("--allow-claude-only-skill", action="store_true")
    p_ho.add_argument("--full-context", action="store_true")
    p_ho.add_argument("--no-default-guardrails", action="store_true")
    p_ho.add_argument("--restricted", action="store_true")
    p_ho.add_argument("--permission-mode", choices=VALID_CLAUDE_PERMISSION_MODES, default=DEFAULT_CLAUDE_PERMISSION_MODE, action=TrackPermissionModeAction)
    p_ho.set_defaults(permission_mode_explicit=False)
    p_ho.add_argument("--allowed-tools", nargs="+", default=[])
    p_ho.add_argument("--sandbox", choices=VALID_CODEX_SANDBOX_MODES, default=DEFAULT_CODEX_SANDBOX)
    p_ho.add_argument("--approval-policy", choices=VALID_CODEX_APPROVAL_POLICIES)
    p_ho.add_argument("--skip-git-repo-check", action="store_true")
    p_ho.add_argument("--gemini-backend", choices=VALID_GEMINI_BACKENDS, default="auto")
    p_ho.add_argument("--allow-nested", action="store_true")
    p_ho.add_argument("--timeout", type=int)
    p_ho.add_argument("--dry-run", action="store_true")
    p_ho.set_defaults(func=cmd_handoff)

    # parallel
    p_par = sub.add_parser("parallel", help="Run mixed Claude, Codex, and outside-Antigravity Gemini jobs concurrently.")
    p_par.add_argument("--jobs-file", help="JSON file with an array of job objects.")
    p_par.add_argument("--jobs-json", help="Inline JSON array of job objects.")
    p_par.add_argument("--provider", choices=VALID_PROVIDERS, default="claude", help="Default provider when omitted.")
    p_par.add_argument("--max-workers", type=int, default=4)
    p_par.add_argument("--default-cwd", help="Default working directory when omitted.")
    p_par.add_argument("--permission-mode", choices=VALID_CLAUDE_PERMISSION_MODES, default=DEFAULT_CLAUDE_PERMISSION_MODE)
    p_par.add_argument("--model", help="Default model when omitted.")
    p_par.add_argument("--effort", default=DEFAULT_EFFORT, help="Default effort (medium, high, xhigh, max).")
    p_par.add_argument("--gemini-backend", choices=VALID_GEMINI_BACKENDS, default="auto")
    p_par.add_argument("--allow-nested", action="store_true")
    p_par.add_argument("--full-context", action="store_true")
    p_par.add_argument("--timeout", type=int)
    p_par.add_argument("--out-dir", help="Optional directory for per-job stdout/stderr/meta logs.")
    p_par.add_argument("--no-default-guardrails", action="store_true")
    p_par.add_argument("--dry-run", action="store_true")
    p_par.set_defaults(func=cmd_parallel)

    # skills
    p_sk = sub.add_parser("skills", help="List or search shared skills across local skill roots.")
    sk_sub = p_sk.add_subparsers(dest="skills_action", required=True)
    p_sk_list = sk_sub.add_parser("list", help="List deduplicated local skills.")
    p_sk_list.add_argument("--include-marketplaces", action="store_true")
    p_sk_list.add_argument("--compatibility", choices=("all", "claude-only"))
    p_sk_search = sk_sub.add_parser("search", help="Search skills by keyword.")
    p_sk_search.add_argument("query")
    p_sk_search.add_argument("--include-marketplaces", action="store_true")
    p_sk_search.add_argument("--limit", type=int, default=20)
    p_sk.set_defaults(func=cmd_skills)

    # cooldowns
    p_cd = sub.add_parser("cooldowns", help="Inspect or clear local provider cooldowns.")
    cd_sub = p_cd.add_subparsers(dest="cooldowns_action", required=True)
    cd_sub.add_parser("list", help="List active provider cooldowns.")
    p_cd_clr = cd_sub.add_parser("clear", help="Clear all or one provider cooldown.")
    p_cd_clr.add_argument("--provider", choices=VALID_PROVIDERS)
    p_cd.set_defaults(func=cmd_cooldowns)

    # Claude background lifecycle commands
    p_bg = sub.add_parser("bg", help="Launch a detached Claude background session (`claude --bg`).")
    add_common_execution_args(p_bg, include_provider=False)
    p_bg.add_argument("--resume")
    p_bg.add_argument("--session-id")
    p_bg.set_defaults(func=cmd_bg)

    p_unb = sub.add_parser("unblock", help="Resume a blocked Claude session after user approval.")
    p_unb.add_argument("session")
    p_unb.add_argument("--bg", action="store_true")
    add_common_execution_args(p_unb, include_provider=False)
    p_unb.set_defaults(func=cmd_unblock)

    p_list = sub.add_parser("list", help="List Claude sessions.")
    p_list.add_argument("--cwd")
    p_list.add_argument("--kind", choices=("background", "interactive"))
    p_list.add_argument("--state")
    p_list.add_argument("--active-only", action="store_true")
    p_list.add_argument("--format", choices=("json", "table"), default="json")
    p_list.set_defaults(func=cmd_list)

    p_logs = sub.add_parser("logs", help="Read logs for a Claude background session.")
    p_logs.add_argument("target")
    p_logs.add_argument("--tail", type=int)
    p_logs.add_argument("--json", action="store_true")
    p_logs.set_defaults(func=cmd_logs)

    p_wait = sub.add_parser("wait", help="Wait for Claude background session(s).")
    p_wait.add_argument("ids", nargs="+")
    p_wait.add_argument("--interval", type=int, default=5)
    p_wait.add_argument("--timeout", type=int, default=1800)
    p_wait.add_argument("--tail", type=int, default=40)
    p_wait.set_defaults(func=cmd_wait)

    p_stop = sub.add_parser("stop", help="Stop running Claude background session(s).")
    p_stop.add_argument("ids", nargs="+")
    p_stop.set_defaults(func=cmd_stop)

    p_rm = sub.add_parser("rm", help="Remove a Claude background session and worktree.")
    p_rm.add_argument("id")
    p_rm.add_argument("--discard-unpushed")
    p_rm.add_argument("--force-remove-worktree")
    p_rm.add_argument("--dry-run", action="store_true")
    p_rm.set_defaults(func=cmd_rm)

    p_rev = sub.add_parser("review", help="Run Claude ultrareview or Codex exec review.")
    p_rev.add_argument("target", nargs="?")
    p_rev.add_argument("--provider", choices=("claude", "codex"), default="codex")
    p_rev.add_argument("--model")
    p_rev.add_argument("--effort", default="high")
    p_rev.add_argument("--cwd")
    p_rev.add_argument("--timeout", type=int)
    p_rev.add_argument("--dry-run", action="store_true")
    p_rev.set_defaults(func=cmd_review)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (FileNotFoundError, NotADirectoryError, ValueError, json.JSONDecodeError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
