"""Local state and Git workspace management."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
import errno
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from typing import Any
import unicodedata
from uuid import uuid4

if os.name == "nt":
    import msvcrt
else:
    import fcntl


# Keep in step with plugin.json; test_runtime_state checks that they match.
RUNNER_VERSION = "1.23.1"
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
def exclusive_file_lock(path: Path, *, blocking: bool = True) -> Iterator[None]:
    """Use the same lock path on every platform and keep the lock until the handle closes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        if os.name == "nt":
            # Lock one byte at offset zero, even when the file is empty. Do not write to it.
            handle.seek(0)
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EDEADLK):
                        raise
                    if not blocking:
                        raise BlockingIOError(errno.EAGAIN, "The file is locked", str(path)) from exc
                    # LK_LOCK times out after ten attempts. Keep the existing blocking semantics.
                    time.sleep(0.05)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            flags = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
            fcntl.flock(handle, flags)
            yield


@contextmanager
def cooldown_lock() -> Iterator[None]:
    with exclusive_file_lock(get_cache_dir() / "cooldowns.lock"):
        yield


@contextmanager
def host_worker_lock(provider: str) -> Iterator[bool]:
    key = hashlib.sha256(provider.encode()).hexdigest()
    path = get_cache_dir() / f"host-worker-{key}.lock"
    # Only a failed acquisition becomes False. Errors in the caller must propagate.
    with ExitStack() as stack:
        try:
            stack.enter_context(exclusive_file_lock(path, blocking=False))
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


SECRET_PATTERNS: tuple[str, ...] = (
    ".env*", "*.pem", "*.p12", "*.keystore", "id_rsa*", "id_ed25519*", "serviceAccount*.json")
_SECRET_EXCEPTIONS = (".env.example", ".env.ai", ".env.local")
_ID_PATTERN = re.compile(r"[0-9a-f]{32}")
_RELAY_IDENTITY = {"GIT_AUTHOR_NAME": "Relay workflow", "GIT_COMMITTER_NAME": "Relay workflow",
                   "GIT_AUTHOR_EMAIL": "relay@localhost", "GIT_COMMITTER_EMAIL": "relay@localhost"}


class SnapshotRejected(ValueError):
    """A worktree cannot become a verified snapshot; `reason` names the cause."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(f"Snapshot rejected ({reason}): {detail}")
        self.reason = reason


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, timeout=120,
                          env={**os.environ, **env} if env else None)
    if proc.returncode:
        raise RuntimeError(f"git {args[0]} failed: {proc.stderr.decode(errors='replace').strip()}")
    return proc.stdout.decode(errors="surrogateescape")


def _is_secret_path(path: str) -> bool:
    name = path.rsplit("/", 1)[-1].casefold()
    if name in _SECRET_EXCEPTIONS:
        return False
    return any(fnmatch.fnmatchcase(name, pattern.casefold()) for pattern in SECRET_PATTERNS)


def _reject_submodule_changes(raw: str) -> None:
    """Parse `git diff --raw -z` by position: a record, then one path (two for rename or copy)."""
    fields = raw.split("\0")
    i = 0
    while i < len(fields) and fields[i]:
        meta = fields[i].lstrip(":").split(" ")
        if len(meta) < 5:
            raise RuntimeError(f"Unexpected git diff record: {fields[i]!r}")
        if "160000" in meta[:2]:
            raise SnapshotRejected("submodule", "a submodule entry changed")
        i += 3 if meta[4][0] in "RC" else 2


def _tree_entries(raw: str) -> dict[str, tuple[str, str]]:
    """Map path to (mode, blob ID) from `git ls-tree -r -z` output."""
    entries: dict[str, tuple[str, str]] = {}
    for record in filter(None, raw.split("\0")):
        info, path = record.split("\t", 1)
        mode, _kind, sha = info.split(" ")
        entries[path] = (mode, sha)
    return entries


def _reject_outside_links(worktree: Path, entries: dict[str, tuple[str, str]]) -> None:
    """Follow each stored link as a fresh checkout of the tree would; reject escapes."""
    def checkout_key(name: str) -> str:
        # Default macOS filesystems ignore both case and Unicode normalization.
        return unicodedata.normalize("NFD", name).casefold()

    links = {path: sha for path, (mode, sha) in entries.items() if mode == "120000"}
    seen: dict[str, str] = {}
    for path in entries:
        parts = path.split("/")
        for end in range(1, len(parts) + 1):
            exact = "/".join(parts[:end])
            previous = seen.setdefault(checkout_key(exact), exact)
            if previous != exact:
                raise SnapshotRejected(
                    "outside_link", f"{exact} and {previous} differ only by case or Unicode normalization")
    by_fold = {checkout_key(path): path for path in links}
    targets: dict[str, str] = {}

    def target_of(path: str) -> str:
        if path not in targets:
            targets[path] = _git(worktree, "cat-file", "blob", links[path])
        return targets[path]

    for link in links:
        stack: list[str] = []
        pending = link.split("/")
        hops = 0
        while pending:
            part = pending.pop(0)
            if part in ("", "."):
                continue
            if part == "..":
                if not stack:
                    raise SnapshotRejected("outside_link", f"link {link} leaves the checkout")
                stack.pop()
                continue
            stack.append(part)
            here = by_fold.get(checkout_key("/".join(stack)))
            if here is not None:
                hops += 1
                target = target_of(here)
                if hops > 40 or target.startswith("/"):
                    raise SnapshotRejected("outside_link", f"link {link} is absolute or loops")
                stack.pop()
                pending = target.split("/") + pending


def snapshot_worktree(worktree: Path, input_commit: str, ref: str) -> str:
    """Commit the worktree state on top of input_commit and point ref at it.

    A temporary index keeps the real index and HEAD untouched.
    """
    if _git(worktree, "ls-files", "-u", "-z"):
        raise SnapshotRejected("conflict", "the index has unmerged entries")
    head = _git(worktree, "rev-parse", "HEAD").strip()
    if head != input_commit:
        raise SnapshotRejected("head_moved", f"HEAD is {head}, expected {input_commit}")
    listed = _git(worktree, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    for path in filter(None, listed.split("\0")):
        if _is_secret_path(path):
            raise SnapshotRejected("secret_path", f"{path} looks like a secret file")
    with tempfile.TemporaryDirectory() as tmp:
        env = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
        _git(worktree, "read-tree", input_commit, env=env)
        # Check before `git add`: add would store the secret content as a blob first.
        pending = _git(worktree, "ls-files", "-z", "--cached", "--others", "--exclude-standard",
                       env=env)
        for path in filter(None, pending.split("\0")):
            if _is_secret_path(path):
                raise SnapshotRejected("secret_path", f"{path} looks like a secret file")
        _git(worktree, "add", "-A", env=env)
        _reject_submodule_changes(
            _git(worktree, "diff", "--cached", "--raw", "-z", input_commit, env=env))
        tree = _git(worktree, "write-tree", env=env).strip()
    entries = _tree_entries(_git(worktree, "ls-tree", "-r", "-z", "--full-tree", tree))
    for path in entries:
        if _is_secret_path(path):
            raise SnapshotRejected("secret_path", f"{path} looks like a secret file")
    _reject_outside_links(worktree, entries)
    commit = _git(worktree, "commit-tree", tree, "-p", input_commit,
                  "-m", "Relay workflow snapshot", env=_RELAY_IDENTITY).strip()
    _git(worktree, "update-ref", ref, commit)
    return commit


def workflow_ref(workflow_id: str, job_id: str) -> str:
    for value in (workflow_id, job_id):
        if not isinstance(value, str) or not _ID_PATTERN.fullmatch(value):
            raise ValueError("Workflow and job IDs must be 32 lowercase hexadecimal characters.")
    return f"refs/relay/workflows/{workflow_id}/{job_id}"


def delete_workflow_refs(repo: Path, workflow_id: str) -> None:
    prefix = workflow_ref(workflow_id, "0" * 32).rsplit("/", 1)[0] + "/"
    # This Git has no for-each-ref -z. Ref names cannot contain a newline, but they can contain
    # Unicode separators that str.splitlines() splits on, so split on "\n" only.
    listed = _git(repo, "for-each-ref", "--format=%(refname)", prefix)
    for name in listed.split("\n"):
        if name.startswith(prefix):
            _git(repo, "update-ref", "--no-deref", "-d", name)


# Status alone misses further edits to files that already had local changes.
Snapshot = dict[str, tuple[str, int, int, int]]


def snapshot(cwd: Path, *, env: dict[str, str] | None = None) -> Snapshot | None:
    root = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd, capture_output=True,
                          text=True, timeout=10)
    if root.returncode:
        return None
    base = Path(root.stdout.rstrip("\n"))
    status = subprocess.run(["git", "status", "--porcelain=v1", "--no-renames", "-zuall"],
                            cwd=base, capture_output=True, timeout=30, env={**os.environ, **env} if env else None)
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


def snapshot_against_commit(cwd: Path, commit: str) -> Snapshot:
    """Measure working tree changes with a fresh index, independent of the worker's index flags."""
    with tempfile.TemporaryDirectory() as tmp:
        env = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
        _git(cwd, "read-tree", commit, env=env)
        state = snapshot(cwd, env=env)
        if state is None:
            raise RuntimeError("The worker directory is no longer a Git worktree.")
        return state


def changed_files(cwd: Path, before: Snapshot) -> list[str]:
    after = snapshot(cwd)
    if after is None:
        raise RuntimeError("The worker directory is no longer a Git worktree.")
    return [f"{after[path][0] if path in after else '  '} {path}"
            for path in sorted(before.keys() | after.keys()) if before.get(path) != after.get(path)]
