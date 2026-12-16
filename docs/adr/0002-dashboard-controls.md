# ADR-0002 Operate jobs from the local dashboard

- **Date** 2026-12-14
- **Status** Accepted
- **Decider** Codex

## Context

Users can inspect job history in the browser. Recording a review decision requires a separate terminal command.

## Decision

Add POST actions for job decisions. Check the loopback host, exact origin, and a per-server request token before changing state. Reuse the runner's job locks and state checks. Build command forms from the CLI parser. Run only the commands allowed by the dashboard policy. Show a quoted terminal command for operations that need a terminal or unrestricted input.

## Alternatives rejected

An HTTP endpoint that accepts arbitrary shell commands would bypass the runner's command and option checks. A separate set of form definitions would drift from the CLI parser.

## Why

Users can record decisions from the job they reviewed. The browser requests named operations. The existing runner remains responsible for executing them.

## Consequences

No job record migration is required. The dashboard can show command exit status without retaining prompts or raw output. Raw logs and destructive removal remain terminal operations. To roll back, remove the POST routes and the browser command controls.
