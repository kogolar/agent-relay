"""Facts that the runner measures about the code a base_from consumer inherits (ADR-0024)."""
from __future__ import annotations

import json
from fnmatch import fnmatchcase
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
from typing import Any, NamedTuple

from runtime_state import Snapshot, changed_files, snapshot_against_commit

# Counts against the shared context limit of workflow.CONTEXT_LIMIT, next to the upstream block.
FACTS_LIMIT = 3000
MAX_COMMAND_CHARS = 300
FACTS_HEADING = "Runner-checked facts (measured by the runner with Git and the check command, not reported by a worker)"
# Room for the two lines that say how many entries were left out.
_OMISSION_RESERVE = 400


class FileChange(NamedTuple):
    status: str
    path: str
    old_path: str | None = None


class BaseFacts(NamedTuple):
    source: str
    base_commit: str
    input_commit: str
    snapshot_commit: str
    changes: list[FileChange]
    check_command: list[str]
    check_passed: bool
    check_exit: int | None
    # None when the source gave no report, so there was nothing to compare.
    unmentioned: list[str] | None


def parse_name_status(raw: bytes) -> list[FileChange]:
    """Parse `git diff --name-status -z`. A rename or copy has the old path first."""
    fields = [os.fsdecode(field) for field in raw.split(b"\0")]
    if fields and fields[-1] == "":
        fields.pop()
    changes = []
    index = 0
    while index < len(fields):
        status = fields[index]
        if status[:1] in ("R", "C"):
            if index + 2 >= len(fields):
                raise ValueError("Truncated rename in git diff output.")
            changes.append(FileChange(status, fields[index + 2], fields[index + 1]))
            index += 3
        else:
            if index + 1 >= len(fields) or not status:
                raise ValueError("Truncated entry in git diff output.")
            changes.append(FileChange(status, fields[index + 1]))
            index += 2
    return changes


def read_changes(cwd: Path, old: str, new: str) -> list[FileChange]:
    result = subprocess.run(["git", "diff", "--no-ext-diff", "--name-status", "-z", "-M", old, new, "--"],
                            cwd=cwd, capture_output=True, timeout=30, env={**os.environ, "LC_ALL": "C"})
    if result.returncode:
        raise RuntimeError(f"Cannot list the changes between {old} and {new}.")
    return parse_name_status(result.stdout)


MAX_PATH_PATTERNS = 100
MAX_PATTERN_CHARS = 500


def parse_path_rules(field: str, value: object, graph: dict[str, list[str]]) -> dict[str, list[str]]:
    if not isinstance(value, dict) or not value:
        raise ValueError(f"{field} must be an object that maps step IDs to lists of globs.")
    rules = {}
    for step, patterns in value.items():
        if step not in graph:
            raise ValueError(f"{field} names an unknown step: {step}.")
        if (not isinstance(patterns, list) or not 1 <= len(patterns) <= MAX_PATH_PATTERNS
                or not all(isinstance(pattern, str) and 1 <= len(pattern) <= MAX_PATTERN_CHARS
                           and pattern.isprintable() and "\\" not in pattern and ":" not in pattern
                           and all(part not in ("", ".", "..") and ("**" not in part or part == "**")
                                   for part in pattern.split("/")) for pattern in patterns)):
            raise ValueError(f"{field} of {step} must contain 1 to {MAX_PATH_PATTERNS} repository-relative "
                             f"globs of at most {MAX_PATTERN_CHARS} characters. Use ** as a full path component.")
        rules[step] = list(dict.fromkeys(patterns))
    return rules


def matches_path(path: str, pattern: str) -> bool:
    parts, globs = path.split("/"), pattern.split("/")

    positions = {0}
    for component in globs:
        if component == "**":
            positions = set(range(min(positions), len(parts) + 1))
        else:
            positions = {i + 1 for i in positions if i < len(parts) and fnmatchcase(parts[i], component)}
        if not positions:
            return False
    return len(parts) in positions


def path_guard_head(cwd: Path) -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=cwd,
                              capture_output=True, text=True, timeout=10, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        raise ValueError("Path rules need a Git repository with a HEAD commit.") from None


def path_guard_result(guard: dict[str, Any], cwd: Path, old_commit: str, new_commit: str = "HEAD",
                      *, before: Snapshot | None = None, fresh_before: Snapshot | None = None) -> dict[str, Any]:
    """Use Git paths measured by the runner for a worker or its verified snapshot."""
    try:
        paths = {item[3:] for item in changed_files(cwd, before)} if before is not None else set()
        if fresh_before is not None:
            after = snapshot_against_commit(cwd, old_commit)
            paths.update(path for path in fresh_before.keys() | after.keys() if fresh_before.get(path) != after.get(path))
        for change in read_changes(cwd, old_commit, new_commit):
            paths.add(change.path)
            if change.old_path is not None:
                paths.add(change.old_path)
        protected = sorted(path for path in paths if any(matches_path(path, rule) for rule in guard["protected_paths"]))
        allowed = guard["allowed_paths"]
        outside = sorted(path for path in paths if allowed and not any(matches_path(path, rule) for rule in allowed))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return {**guard, "status": "error"}
    return {**guard, "status": "failed" if protected or outside else "passed",
            "protected_violations": protected, "outside_allowed_paths": outside}


def _mentioned(text: str, name: str) -> bool:
    # A name inside a longer path or file name does not count: "a.py" is not in "data.py" or "a.pyc".
    return re.search(r"(?<![\w./\\-])" + re.escape(name) + r"(?![\w/\\-]|\.\w)", text) is not None


def unmentioned_files(changes: list[FileChange], report: dict[str, list[str]]) -> list[str]:
    """Changed paths that no report item names by full path or by file name.

    It matches text, so it can miss a file (a shared file name) and over-report one (a path in other words).
    """
    text = "\n".join(item for items in report.values() for item in items)
    found = []
    for change in changes:
        names = {change.path, PurePosixPath(change.path).name}
        if change.old_path is not None:
            names |= {change.old_path, PurePosixPath(change.old_path).name}
        if not any(_mentioned(text, name) for name in names):
            found.append(change.path)
    return found


def _change_line(change: FileChange) -> str:
    # JSON strings keep a path with a newline or a quote on one line.
    path = json.dumps(change.path, ensure_ascii=False)
    if change.old_path is None:
        return f"{change.status} {path}"
    return f"{change.status} {json.dumps(change.old_path, ensure_ascii=False)} -> {path}"


def _take(lines: list[str], budget: int) -> list[str]:
    taken = []
    for line in lines:
        if len(line) + 1 > budget:
            break
        taken.append(line)
        budget -= len(line) + 1
    return taken


def render_facts(facts: BaseFacts) -> str:
    command = shlex.join(facts.check_command)
    if len(command) > MAX_COMMAND_CHARS:
        command = command[:MAX_COMMAND_CHARS - 3] + "..."
    result = "passed" if facts.check_passed else "failed"
    head = [
        FACTS_HEADING,
        f"base_from: {facts.source}",
        f"base_commit: {facts.base_commit} (HEAD when the workflow started)",
        f"source_input_commit: {facts.input_commit} (where {facts.source} started)",
        f"snapshot_commit: {facts.snapshot_commit} (the checked code of {facts.source}; your checkout starts here)",
        f"check of {facts.source}: {command} {result}, exit code {facts.check_exit}",
        f"changed_files ({len(facts.changes)}, from git diff --name-status {facts.input_commit} {facts.snapshot_commit}):",
    ]
    report_lines = []
    if facts.unmentioned is None:
        report_lines.append(f"report check: {facts.source} gave no report, so the runner compared nothing.")
    warnings = [f"warning: {facts.source} changed {json.dumps(path, ensure_ascii=False)}, but its report does not "
                "mention it." for path in facts.unmentioned or []]
    budget = FACTS_LIMIT - len("\n".join(head + report_lines)) - _OMISSION_RESERVE
    # Warnings come first in the budget: they are the facts that the report does not give.
    shown_warnings = _take(warnings, budget)
    budget -= sum(len(line) + 1 for line in shown_warnings)
    changes = [_change_line(change) for change in facts.changes]
    shown_changes = _take(changes, budget)
    lines = head + shown_changes
    if len(shown_changes) < len(changes):
        lines.append(f"... {len(changes) - len(shown_changes)} more changed files. Run the git diff above to see all.")
    lines += report_lines + shown_warnings
    if len(shown_warnings) < len(warnings):
        lines.append(f"... {len(warnings) - len(shown_warnings)} more changed files that the report does not mention.")
    block = "\n".join(lines)
    if len(block) > FACTS_LIMIT:
        # Only a very long step ID can do this. The rules for step IDs keep them short.
        raise ValueError(f"The facts block has {len(block)} characters. The limit is {FACTS_LIMIT}.")
    return block
