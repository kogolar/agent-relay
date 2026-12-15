# ADR-0010 Routing evidence

- **Date** 2026-12-14
- **Status** Accepted
- **Decider** Codex

## Context

The runner has local preferences and attempt counts. Jobs differ in difficulty and risk. Attempts from unrelated jobs cannot show which model performs better on the same work.

## Decision

Keep balanced routing as the default. Apply eligibility checks before ranking candidates. Store benchmark summaries separately from ordinary usage. Use an explicit benchmark ID for a ranking adjustment. Compare the same task, risk, complexity and effort across at least five distinct cases. Keep an explicit model pin and the supervisor reserve in force.

## Alternatives rejected

Automatic ranking from all local runs mixes different tasks and retries. Remote scoring needs another provider call.

## Why

Matched cases give a reproducible comparison. A minimum sample size limits changes from one result. Verification is separate from supervisor acceptance.

## Consequences

The runner keeps existing job and metric files. New job fields are optional. Omit the benchmark ID to return to static ranking. Existing runners ignore benchmark records.
