# ADR-0013 VS Code extension: how it learns about job changes

- **Date** 2026-12-16
- **Status** Accepted
- **Decider** Claude

## Context

The Jobs view started `orchestrator_job.py jobs` every 3 seconds while the view was visible. It did not update when the view was hidden, so it could not drive a status bar item or completion alerts. The runner has no log stream for orchestrator jobs. It has `watch <job_id>`, which prints the job record each time it changes, and each record has an `activity` timeline.

## Decision

- The runner CLI stays the only source of job data. The extension never parses files in the cache folder.
- The extension watches `$AGY_ORCHESTRATOR_CACHE_DIR/jobs` (default `~/.cache/agy-orchestrator/jobs`) with `fs.watch`. A change event only starts a debounced `jobs` call.
- Polling continues as a fallback: 3 s when a job is active and the view is visible, 10 s when a job is active, 30 s when no job is active.
- "Show Logs" streams `watch <job_id>` into an output channel and prints new `activity` entries and attempt results.

## Alternatives rejected

- Read job JSON files directly: faster, but it duplicates the runner's record format and validation in JavaScript.
- Keep fixed 3 s polling for all states: it starts a Python process 20 times a minute even when nothing runs.
- Show worker transcripts: the runner records them only with `--full-output`, and it does not stream them.

## Why

The runner owns the job record format. The watcher removes most of the delay, and polling covers platforms or folders where `fs.watch` fails.

## Consequences

- The extension and the runner must use the same `AGY_ORCHESTRATOR_CACHE_DIR`. The README already says this.
- "Logs" show state changes and attempt results, not model output.
