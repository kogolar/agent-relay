"""Keep the quota readings, and compare use with the time that passed (ADR-0044).

Relay reads the quota before a launch and in regular checks (ADR-0051). This module saves the readings in
one local file for each provider. It also saves the time of the last check, so the dashboard and each
VS Code window share one schedule.
"""
from __future__ import annotations

from contextlib import AbstractContextManager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

from attention import parse_time
from provider_quota import WINDOW_NAMES, ProviderQuota, window_name
from runtime_state import atomic_json, exclusive_file_lock, get_cache_dir

# The providers that report quota to a command.
QUOTA_PROVIDERS = ("claude", "codex", "gemini")
MAX_READINGS = 6000
KEEP_READINGS = 5000
WINDOW_MINUTES = {name: minutes for minutes, name in WINDOW_NAMES.items()}
# With less of the window behind us, one job looks like a very high rate.
PACE_MIN_ELAPSED = 0.1


def history_path(provider: str) -> Path:
    if provider not in QUOTA_PROVIDERS:
        raise ValueError("This provider has no quota readings.")
    return get_cache_dir() / "quota" / f"{provider}.jsonl"


def check_lock(*, blocking: bool) -> AbstractContextManager[None]:
    """One quota check at a time for all processes that use this cache."""
    return exclusive_file_lock(get_cache_dir() / "quota" / "check.lock", blocking=blocking)


def mark_checked(now: datetime | None = None) -> None:
    atomic_json(get_cache_dir() / "quota" / "checked.json", {"at": (now or datetime.now(timezone.utc)).isoformat()})


def last_check() -> datetime | None:
    try:
        data = json.loads((get_cache_dir() / "quota" / "checked.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, NotADirectoryError, ValueError):
        return None  # Without a valid time, the next check is due now and writes a new one.
    return parse_time(data.get("at")) if isinstance(data, dict) else None


def check_due(minutes: int, now: datetime | None = None) -> bool:
    """Zero minutes means that only the user starts a check."""
    if minutes <= 0:
        return False
    now, last = now or datetime.now(timezone.utc), last_check()
    # The clock of the computer can go back. A time in the future must not stop the checks.
    return last is None or last > now or now - last >= timedelta(minutes=minutes)


def _balance(line: str) -> object:
    """The part of a saved reading that a chart shows, or None for a damaged line."""
    try:
        reading = json.loads(line)
        return reading["status"], [(window["name"], window["remaining_percent"]) for window in reading["windows"]]
    except (ValueError, KeyError, TypeError):
        return None


def record_quota(provider: str, quota: ProviderQuota, *, now: datetime | None = None) -> None:
    """Save one reading. A failure gives a warning, because a chart must not stop a worker."""
    if provider not in QUOTA_PROVIDERS or quota.status == "unknown":
        return
    line = json.dumps({"at": (now or datetime.now(timezone.utc)).isoformat(), **quota.report()})
    path = history_path(provider)
    try:
        if path.is_symlink() or path.parent.is_symlink():
            raise OSError("The quota history path is a link.")
        with exclusive_file_lock(path.with_suffix(".lock")):
            lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
            # Regular checks repeat the same balance. The first and the last of them draw the same line.
            repeated = len(lines) > 1 and _balance(lines[-2]) == _balance(lines[-1]) == _balance(line)
            if repeated:
                lines.pop()
            lines.append(line)
            if repeated or len(lines) > MAX_READINGS:
                kept = lines[-KEEP_READINGS:] if len(lines) > MAX_READINGS else lines
                shorter = path.with_suffix(".tmp")
                shorter.write_text("\n".join(kept) + "\n", encoding="utf-8")
                os.replace(shorter, path)
            else:
                with path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
    except OSError as exc:
        print(f"Warning: cannot save the quota reading ({type(exc).__name__}).", file=sys.stderr)


def _current_name(name: str) -> str:
    """Runner 1.22.0 and older saved each Codex window with its minutes. One window must stay one line."""
    minutes = window_minutes(name)
    return window_name(minutes) if minutes else name


def read_history(provider: str, since: datetime | None = None) -> list[dict[str, Any]]:
    path = history_path(provider)
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
        return []
    readings = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            reading = json.loads(line)
        except json.JSONDecodeError:
            continue  # A full disk can leave a partial line. The other readings are still valid.
        if not isinstance(reading, dict) or not isinstance(reading.get("windows"), list):
            continue
        at = parse_time(reading.get("at"))
        if at is None or (since is not None and at < since):
            continue
        windows = [{**window, "name": _current_name(window["name"])} for window in reading["windows"]
                   if isinstance(window, dict)
                   and isinstance(window.get("name"), str)
                   and type(window.get("remaining_percent")) in (int, float)
                   and 0 <= window["remaining_percent"] <= 100]
        readings.append({"at": reading["at"], "status": reading.get("status"), "windows": windows})
    return readings


def window_minutes(name: str) -> int | None:
    match = re.fullmatch(r"(\d{1,6})-minute window", name)
    return int(match[1]) if match else WINDOW_MINUTES.get(name)


def pace(window: dict[str, Any], at: datetime) -> dict[str, Any]:
    """Compare the used part of a window with the part of its time that passed at the reading."""
    minutes, reset = window_minutes(window["name"]), parse_time(window.get("resets_at"))
    used = 100 - window["remaining_percent"]
    result: dict[str, Any] = {"used_percent": round(used, 1), "elapsed_percent": None, "runs_out_at": None}
    if not minutes or reset is None or reset <= at:
        return result
    length = timedelta(minutes=minutes)
    elapsed = 1 - (reset - at) / length
    if not 0 <= elapsed <= 1:
        return result
    result["elapsed_percent"] = round(100 * elapsed, 1)
    if elapsed >= PACE_MIN_ELAPSED and used > 0:
        full = reset - length + length * elapsed * (100 / used)
        if full < reset:
            result["runs_out_at"] = full.isoformat()
    return result


def latest_quota(provider: str, now: datetime | None = None) -> dict[str, Any] | None:
    """The last reading, with its pace. A window that reset after the reading has no known balance."""
    now = now or datetime.now(timezone.utc)
    readings = read_history(provider)
    if not readings:
        return None
    last = readings[-1]
    at = parse_time(last["at"])
    assert at is not None  # read_history drops readings without a valid time.
    windows = []
    for window in last["windows"]:
        reset = parse_time(window.get("resets_at"))
        windows.append({**window, **pace(window, at), "outdated": reset is not None and reset <= now})
    return {"provider": provider, "at": last["at"], "status": last["status"], "windows": windows}
