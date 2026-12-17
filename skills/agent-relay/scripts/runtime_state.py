"""Local state and Git workspace management for macOS and Linux."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any
from uuid import uuid4


# Keep in step with plugin.json; test_runtime_state checks that they match.
RUNNER_VERSION = "1.3.0"
# Several runner versions can share one cache: the skill installs and the VS Code extension.
# Increase CACHE_FORMAT for any change to a cache path, a lock path, or a state file format
# that an older runner cannot use safely. Then older runners stop instead of using other locks.
CACHE_FORMAT = 1


def get_cache_dir() -> Path:
    override = os.environ.get("AGY_ORCHESTRATOR_CACHE_DIR")
    return Path(override or "~/.cache/agy-orchestrator").expanduser().resolve()


def check_cache_format(write: bool = True) -> None:
    """Stop when a newer runner changed the cache format; record the format in a new cache."""
    cache = get_cache_dir()
    path = cache / "format.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if write and cache.is_dir():
            atomic_json(path, {"cache_format": CACHE_FORMAT})
        return
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid cache format file: {path}") from exc
    found = data.get("cache_format") if isinstance(data, dict) else None
    if not isinstance(found, int) or isinstance(found, bool) or found < 1:
        raise ValueError(f"Invalid cache format file: {path}")
    if found > CACHE_FORMAT:
        raise RuntimeError(
            f"The cache at {cache} uses format {found}, but this runner ({RUNNER_VERSION}) supports "
            f"format {CACHE_FORMAT}. Update Relay: run install.sh again, or update the extension.")
    if write and found < CACHE_FORMAT:
        atomic_json(path, {"cache_format": CACHE_FORMAT})


def atomic_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(data, indent=2, allow_nan=False)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as tmp:
        try:
            tmp.write(encoded)
            tmp.close()
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


@contextmanager
def cooldown_lock() -> Iterator[None]:
    directory = get_cache_dir()
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "cooldowns.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


@contextmanager
def host_worker_lock(provider: str) -> Iterator[bool]:
    directory = get_cache_dir()
    directory.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(provider.encode()).hexdigest()
    with (directory / f"host-worker-{key}.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def session_file(provider: str, session: str) -> Path:
    if not isinstance(session, str) or not session.strip():
        raise ValueError("Provide a non-empty session ID.")
    key = hashlib.sha256(f"{provider}/{session}".encode()).hexdigest()
    return get_cache_dir() / "sessions" / f"{key}.json"


def session_settings(provider: str, session: str | None) -> dict[str, Any]:
    if not session:
        return {}
    path = session_file(provider, session)
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not all(isinstance(data.get(k), str) and data[k]
                                             for k in ("cwd", "model", "effort")):
        raise ValueError("Invalid saved session settings.")
    return data


def prepare_tree(cwd: Path, name: str | bool, dry_run: bool, *, commit: str = "HEAD") -> Path:
    label = "job" if name is True or name == "__AUTO__" else name
    if not isinstance(label, str) or not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,80}", label):
        raise ValueError("Use a short worktree name without directory separators.")
    path = get_cache_dir() / "worktrees" / f"{label}-{uuid4().hex[:12]}"
    if not dry_run:
        path.parent.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(["git", "worktree", "add", "--detach", str(path), commit],
                              cwd=cwd, capture_output=True, text=True, timeout=120)
        if proc.returncode:
            raise RuntimeError(f"Cannot create worktree at {path}: {proc.stderr.strip()}")
    return path


# Status alone misses further edits to files that already had local changes.
Snapshot = dict[str, tuple[str, int, int, int]]


def snapshot(cwd: Path) -> Snapshot | None:
    root = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd, capture_output=True,
                          text=True, timeout=10)
    if root.returncode:
        return None
    base = Path(root.stdout.rstrip("\n"))
    status = subprocess.run(["git", "status", "--porcelain=v1", "--no-renames", "-zuall"],
                            cwd=base, capture_output=True, timeout=30)
    if status.returncode:
        raise RuntimeError("Cannot inspect Git status for the worker.")
    files: Snapshot = {}
    for entry in status.stdout.split(b"\0"):
        if not entry:
            continue
        rel = os.fsdecode(entry[3:])
        try:
            st = (base / rel).lstat()
            files[rel] = (entry[:2].decode(), st.st_mtime_ns, st.st_ctime_ns, st.st_size)
        except FileNotFoundError:
            files[rel] = (entry[:2].decode(), 0, 0, 0)
    return files


def changed_files(cwd: Path, before: Snapshot) -> list[str]:
    after = snapshot(cwd)
    if after is None:
        raise RuntimeError("The worker directory is no longer a Git worktree.")
    return [f"{after[path][0] if path in after else '  '} {path}"
            for path in sorted(before.keys() | after.keys()) if before.get(path) != after.get(path)]
