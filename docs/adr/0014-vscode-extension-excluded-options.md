# ADR-0014 VS Code extension: runner options left out on purpose

- **Date** 2026-12-16
- **Status** Accepted
- **Decider** Claude

## Context

The improvement plan for the VS Code extension listed a Git worktree option, an empty check command, and a dashboard inside VS Code.

## Decision

- Do not offer `dispatch --worktree`.
- Do not offer an empty check command.
- Keep the dashboard in the external browser.

## Alternatives rejected

- Offer `--worktree`: `prepare_tree` creates the worktree in `$AGY_ORCHESTRATOR_CACHE_DIR/worktrees/`, outside the open workspace. The runner runs the checks and the retries there. But the extension opens changed files only inside the open workspace folders, on purpose, so it could not show the diffs of such a job.
- Send `[]` as the check: `verification.py` rejects an empty `--verify-json`.
- Open the dashboard in Simple Browser: Simple Browser shows the page in an iframe. The dashboard sends `frame-ancestors 'none'`, which blocks it. The dashboard has a command panel that runs runner commands, so allowing frames would add a clickjacking risk.

## Why

Each of these options would give wrong results, fail in the runner, or weaken a security header.

## Consequences

- Worktree jobs need their own design: how the extension shows a worktree outside the workspace, and how you bring its changes back.
- The [2026-12-21 frame policy decision](../decisions/Codex/2026-12-21-external-dashboard.md) keeps the dashboard in the external browser.
- ADR-0020 opens worktree jobs through **Open Worktree**.
