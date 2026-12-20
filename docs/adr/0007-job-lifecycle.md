# ADR-0007 Local job lifecycle

- **Date** 2026-12-14
- **Status** Accepted. [ADR-0022](0022-dashboard-job-text.md) changes the rule for prompts: the runner saves the prompt and the final answer in a separate file for the dashboard. Job records still leave them out.
- **Decider** Codex

## Context

A late launch failure can hide completed work. Concurrent editors can change the same checkout.

## Decision

Store one versioned JSON snapshot per foreground job in the local cache. Update it atomically at each transition. Use a file lock to identify an active controller and a separate lock for each editing worktree. The controller handles cancellation of its own process group. Keep prompts, verifier commands and transcripts out of job history. Recovery requires fresh instructions and a trusted check.

## Alternatives rejected

A database and a permanent scheduler add installation and recovery work. Saving commands for automatic replay can repeat side effects.

## Why

The existing runner uses local JSON and POSIX locks. A stable job ID lets the supervisor inspect incomplete work after a restart.

## Consequences

Controllers must share a cache to coordinate. Detached provider sessions use their own lifecycle. Existing session and metrics records need no migration. Earlier runners ignore the jobs directory. Finish active jobs before rolling back.

## Attempt timeout metadata

New foreground job records include `timeout_seconds` and `timeout_source`. The value is the worker limit per attempt. A null value means no worker limit. The source is `cli`, `saved_setting`, `jobs_spec`, or `default`. Older records omit both fields, so their limit is unknown. A separate `max_job_seconds` can stop all attempts sooner. The timeout metadata does not change execution or need a cache migration.
