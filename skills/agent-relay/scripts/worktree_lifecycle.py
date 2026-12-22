"""List and explicitly remove finished Relay-managed worktrees through Git."""
from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import time
from typing import Any

from job_state import Job, job_path, lock, workspace_root
from runtime_state import get_cache_dir, atomic_json

FINISHED = {"completed", "rejected", "failed", "cancelled", "interrupted", "skipped",
            "waiting_for_approval", "authentication_required", "quota_blocked", "budget_blocked", "timed_out"}
_NAME = re.compile(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,80}-[a-f0-9]{12}")


def cache_tree(cwd: Path) -> Path | None:
    root = get_cache_dir() / "worktrees"
    if not cwd.is_relative_to(root) or cwd == root:
        return None
    return root / cwd.relative_to(root).parts[0]


def background_path(tree: Path) -> Path:
    return get_cache_dir() / "background-worktrees" / (tree.name + ".json")


def protect_background(cwd: Path) -> None:
    tree = cache_tree(cwd)
    if tree is None:
        return
    claim = Job()
    with claim.stack:
        claim.claim(tree)
        # Detached provider sessions can outlive the invoking CLI, so keep the marker.
        atomic_json(background_path(tree), {"path": str(tree)})


def git(tree: Path, *args: str) -> bytes:
    result = subprocess.run(["git", *args], cwd=tree, capture_output=True, timeout=120)
    if result.returncode:
        raise ValueError(f"Git could not {args[0]} the selected worktree. Check its repository and locks.")
    return result.stdout


def checked_tree(value: str) -> Path:
    root = get_cache_dir() / "worktrees"
    path = Path(value)
    if not path.is_absolute():
        path = root / path
    if (path.parent != root or root.is_symlink() or path.is_symlink() or path.resolve() != path
            or not _NAME.fullmatch(path.name) or not path.is_dir() or workspace_root(path) != path):
        raise ValueError("Select an existing Relay cache worktree root.")
    entries = git(path, "worktree", "list", "--porcelain", "-z").split(b"\0\0")
    prefix = b"worktree " + os.fsencode(path)
    if not any(row.split(b"\0")[0] == prefix and b"detached" in row.split(b"\0") for row in entries):
        raise ValueError("The selected path is not a registered detached Git worktree.")
    return path


def read_records(*, strict: bool) -> list[dict[str, Any]]:
    rows = []
    directory = get_cache_dir() / "jobs"
    if directory.is_symlink():
        if strict:
            raise ValueError("The job record directory is a symbolic link. Check the cache before cleanup.")
        return []
    for path in directory.glob("*.json"):
        try:
            if path.is_symlink() or not path.is_file():
                raise ValueError("Invalid job record path.")
            record = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(record, dict) or record.get("version") != 1 or record.get("job_id") != path.stem
                    or not re.fullmatch(r"[a-f0-9]{32}", path.stem)
                    or not isinstance(record.get("status"), str)):
                raise ValueError("Invalid record.")
            for field in ("cwd", "check_cwd", "origin_cwd"):
                if record.get(field) is not None and not isinstance(record[field], str):
                    raise ValueError("Invalid worktree path.")
            history = record.get("worktree_history", [])
            if not isinstance(history, list) or not all(isinstance(item, str) for item in history):
                raise ValueError("Invalid worktree history.")
        except (OSError, ValueError):
            if strict:
                raise ValueError("A job record cannot be read. Repair the damaged record before cleanup.") from None
            continue
        rows.append(record)
    return rows


def associations(tree: Path, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [row for row in rows if any(cache_tree(Path(value)) == tree for value in (
        row.get("cwd"), row.get("check_cwd"), *row.get("worktree_history", [])) if value)]


def common_dir(tree: Path) -> Path:
    return (tree / os.fsdecode(git(tree, "rev-parse", "--git-common-dir").rstrip(b"\n"))).resolve()


def original_repository(tree: Path, rows: list[dict[str, Any]]) -> Path:
    common = common_dir(tree)
    for row in rows:
        history = row.get("worktree_history", [])
        if str(tree) not in history and str(tree) not in (row.get("cwd"), row.get("check_cwd")):
            continue
        origin = row.get("origin_cwd")
        if origin and Path(origin).is_absolute() and Path(origin).is_dir():
            root = workspace_root(Path(origin))
            if root != tree and common_dir(root) == common:
                return root
    raise ValueError("No finished foreground job proves ownership of this worktree.")


def list_worktrees() -> list[dict[str, Any]]:
    root = get_cache_dir() / "worktrees"
    if not root.is_dir() or root.is_symlink():
        return []
    records = read_records(strict=False)
    listed = []
    for candidate in sorted(root.iterdir()):
        try:
            tree = checked_tree(str(candidate))
            age = max(0, int(time.time() - tree.stat().st_mtime))
        except (ValueError, OSError, subprocess.SubprocessError):
            continue
        rows = associations(tree, records)
        rows.sort(key=lambda row: str(row.get("started_at", "")), reverse=True)
        latest = rows[0] if rows else {}
        started = latest.get("started_at")
        if isinstance(started, str):
            try:
                date = datetime.fromisoformat(started)
                if date.tzinfo is not None:
                    age = max(0, int(time.time() - date.timestamp()))
            except (ValueError, OverflowError, OSError):
                # Older or damaged records can still use the directory age.
                pass
        listed.append({"path": str(tree), "job_id": latest.get("job_id"), "status": latest.get("status"),
                       "jobs": [{"job_id": row["job_id"], "status": row["status"]} for row in rows],
                       "background": background_path(tree).exists(),
                       "age_seconds": age})
    return listed


def remove_worktrees(values: list[str], *, force_dirty: bool) -> list[str]:
    trees = list(dict.fromkeys(checked_tree(value) for value in values))
    with ExitStack() as stack:
        claim = Job()
        stack.enter_context(claim.stack)
        for tree in trees:
            claim.claim(tree)
        records = read_records(strict=True)
        keys = {row["job_id"] for tree in trees for row in associations(tree, records)}
        for key in sorted(keys):
            stack.enter_context(lock(job_path(key).with_suffix(".lock")))
        # Re-read after locking. No deletion occurs until all selections pass validation.
        records = read_records(strict=True)
        selected = []
        for tree in trees:
            checked_tree(str(tree))
            rows = associations(tree, records)
            if not rows or any(row["job_id"] not in keys or row["status"] not in FINISHED for row in rows):
                raise ValueError("Select only worktrees of finished jobs. Accept or reject pending reviews first.")
            if background_path(tree).exists() or background_path(tree).is_symlink():
                raise ValueError("Background-managed worktrees must be handled through the provider.")
            origin = original_repository(tree, rows)
            dirty = bool(git(tree, "status", "--porcelain", "-z", "--untracked-files=all", "--ignored=matching"))
            # Git status and worktree removal can overlook changes hidden by index flags.
            flags = git(tree, "ls-files", "-v", "-z").split(b"\0")
            dirty = dirty or any(row[:1].islower() or row[:1] == b"S" for row in flags)
            if dirty and not force_dirty:
                raise ValueError("The selected worktree has local changes. Use --force-dirty to confirm removal.")
            selected.append((tree, origin, dirty))
        removed = []
        for tree, origin, dirty in selected:
            git(origin, "worktree", "remove", *(["--force"] if dirty else []), str(tree))
            removed.append(str(tree))
        return removed
