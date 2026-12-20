# ADR-0027 Explicitly skip a dispatch check

- **Date** 2026-12-21
- **Status** Accepted

## Context

Some work has no repeatable local test. An empty verifier is invalid. The command `true` alone gives a misleading verified result.

## Decision

Add `--skip-check` to dispatch and plan commands. Require the no-op sentinel `["true"]` and limit the plan to one attempt. Do not execute a verifier. Keep the final job status `awaiting_acceptance` when the worker succeeds. Record `verification_skipped: true`, `verified: false` and `verification_expected: false` for an attempt. The extension saves the explicit skip selection per folder. Existing jobs and explicit verifier commands keep their behavior.

## Consequences

The command returns zero for a successful worker with an explicitly skipped check. A worker failure still gives a failure exit code. The baseline option cannot be used with a skipped check. A person reviews the result before acceptance. A runner that predates this flag rejects it.
