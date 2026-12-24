# ADR-0026 Retry a workflow step when a verification check fails

- **Date** 2026-12-20
- **Status** Proposed
- **Decider** User asked for the feature on 2026-12-20. Claude chose the design, and the user approved the plan.
- **Plan** [2026-12-20-workflow-step-retries](../superpowers/plans/2026-12-20-workflow-step-retries.md)

## Context

- `dispatch` can retry: `--max-attempts 2` or `3` starts another attempt after a check exit code 1. The default is one attempt.
- A `parallel` workflow step ran one worker and one check. A failed check ended the step, and its dependents were skipped. The user had to run the whole workflow again.
- Runners ignore unknown step fields. Runners from 1.7.0 reject unknown fields of the jobs object (ADR-0025).

## Decision

1. **Field.** A new jobs-object map `"max_attempts": {"<step>": 1 to 3}`. A step that is not listed has one attempt.
2. **Conditions.** The step must have `verify`. A step whose result other steps read (`results_from` source) can use the field (#48).
3. **Trigger.** A failed check can start another attempt. This applies to `verification_failed` from the step's own check and `upstream_check_failed` from an earlier step's check (#49). The retry note names the earlier step and includes only the recognized test names or diagnostic codes. (Changed by [ADR-0037](0037-failure-output-in-retries.md): the retry also gets redacted check output.) `verification_setup`, `snapshot_rejected` and worker failures stop the step. The runner does not infer a regression from a setup error.
4. **Attempt.** By default the same provider, model and effort. The jobs-object boolean `"retry_escalation": true` opts in to the dispatch escalation sequence (#50) for steps with `task_type`, more than one attempt, no model pin and no explicit session to resume. The first attempt keeps the original step route. Each retry selects an unused eligible route, or keeps its current route when none remain. Provider-specific options limit escalation to that provider. A Claude budget cap requires a route with native cost-cap support. Routes preserve read-only status, independent review rules, quota, required capabilities and provider policy. A different provider or model starts a fresh session. The same tree as the last attempt, with no new worktree. The runner resumes the session when it is resumable and then sends only the retry note, with no skills. Else it sends the original prompt and the note. The note is the same as for `dispatch` (`retry_instruction`). Each producer attempt includes the schema and the instruction for a complete result, also for a resumed session. The result sink holds only the latest attempt’s result.
5. **Stops.** Before another attempt, the runner stops on a routing configuration error (`retry_routing_error`), cancel (`cancelled`), a tripped provider breaker or a quota error (`provider_stopped`), the same failure output from the same check as before (`repeated_failure`), or the step's `max_budget_usd` (`budget_exceeded`, or `usage_unknown` when the cost is not known).
6. **Record.** Between attempts the status is `retry_pending`. The record and the row keep all attempts in `attempts`. The approval wait is not repeated. A `base_from` producer gets a new snapshot for each attempt, so its consumers start from the attempt that passed.

## Alternatives rejected

- *A field on each step.* An older runner would ignore it without an error and run the step once.
- *Automatic model escalation for every step.* This would change the model chosen by the workflow author. Escalation requires explicit opt-in and keeps model pins.

## Why

The same rules as `dispatch` keep one model of retries for users and for the code. A top-level field keeps the version gate of ADR-0025: an older runner refuses the workflow instead of running it with fewer attempts.

## Consequences

- A step with `max_attempts` can cost up to three times as much. `max_budget_usd` limits this.
- The step's `timeout` applies separately to each worker attempt and its check. Without a timeout, the worker has no time limit and each check has a limit of 7200 seconds. Earlier checks use their original step's timeout. A workflow step has no total deadline. A separate total step limit is deferred until a design can define how it treats queue time, approval waits and earlier checks. For now, the per-process limits, retry count and cancellation control the run time.
- A step without a worktree holds the workspace for all its attempts.
- Each check of a `base_from` producer creates a check tree. A retried producer leaves one more tree for each attempt.
- `max_attempts` needs runner 1.10.0 or newer. Runners 1.10–1.12 support only retries of the step’s own check on non-producers. Result producer retries, upstream check retries and `retry_escalation` need runner 1.13.0 or newer. Older runners reject `retry_escalation`.
- Provider totals count steps by their final provider and attribute usage to the provider that ran each attempt.
