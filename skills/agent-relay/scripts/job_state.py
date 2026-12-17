"""Persistent foreground jobs, workspace ownership and cooperative cancellation."""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
from typing import Any, Iterator
from uuid import uuid4

from runtime_state import RUNNER_VERSION, atomic_json, get_cache_dir

ACTIVE = {"planned", "running", "verifying", "retry_pending"}
SKIPPED = "skipped"


def record_activity(data: dict[str, Any]) -> None:
    event = {key: data.get(key) for key in ("status", "phase", "provider", "model")}
    event["attempts"] = len(data.get("attempts", []))
    activity = data.setdefault("activity", [])
    if not activity or any(activity[-1].get(key) != value for key, value in event.items()):
        activity.append({**event, "at": data["updated_at"]})


def job_path(key: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}", key):
        raise ValueError("Invalid job ID.")
    return get_cache_dir() / "jobs" / (key + ".json")


@contextmanager
def lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def load_job(key: str) -> dict[str, Any]:
    path = job_path(key)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("version") != 1 or data.get("job_id") != key:
        raise ValueError("Invalid job record.")
    if data["status"] in ACTIVE:
        try:
            with lock(path.with_suffix(".lock")):
                data = json.loads(path.read_text(encoding="utf-8"))
                if data["status"] in ACTIVE:
                    data.update(status="interrupted", updated_at=datetime.now(timezone.utc).isoformat())
                    record_activity(data)
                    atomic_json(path, data)
        except BlockingIOError:
            return data
    return data


def control(key: str, action: str) -> dict[str, Any]:
    path = job_path(key)
    data = load_job(key)
    if action == "cancel":
        if data["status"] not in ACTIVE:
            raise ValueError("Job is no longer active.")
        path.with_suffix(".cancel").touch()
        return {**load_job(key), "cancel_requested": True}
    if action in ("accept", "reject"):
        with lock(path.with_suffix(".lock")):
            data = json.loads(path.read_text(encoding="utf-8"))
            if data["status"] != "awaiting_acceptance":
                raise ValueError("Only a job awaiting acceptance can be accepted or rejected.")
            data["status"] = "completed" if action == "accept" else "rejected"
            data["updated_at"] = datetime.now(timezone.utc).isoformat()
            record_activity(data)
            atomic_json(path, data)
    return data


def workspace_root(cwd: Path) -> Path:
    root = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd,
                          capture_output=True, text=True, timeout=10)
    return Path(root.stdout.rstrip("\n")).resolve() if root.returncode == 0 else cwd.resolve()


class Job:
    def __init__(self, **metadata: Any) -> None:
        self.key = uuid4().hex
        self.path = job_path(self.key)
        self.stack = ExitStack()
        self.workspace: Path | None = None
        self.start = time.monotonic()
        self.data: dict[str, Any] = {
            **metadata, "job_id": self.key, "version": 1, "attempts": [],
            "started_at": datetime.now(timezone.utc).isoformat(),
            # Shows which install ran the job when several runner versions share the cache.
            "runner_version": RUNNER_VERSION,
            "runner_path": str(Path(__file__).resolve().parent),
        }

    def update(self, status: str, **fields: Any) -> None:
        self.data.update(fields, status=status, updated_at=datetime.now(timezone.utc).isoformat(),
                         elapsed_seconds=round(time.monotonic() - self.start, 3))
        record_activity(self.data)
        atomic_json(self.path, self.data)

    @contextmanager
    def track(self) -> Iterator[Job]:
        with self.stack:
            self.stack.enter_context(lock(self.path.with_suffix(".lock")))
            self.update("planned")
            try:
                yield self
            finally:
                if self.data["status"] in ACTIVE:
                    self.update("interrupted")
                self.path.with_suffix(".cancel").unlink(missing_ok=True)

    def claim(self, cwd: Path) -> None:
        root = workspace_root(cwd)
        if self.workspace == root:
            return
        digest = hashlib.sha256(os.fsencode(root)).hexdigest()
        try:
            self.stack.enter_context(lock(get_cache_dir() / "workspaces" / (digest + ".lock")))
        except BlockingIOError as exc:
            raise ValueError("Another editor owns this worktree. Use a separate worktree.") from exc
        self.workspace = root

    def stop_reason(self) -> str | None:
        if self.path.with_suffix(".cancel").exists():
            return "cancelled"
        limit = self.data.get("max_job_seconds")
        if limit and time.monotonic() - self.start >= limit:
            return "job_timeout"
        return None


def terminate_group(process: subprocess.Popen[str]) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
        time.sleep(0.15)
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        # The group has already exited.
        return
    except PermissionError:
        print("Warning: process group termination denied. Stopping only the direct child. "
              "Check for remaining child processes.", file=sys.stderr)
        process.kill()


def drain(process: subprocess.Popen[str]) -> tuple[str, str]:
    try:
        return process.communicate(timeout=2)
    except subprocess.TimeoutExpired:
        # A detached descendant may still hold the inherited output pipes.
        for pipe in (process.stdout, process.stderr):
            if pipe:
                pipe.close()
        process.wait(timeout=2)
        return "", "Output pipes remained open after the worker stopped."


def run_process(cmd: list[str], cwd: Path, env: dict[str, str] | None,
                timeout: int | None, job: Job | None) -> dict[str, Any]:
    start = time.monotonic()
    reason = job.stop_reason() if job else None
    stdout = stderr = ""
    code = 127
    if not reason:
        try:
            process = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, start_new_session=True,
                                       text=True, errors="replace")
        except OSError as exc:
            stderr = f"Failed to execute command: {exc}"
        else:
            try:
                while True:
                    reason = job.stop_reason() if job else None
                    if not reason and timeout and time.monotonic() - start >= timeout:
                        reason = "timeout"
                    if reason:
                        terminate_group(process)
                        stdout, stderr = drain(process)
                        break
                    try:
                        stdout, stderr = process.communicate(timeout=0.1 if job or timeout else None)
                        break
                    except subprocess.TimeoutExpired:
                        continue
                code = process.returncode
            except BaseException:
                terminate_group(process)
                drain(process)
                raise
    if reason:
        code = 130 if reason == "cancelled" else 124
        stderr = stderr or reason
    return {"ok": code == 0, "returncode": code, "timed_out": reason in ("timeout", "job_timeout"),
            "cancelled": reason == "cancelled", "stop_reason": reason,
            "duration_sec": round(time.monotonic() - start, 3), "cwd": str(cwd),
            "stdout": stdout, "stderr": stderr}
