"""Read quota through the same provider CLIs that launch workers."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess

from worker_output import maybe_parse_json


CODEX_QUOTA_TIMEOUT = 5
AGY_QUOTA_TIMEOUT = 15
CLAUDE_QUOTA_TIMEOUT = 15
# Lean workers skip the user settings. A quota read must use the same login as the worker.
CLAUDE_LEAN_SETTING_SOURCES = "project,local"
WINDOW_NAMES = {300: "5-hour window", 7 * 24 * 60: "weekly window"}


@dataclass(frozen=True)
class QuotaWindow:
    name: str
    remaining_percent: float
    resets_at: datetime | None

    def report(self) -> dict[str, str | float | None]:
        return {
            "name": self.name,
            "remaining_percent": self.remaining_percent,
            "resets_at": self.resets_at.isoformat() if self.resets_at else None,
        }


@dataclass(frozen=True)
class ProviderQuota:
    windows: tuple[QuotaWindow, ...] = ()
    denied: bool = False

    @property
    def status(self) -> str:
        if self.denied or any(window.remaining_percent == 0 for window in self.windows):
            return "exhausted"
        return "reported" if self.windows else "unknown"

    def report(self) -> dict[str, object]:
        return {"status": self.status, "windows": [window.report() for window in self.windows]}

    def unavailable_reason(self, provider: str) -> str | None:
        if self.status != "exhausted":
            return None
        empty = [window for window in self.windows if window.remaining_percent == 0]
        if not empty:
            return f"{provider} reports that included usage is unavailable."
        detail = ", ".join(
            f"{window.name} resets at {window.resets_at.isoformat()}"
            if window.resets_at else window.name for window in empty
        )
        return f"{provider} quota exhausted ({detail})."


class QuotaExhausted(ValueError):
    """The provider reported exhaustion before the worker started."""


class HostQuotaBlocked(ValueError):
    """The supervisor's quota policy stopped a worker before launch."""


@dataclass(frozen=True)
class HostReserve:
    provider: str | None = None
    percent: int = 20
    allow_unknown: bool = False
    # A Gemini host inside Antigravity delegates natively, so the runner must not start agy.
    # Outside Antigravity, agy workers share the host pool and run under the reserve.
    outside_antigravity: bool = False

    def protects(self, provider: str) -> bool:
        # Without a verified account match, treat workers from the same provider as shared.
        return provider == self.provider

    def require(self, provider: str, quota: ProviderQuota) -> None:
        if not self.protects(provider):
            return
        if quota.status == "unknown" and not self.allow_unknown:
            raise HostQuotaBlocked(
                f"{provider} host quota is unknown. Use an allowed alternate or explicitly approve "
                "shared usage with --allow-unknown-host-quota."
            )
        for window in quota.windows:
            if window.remaining_percent <= self.percent:
                raise HostQuotaBlocked(
                    f"{provider} host quota reserve protects the {window.name} "
                    f"({100 - window.remaining_percent:g}% used, {self.percent}% reserve)."
                )


def require_quota(provider: str, quota: ProviderQuota) -> None:
    reason = quota.unavailable_reason(provider)
    if reason:
        raise QuotaExhausted(reason)


def window_name(minutes: int) -> str:
    """The same length has the same name for each provider."""
    return WINDOW_NAMES.get(minutes, f"{minutes}-minute window")


def _mapping(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _number(value: object, maximum: float) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= maximum:
        return float(value)
    return None


def _reset_time(value: object) -> datetime | None:
    try:
        if type(value) is int and value > 0:
            return datetime.fromtimestamp(value, tz=timezone.utc)
        if isinstance(value, str):
            parsed = datetime.fromisoformat(value.removesuffix("Z") + "+00:00"
                                            if value.endswith("Z") else value)
            if parsed.tzinfo is not None and parsed.year > 1970:
                return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None
    return None


def parse_codex_quota(result: object) -> ProviderQuota:
    data = _mapping(result)
    # Catalogued Codex models use the ordinary account bucket. Other product buckets
    # can be exhausted independently.
    buckets = _mapping(data.get("rateLimitsByLimitId"))
    bucket = _mapping(buckets.get("codex")) or _mapping(data.get("rateLimits"))
    if bucket.get("limitId") not in (None, "codex"):
        bucket = {}
    windows = []
    for key in ("primary", "secondary"):
        window = _mapping(bucket.get(key))
        used = _number(window.get("usedPercent"), 100)
        if used is not None:
            duration = window.get("windowDurationMins")
            name = window_name(duration) if type(duration) is int and duration > 0 else key
            windows.append(QuotaWindow(name, 100 - used, _reset_time(window.get("resetsAt"))))
    spend = _mapping(bucket.get("individualLimit"))
    remaining = _number(spend.get("remainingPercent"), 100)
    if remaining is not None:
        windows.append(QuotaWindow("spend limit", remaining, _reset_time(spend.get("resetsAt"))))
    denied = data.get("ordinaryUsageAllowed") is False or bucket.get("spendControlReached") is True
    return ProviderQuota(tuple(windows), denied)


def parse_agy_quota(result: object) -> ProviderQuota:
    root = _mapping(result)
    command = _mapping(root.get("command"))
    groups = _mapping(command.get("data")).get("groups")
    if root.get("status") != "SUCCESS" or command.get("name") != "usage" or not isinstance(groups, list):
        return ProviderQuota()
    windows = []
    for group in groups:
        buckets = _mapping(group).get("buckets")
        if not isinstance(buckets, list):
            continue
        for item in buckets:
            bucket = _mapping(item)
            # Ignore other pools such as Antigravity's hosted Claude and GPT models.
            bucket_id = bucket.get("id")
            if not isinstance(bucket_id, str):
                continue
            name = {"gemini-5h": "5-hour window", "gemini-weekly": "weekly window"}.get(bucket_id)
            remaining = _number(bucket.get("remaining_fraction"), 1)
            if name is not None and remaining is not None:
                windows.append(QuotaWindow(name, 100 * remaining, _reset_time(bucket.get("reset_time"))))
    return ProviderQuota(tuple(windows))


def parse_claude_quota(report: object) -> ProviderQuota:
    """Parse the usage_report of `claude -p /usage`. Its format is not documented (ADR-0050)."""
    limits = _mapping(_mapping(report).get("rate_limits")).get("limits")
    if not isinstance(limits, list):
        return ProviderQuota()
    windows = []
    for item in limits:
        limit = _mapping(item)
        kind = limit.get("kind")
        # A limit with a scope applies to one model. The other models can still have quota.
        if not isinstance(kind, str) or limit.get("scope") is not None:
            continue
        name = {"session": "5-hour window", "weekly_all": "weekly window"}.get(kind)
        used = _number(limit.get("percent"), 100)
        if name is not None and used is not None:
            windows.append(QuotaWindow(name, 100 - used, _reset_time(limit.get("resets_at"))))
    return ProviderQuota(tuple(windows))


def _read_claude_usage(binary: str, cwd: Path, lean: bool) -> object:
    # Claude Code answers /usage itself, so no model runs. --disable-slash-commands would turn it off.
    command = [binary, "-p", "/usage", "--output-format", "stream-json", "--verbose",
               "--no-session-persistence", "--strict-mcp-config", "--tools", "",
               "--settings", '{"disableAllHooks":true}']
    if lean:
        command.extend(["--setting-sources", CLAUDE_LEAN_SETTING_SOURCES])
    result = subprocess.run(
        command, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, timeout=CLAUDE_QUOTA_TIMEOUT, check=False,
    )
    if result.returncode == 0:
        for line in result.stdout.decode("utf-8").splitlines():
            event = _mapping(maybe_parse_json(line))
            if "usage_report" in event:
                return event["usage_report"]
    return None


async def _rpc_result(reader: asyncio.StreamReader, request_id: int) -> object:
    while line := await reader.readline():
        message = _mapping(json.loads(line))
        if type(message.get("id")) is int and message["id"] == request_id:
            return message.get("result")
    return None


async def _read_codex_account(binary: str, cwd: Path, lean: bool) -> object:
    command = [binary, "app-server", "--listen", "stdio://"]
    if lean:
        # The app server has no --ignore-user-config flag. Lean exec uses the built-in provider.
        command.extend(["-c", 'model_provider="openai"', "--disable", "plugins", "--disable", "apps"])
    process = await asyncio.create_subprocess_exec(
        *command, cwd=cwd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, limit=1024 * 1024,
    )
    try:
        assert process.stdin is not None and process.stdout is not None
        initialize = {
            "id": 0, "method": "initialize",
            "params": {"clientInfo": {"name": "agent_relay", "version": "1"}},
        }
        process.stdin.write((json.dumps(initialize) + "\n").encode())
        await process.stdin.drain()
        if await _rpc_result(process.stdout, 0) is None:
            return None
        process.stdin.write(
            b'{"method":"initialized"}\n{"id":1,"method":"account/rateLimits/read"}\n'
        )
        await process.stdin.drain()
        return await _rpc_result(process.stdout, 1)
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        await process.communicate()


async def _codex_account_with_timeout(binary: str, cwd: Path, lean: bool) -> object:
    return await asyncio.wait_for(_read_codex_account(binary, cwd, lean), CODEX_QUOTA_TIMEOUT)


def read_provider_quota(provider: str, binary: str, cwd: Path, *, lean: bool = True) -> ProviderQuota:
    try:
        if provider == "codex":
            return parse_codex_quota(asyncio.run(_codex_account_with_timeout(binary, cwd, lean)))
        if provider == "claude":
            return parse_claude_quota(_read_claude_usage(binary, cwd, lean))
        if provider == "gemini":
            result = subprocess.run(
                [binary, "usage", "--json"], cwd=cwd, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=AGY_QUOTA_TIMEOUT, check=False,
            )
            if result.returncode == 0:
                return parse_agy_quota(maybe_parse_json(result.stdout.decode("utf-8")))
    except (OSError, ValueError, TimeoutError, asyncio.TimeoutError, subprocess.TimeoutExpired):
        # A failed quota operation is unknown. Raw CLI output can contain account data.
        return ProviderQuota()
    return ProviderQuota()
