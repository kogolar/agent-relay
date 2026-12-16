# ADR-0008 Live job dashboard

- **Date** 2026-12-14
- **Status** Accepted
- **Decider** Codex

## Context

An HTML export shows job state at one point in time. Users need to follow local jobs while they run.

## Decision

Add a local HTTP mode to the dashboard. Bind the server to the loopback address. Poll a dashboard view that contains job metadata. Store status and phase changes as structured activity in each job record. Use the existing job lock and atomic write.

## Alternatives rejected

Repeated HTML exports require a manual refresh. A shared remote service would send local job information off the computer. Raw subprocess output can contain credentials and other sensitive data.

## Why

The browser can follow a job that started before the dashboard. The activity log uses fields that the orchestrator controls. The Python standard library supplies the HTTP server. See the [Python HTTP server documentation](https://docs.python.org/3/library/http.server.html).

## Consequences

The live view runs until the user stops the dashboard command. Older records show their latest recorded state. The HTML export and terminal views remain available. The activity field is optional. Older readers can still read job records. To roll back, remove the live mode and stop writing the optional field.
