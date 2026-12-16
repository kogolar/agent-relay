# ADR-0005 Dashboard model preferences by task

- **Date** 2026-12-14
- **Status** Accepted
- **Decider** Codex

## Context

Worker settings select defaults for direct commands. The router has its own model and reasoning preferences for each task type. A shared dispatch pin selects one model for all tasks.

## Decision

Store an optional model and effort pair for each task type in the active cache. Apply the pair to Route and the first routing decision in Plan and Dispatch. The preferred candidate must pass the same checks as other candidates. Explicit command preferences take precedence over task settings. A dispatch pin takes precedence over both.

## Alternatives rejected

Replacing every fallback model in the dashboard would require users to maintain a full routing policy. Treating a task setting as a pin would stop dispatch when one model is unavailable.

## Why

Users can choose a model for each task and still use the existing fallback rules. The dashboard resolves the task preferences into command arguments so the preview shows the values that the command will use.

## Consequences

Saved settings affect new routed commands. The built-in policy still provides fallbacks and retry candidates. Benchmark trials, recovery commands, and direct workers keep their existing model selection. To roll back, clear the task model and effort fields and save the settings before reverting the code.
