# ADR-0031 Reserve a dollar budget across a workflow

- **Date** 2026-12-21
- **Status** Accepted
- **Related issue** #12

## Context

Steps can start at the same time. Only Claude supports a dollar cap at the provider. The runner receives a reported cost from some providers and estimates costs from reported tokens for others (ADR-0011). Some attempts report neither.

## Decision

- The optional jobs-object field `workflow_budget_usd` sets the total admission budget in US dollars. Every step must specify a positive `max_budget_usd` as its reservation. An older runner rejects the new jobs-object field.
- The scheduler reserves the full step allowance before it submits the step. It reserves it once for all attempts. It waits for active steps to settle if there is not enough budget to reserve a ready step.
- The runner settles each step when it finishes. It uses reported dollar costs first and estimates second. Both successful and failed attempts count. If an attempt has unknown cost, the charge is the greater of the reservation and the known spend. This includes errors during an attempted launch when the runner cannot tell if the worker started. A step skipped before an attempt costs zero.
- If no active step can release its reservation, a step that cannot reserve is skipped with `workflow_budget_reached`. Its dependents follow the usual prerequisite rules. Keep the existing per-step retry limits.
- The summary displays the total budget charge. The step record displays the total limit, its requested reservation, and its final charge. Estimates and unknown-usage charges must remain distinct from actual reported cost.

## Alternatives rejected

- Token budgets: models have different token prices, and some providers omit counters.
- Allow unknown usage to count as zero: a workflow could start every remaining step despite missing cost records.
- Always charge the full reservation: known unused allowance would be lost and stop otherwise affordable steps.
- Claim a hard spend cap: the runner cannot enforce this on providers that do not support one.

## Why

A reservation prevents already active steps from consuming the same remaining allowance. A conservative charge for unknown usage lets a user run mixed-provider steps with an explicit allowance. It also limits the risk of further spending when use is unknown.

## Consequences

This is an admission budget, not a hard billing cap. Actual spend can exceed the reservation, particularly for Codex or Gemini. The runner stops further launches as soon as the settled balance cannot cover another reservation. A step that waits for approval also holds its reservation until it ends. Existing workflows without a budget have unchanged behavior.
