# ADR-0009 Local workflow coordination

- **Date** 2026-12-14
- **Status** Accepted
- **Decider** Codex

## Context

Parallel jobs can depend on earlier results. A supervisor needs to see progress without sending local state to another service.

## Decision

Validate a dependency graph before launch. Release a dependent job after all prerequisites succeed. Keep worktrees separate. Pass only explicit context fields. Run an optional baseline in the actual worker directory under the same controller. Build terminal and standalone HTML reports from local records.

## Alternatives rejected

A web server adds a long-running process. Automatic branch integration can combine unreviewed changes. Sending whole provider transcripts increases context use.

## Why

The current scheduler and job store already support local coordination. An offline HTML report works without an additional dependency.

## Consequences

Existing parallel specifications work without dependency fields. A dependency controls execution order. It does not merge worktrees. Omit the new options to use the previous workflow.
