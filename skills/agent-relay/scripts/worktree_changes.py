"""Inspect and transfer a finished Relay worktree without changing a Git index or branch."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path, PurePosixPath
import re
import subprocess
from typing import Any, Iterator
from uuid import uuid4

from job_state import ACTIVE, Job, workspace_root
from runtime_state import (_git, _is_secret_path, _reject_submodule_changes, _tree_entries, get_cache_dir,
                           snapshot_worktree, workflow_ref)

_COMMIT = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
_FILE_LIMIT = 1024 * 1024


def worktree_paths(job: dict[str, Any]) -> tuple[Path, Path, str, str]:
    if not isinstance(job.get("status"), str) or job["status"] in ACTIVE:
        raise ValueError("Wait for the worktree job to finish before inspecting its changes.")
    origin_path, tree_path = job.get("origin_cwd"), job.get("cwd")
    if not all(isinstance(value, str) and Path(value).is_absolute() for value in (origin_path, tree_path)):
        raise ValueError("The job does not have a Relay worktree.")
    origin = Path(origin_path).resolve()
    tree = Path(tree_path).resolve()
    cache = get_cache_dir() / "worktrees"
    if tree == origin or not tree.is_relative_to(cache) or tree == cache:
        raise ValueError("The job does not have a Relay worktree.")
    if not origin.is_dir() or not tree.is_dir() or workspace_root(tree) != tree:
        raise ValueError("The Relay worktree is no longer available.")
    root = workspace_root(origin)
    if root == tree:
        raise ValueError("The job does not have a separate original repository checkout.")

    def common(directory: Path) -> Path:
        return (directory / _git(directory, "rev-parse", "--git-common-dir").rstrip("\n")).resolve()
    listed = _git(root, "worktree", "list", "--porcelain", "-z").split("\0")
    if common(root) != common(tree) or not any(
            Path(entry[9:]).resolve() == tree for entry in listed if entry.startswith("worktree ")):
        raise ValueError("The job worktree is outside its original repository.")
    base, input_commit = job.get("base_commit"), job.get("input_commit")
    if not all(isinstance(value, str) and _COMMIT.fullmatch(value) for value in (base, input_commit)):
        raise ValueError("This job does not record its original commits. Open its worktree to inspect changes.")
    if subprocess.run(["git", "merge-base", "--is-ancestor", base, input_commit], cwd=root,
                      capture_output=True, timeout=10).returncode:
        raise ValueError("The worktree input commit is outside its recorded base history.")
    return root, tree, base, input_commit


@contextmanager
def worktree_snapshot(job: dict[str, Any], *, destination: Path | None = None) -> Iterator[tuple[Path, str, str]]:
    root, tree, base, input_commit = worktree_paths(job)
    if destination is not None and destination.resolve() != root:
        raise ValueError("The destination must be the original repository root.")
    ref = workflow_ref(uuid4().hex, job["job_id"])
    # The same locks that the runner uses for editors also protect source and destination.
    claim = Job()
    with claim.stack:
        claim.claim(root)
        claim.claim(tree)
        try:
            snapshot = snapshot_worktree(tree, input_commit, ref)
            # Include inherited changes, including deleted paths, in the safety checks.
            changed_paths = _git(root, "diff", "--no-renames", "--name-only", "-z", base, snapshot).split("\0")
            if any(_is_secret_path(path) for path in changed_paths if path):
                raise ValueError("The worktree changes include a path that looks like a secret file.")
            _reject_submodule_changes(_git(root, "diff", "--no-renames", "--raw", "-z", base, snapshot))
            yield root, base, snapshot
        finally:
            _git(root, "update-ref", "--no-deref", "-d", ref)


def _read_blob(root: Path, commit: str, file: str) -> str:
    entries = _tree_entries(_git(root, "ls-tree", "-r", "-z", "--full-tree", commit, "--", f":(literal){file}"))
    if file not in entries:
        return ""
    mode, blob = entries[file]
    if mode == "160000":
        raise ValueError("A submodule cannot be opened in a text diff.")
    if int(_git(root, "cat-file", "-s", blob).strip()) > _FILE_LIMIT:
        raise ValueError("This file is too large for a text diff. Open the worktree to inspect it.")
    data = subprocess.run(["git", "cat-file", "blob", blob], cwd=root, capture_output=True, timeout=10, check=True).stdout
    if b"\x00" in data:
        raise ValueError("This is a binary file. Open the worktree to inspect it.")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("This file does not use UTF-8. Open the worktree to inspect it.") from exc


def worktree_file(job: dict[str, Any], file: str) -> dict[str, str]:
    if (not file or "\0" in file or "\\" in file or PurePosixPath(file).is_absolute()
            or ".." in file.split("/") or _is_secret_path(file)):
        raise ValueError("Select a valid changed file in this job.")
    # Check the literal changed path before reading either version.
    with worktree_snapshot(job) as (root, base, snapshot):
        changes = _git(root, "diff", "--no-renames", "--name-only", "-z", base, snapshot).split("\0")
        if file not in changes:
            raise ValueError("The file is no longer changed in this worktree.")
        return {"before": _read_blob(root, base, file), "after": _read_blob(root, snapshot, file)}


def apply_worktree(job: dict[str, Any], destination: Path) -> dict[str, Any]:
    if job.get("status") not in ("completed", "awaiting_acceptance"):
        raise ValueError("Only a finished successful worktree job can transfer changes.")
    with worktree_snapshot(job, destination=destination) as (root, base, snapshot):
        # Git apply aborts on a conflict before it writes, without --reject or --3way.
        patch = subprocess.run(["git", "diff", "--binary", "--full-index", "--no-renames", "--no-ext-diff",
                                "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/", base, snapshot],
                               cwd=root, capture_output=True, timeout=60, check=True).stdout
        if not patch:
            return {"applied": False, "reason": "no_changes"}
        result = subprocess.run(["git", "apply", "--whitespace=nowarn", "-"], cwd=root, input=patch,
                                capture_output=True, timeout=60)
        if result.returncode:
            raise ValueError("Cannot apply the worktree changes. Resolve conflicting local changes first. "
                             + result.stderr.decode(errors="replace").strip())
    return {"applied": True}
