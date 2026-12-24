"""Persistent foreground jobs, workspace ownership and cooperative cancellation."""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
import sys
import time
from typing import Any, Iterator
from uuid import uuid4

from host_session import host_session_id
from runtime_state import RUNNER_VERSION, atomic_json, exclusive_file_lock, get_cache_dir

AWAITING_STEP_APPROVAL = "awaiting_step_approval"
ACTIVE = {"planned", "running", "verifying", "retry_pending", AWAITING_STEP_APPROVAL}
SKIPPED = "skipped"
STEP_DECISIONS = {"approve-step": "approved", "reject-step": "rejected"}
REASON_CHARS = 500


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
    with exclusive_file_lock(path, blocking=False):
        yield


def read_job_record(path: Path, key: str) -> dict[str, Any]:
    if path.is_symlink() or path.parent.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("Invalid job record.")
    data = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or data.get("version") != 1 or data.get("job_id") != key
            or not isinstance(data.get("status"), str) or not isinstance(data.get("started_at"), str)):
        raise ValueError("Invalid job record.")
    activity = data.get("activity", [])
    if not isinstance(activity, list) or not all(isinstance(event, dict) for event in activity):
        raise ValueError("Invalid job record.")
    attempts = data.get("attempts", [])
    # Active and reviewable records can be updated by the runner or the job controls.
    if (data["status"] in ACTIVE or data["status"] == "awaiting_acceptance") and (
            not isinstance(attempts, list) or not all(isinstance(attempt, dict) for attempt in attempts)):
        raise ValueError("Invalid job record.")
    return data


def load_job(key: str) -> dict[str, Any]:
    path = job_path(key)
    data = read_job_record(path, key)
    if data["status"] in ACTIVE:
        try:
            with lock(path.with_suffix(".lock")):
                data = read_job_record(path, key)
                if data["status"] in ACTIVE:
                    data.update(status="interrupted", updated_at=datetime.now(timezone.utc).isoformat())
                    record_activity(data)
                    atomic_json(path, data)
        except BlockingIOError:
            return data
    return data


def record_step_decision(key: str, action: str, reason: str | None, source: str) -> dict[str, Any]:
    """Leave the decision for the runner that waits. The runner holds the record lock, so it writes the record."""
    data = load_job(key)
    if data["status"] != AWAITING_STEP_APPROVAL:
        raise ValueError("Only a workflow step that awaits approval can be approved or rejected.")
    decision: dict[str, Any] = {"decision": STEP_DECISIONS[action], "source": source,
                                "at": datetime.now(timezone.utc).isoformat()}
    if action == "reject-step":
        text = reason.strip() if isinstance(reason, str) else ""
        if not text or len(text) > REASON_CHARS or not text.isprintable():
            raise ValueError(f"Give a one-line reason for the rejection, with 1 to {REASON_CHARS} characters.")
        decision["reason"] = text
    path = job_path(key).with_suffix(".approval")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f"{key}.{uuid4().hex}.approval-tmp"
    tmp.write_text(json.dumps(decision), encoding="utf-8")
    try:
        # A link fails if a decision exists, so the first decision wins and the file is always complete.
        os.link(tmp, path)
    except FileExistsError as exc:
        raise ValueError("A decision for this step is already recorded.") from exc
    finally:
        tmp.unlink(missing_ok=True)
    return {**load_job(key), "step_decision": decision["decision"]}


def control(key: str, action: str, *, reason: str | None = None, source: str = "cli") -> dict[str, Any]:
    if action in STEP_DECISIONS:
        return record_step_decision(key, action, reason, source)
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
        # A stop of the parent also stops this job. It is not a part of the record.
        self.parent: Job | None = None
        self.start = time.monotonic()
        self.data: dict[str, Any] = {
            **metadata, "job_id": self.key, "version": 1, "attempts": [],
            "started_at": datetime.now(timezone.utc).isoformat(),
            # Shows which install ran the job when several runner versions share the cache.
            "runner_version": RUNNER_VERSION,
            "runner_path": str(Path(__file__).resolve().parent),
        }
        session = host_session_id(metadata.get("host_provider"))
        if session:
            self.data["host_session_id"] = session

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
                self.path.with_suffix(".approval").unlink(missing_ok=True)

    def claim(self, cwd: Path) -> None:
        root = workspace_root(cwd)
        if self.workspace == root:
            return
        # A failure reviewer reads the worktree while its parent waits, so the lock of the parent covers it.
        if self.parent is not None and self.parent.workspace == root:
            return
        digest = hashlib.sha256(os.fsencode(root)).hexdigest()
        try:
            self.stack.enter_context(lock(get_cache_dir() / "workspaces" / (digest + ".lock")))
        except BlockingIOError as exc:
            raise ValueError("Another editor owns this worktree. Use a separate worktree.") from exc
        if not cwd.is_dir() or workspace_root(cwd) != root:
            raise ValueError("The workspace changed before the job could start.")
        self.workspace = root

    def step_decision(self) -> dict[str, Any] | None:
        """The decision that approve-step or reject-step left, or None while there is none."""
        try:
            data = json.loads(self.path.with_suffix(".approval").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict) or data.get("decision") not in STEP_DECISIONS.values():
            # Fail closed: only approve-step can let the step start.
            return {"decision": "rejected", "reason": "The approval file is not valid.", "source": "runner"}
        return {key: data[key] for key in ("decision", "reason", "source", "at") if key in data}

    def stop_reason(self) -> str | None:
        if self.path.with_suffix(".cancel").exists():
            return "cancelled"
        limit = self.data.get("max_job_seconds")
        if limit and time.monotonic() - self.start >= limit:
            return "job_timeout"
        return self.parent.stop_reason() if self.parent else None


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
    if os.name == "nt":
        if job is not None:
            raise RuntimeError("Worker execution requires macOS or Linux.")
        return run_windows_probe(cmd, cwd, env, timeout)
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


def run_windows_probe(cmd: list[str], cwd: Path, env: dict[str, str] | None,
                      timeout: int | None) -> dict[str, Any]:
    """Run a read-only provider status probe. Worker execution is not supported on Windows."""
    start = time.monotonic()
    code, reason, error = 127, None, ""
    # Use files instead of pipes so an inherited output handle cannot block timeout cleanup.
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        try:
            result = subprocess.run(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                    stdout=output, stderr=errors, timeout=timeout)
            code = result.returncode
        except subprocess.TimeoutExpired:
            code, reason = 124, "timeout"
        except OSError as exc:
            error = f"Failed to execute command: {exc}"
        output.seek(0)
        errors.seek(0)
        stdout = output.read().decode(errors="replace")
        stderr = errors.read().decode(errors="replace") or error or reason or ""
    return {"ok": code == 0, "returncode": code, "timed_out": reason == "timeout",
            "cancelled": False, "stop_reason": reason,
            "duration_sec": round(time.monotonic() - start, 3), "cwd": str(cwd),
            "stdout": stdout, "stderr": stderr}
