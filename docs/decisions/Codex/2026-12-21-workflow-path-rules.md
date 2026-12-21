# Workflow path rules

## Context

Issue #55 requests opt-in path rules and a decision about retries after a violation.

## Decision

Use repository-relative globs in the jobs-object maps. Evaluate each attempt before verification. Also inspect the actual snapshot of a `base_from` source. Stop after a path violation without another attempt.

## Alternatives rejected

A per-step field could be ignored by an older runner. An automatic retry could continue from edits that already broke the user's scope rule.

## Why

The rule must use changes measured by the runner. The existing jobs-object version gate prevents silent loss of enforcement.

## Consequences

The author controls the permitted Git paths. The user must inspect and resolve violations before another run. The check covers net Git-visible changes. See [ADR-0036](../../adr/0036-workflow-path-guards.md) for the full design and limits.
