# ADR-0038 Restart a workflow from verified snapshots

- **Date** 2026-12-22
- **Status** Proposed. User approval required before implementation (#40).
- **Related** [ADR-0020](0020-verified-code-inheritance.md), [ADR-0019](0019-workflow-upstream-results.md), [ADR-0031](0031-workflow-budget.md), #39 and #40.

## Context

The runner pins one Git base per repository and deletes temporary workflow refs at the end of each run. Its check worktrees keep snapshot commits reachable. Job records contain step IDs and check results, but do not contain the complete execution specification or the private structured results of producers.

A restart must establish that an earlier result belongs to the same workflow specification and passed the required checks. It must preserve the original base and the restrictions on downstream work.

## Decision

1. `parallel --resume-from <workflow_id>` takes the original jobs specification with the same effective execution settings. It creates a new workflow ID and new job records. The new records link to the source workflow and to the source job of each reused step.
2. New workflows store a versioned manifest with a digest of the normalized effective execution specification, repository identities and pinned base commits, and the complete mapping of step IDs to job IDs. The manifest contains no prompts, check output or producer results. The runner compares the digest and validates all records before it starts a restart. Workflows without a manifest require a new run.
3. The first restart implementation supports workflows with Git worktrees and no explicit session continuation. Each reused successful step must have a passing check and a snapshot commit. The runner rejects a restart if the original pinned base or a required verified snapshot is unavailable, the source workflow is active or incomplete, or a rerun needs a private upstream result that the original controller no longer has. A successful step without a verified snapshot also stops the restart. The runner never substitutes an unverified commit or silently reruns a successful step.
4. Failed and skipped steps start fresh in new worktrees from the original base or the verified snapshot of their prerequisite. They use the normal path rules, approval checks, retry limits, quota checks and workflow budget. The user's explicit restart command authorizes a new workflow budget. Reused steps make no reservation and record no new provider usage.
5. The runner pins the required verified commits for the duration of the restart and deletes only the new run's refs at completion. Existing refs and job records remain historical. Worktree cleanup can remove a commit's last reachable reference. If Git subsequently removes that commit, a restart fails before any worker starts.

## Alternatives rejected

- Restart from current `HEAD`. It can change the code under previously verified results.
- Reconstruct a jobs file from old records. The records omit effective settings and task text.
- Store producer answers automatically. ADR-0019 keeps these private results in memory. Durable storage requires a separate decision and explicit authorization.
- Retain every workflow snapshot ref indefinitely. An explicit cleanup would no longer reclaim all abandoned objects.

## Why

A restart should reuse the code that the runner actually verified. The same specification and pinned base preserve the execution contract. A new approved run can resume work without bypassing a previously configured gate.

## Consequences

- Historical workflows cannot be restarted until they have the new manifest.
- Workflows with successful steps that lack verified snapshots, shared-workspace steps, or unavailable producer results require a complete new run.
- The user must keep the original jobs file. A specification change requires a new run.
- Git cleanup can make an old workflow unavailable for restart. No automatic retention is added.
- Implementation order: manifest and preflight in a new runner module, scheduler reuse in `workflow.py`, command and record integration in `orchestrator_job.py`, then integration tests in `test_workflows.py` and user documentation.
- Rollback: stop using `--resume-from`; the original workflow records, repository history and worktrees remain usable by normal workflows. The added manifest and link fields are optional metadata.
