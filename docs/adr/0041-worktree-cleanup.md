# ADR-0041 Remove selected worktrees of finished jobs

- **Date** 2026-12-22
- **Status** Accepted. The user approved it on 2026-12-24 (#39).

## Context

Relay retains worker and check worktrees for inspection. Git keeps snapshot commits reachable through worktree heads after Relay removes the temporary workflow refs. Users need an explicit way to reclaim disk space (#39) while retaining the snapshots required for a restart (#40).

## Decision

1. `worktrees list` reports registered detached Git worktrees that are direct children of the configured Relay worktree cache. It shows any associated job records, the age and the path. An orphan tree has a null job ID and status.
2. `worktrees remove <path-or-basename> ...` accepts only explicitly selected paths. Relay requires a known foreground owner in the same repository and a finished state for every record that uses the worktree. A pending acceptance decision must be recorded first. Relay checks the complete selection before removal. A damaged record stops cleanup.
3. Relay checks registration with Git and rejects symbolic links and paths outside the cache. It holds the workspace and associated job record locks during the operation. Only Git removes the worktree. Tracked, untracked and ignored changes require `--force-dirty`. An assume-unchanged or skip-worktree index flag also requires confirmation, because Git can hide edits. Git's own checks remain in effect.
4. New foreground jobs record all worktree allocations, including the check trees of failed retry attempts. All foreground cache worktree users take the workspace lock, including restricted workers. A failure reviewer ([ADR-0038](0038-failure-diagnosis.md)) uses the lock of its waiting parent job. A detached background session records a marker before launch. The foreground cleanup command refuses that tree because it cannot confirm the detached session's lifecycle locally.
5. Existing records keep their format. Legacy trees with unproved ownership are list-only. Stop older runners before using cleanup because old runners may use the cache without the new lock and background marker rules.

## Alternatives rejected

- Automatic expiry or removal changes the retention guarantee and can discard snapshots required for recovery.
- Direct directory deletion leaves stale Git worktree metadata.
- Removing unowned trees from the cache assumes their origin and active state.

## Why

Explicit selection and Git registration let users clean inspected worktrees while preserving their working checkout. Existing locks coordinate foreground operations and the background marker prevents uncertain cleanup.

## Consequences

Removing the last worktree that holds a snapshot commit can make the commit unreachable. A later Git garbage collection can make a restart from that commit impossible. Job records remain for inspection, even after removal. No worktree expires automatically. Background markers conservatively leave those trees to provider-managed cleanup.
