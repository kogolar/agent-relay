# ADR-0003 Browse local orchestrator records

- **Date** 2026-12-14
- **Status** Accepted. [ADR-0022](0022-dashboard-job-text.md) lets the dashboard show the content of a job's handoff packet when the user opens its section.
- **Decider** Codex

## Context

The live dashboard shows recent jobs and their activity. Users also need to find older jobs, inspect recorded choices, and see what the orchestrator keeps in its cache.

## Decision

Use the existing local HTTP service for a job explorer and a records view. Return an explicit set of fields for job details, benchmarks, sessions, and provider cooldowns. List handoff files and worktrees by name. Use the existing usage and performance reports. Keep review decisions as CLI commands.

## Alternatives rejected

Serving cache directories directly would expose prompts and diffs in handoff files. Copying these records into a database would require a second store and a way to keep both stores in sync.

## Why

The runner already owns all of the records. The browser only needs an index of jobs and the details of the selected job. A separate records request lets the browser load reports when the user opens that view.

## Consequences

Existing records work without a migration. The offline HTML export and terminal views remain available. The browser can show a handoff file name without opening the file. To roll back, restore the previous live page and remove the extra read routes.
