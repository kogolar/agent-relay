# ADR-0025 Carry manual checks to the summary, and let a workflow step wait for the user's approval

- **Date** 2026-12-20
- **Status** Proposed
- **Decider** User (the version gate, the approval surfaces and the timeout were chosen on 2026-12-20)
- **Issues** #37, #38
- **Changes** ADR-0019 §10 (the dashboard can now approve or reject a waiting step)

## Context

- `verify` accepts only a command. A check that only a person can do had no place in the jobs file, so users lost such checks or wrote fake commands (#37).
- `schedule` starts a step as soon as every prerequisite is `ok`. A user could not stop a chain to look at a step before the next step builds on it (#38).
- Runners ignore unknown step fields, so a new step field fails open on an older runner. Runners up to 1.6.0 reject the jobs object form. Runners 1.7.0 and 1.8.0 reject unknown jobs object fields (ADR-0023).
- ADR-0019 §10 keeps `parallel` a terminal command. The dashboard already records `accept`, `reject` and `cancel` for a job.

## Decision

1. **Jobs object maps.** Three new jobs object fields, keyed by step ID: `"manual_checks": {"<step>": ["<check>", ...]}`, `"approve_before": ["<step>", ...]` and `"approval_timeout_minutes": <int>`. Older runners reject them, so no runner drops them without an error.
2. **Manual checks.** 1 to 20 one-line checks per step, each 1 to 500 printable characters. Duplicates are dropped. The runner never runs them or marks them as passed. The dry run, the step record, the step row and the summary (`manual_checks`, with `"run_by_relay": false` and the step status) list them.
3. **Approval wait.** A step in `approve_before` must have `depends_on`. When the scheduler releases the step, the step gets the new active status `awaiting_step_approval` and an `approval` record (prerequisites, time, timeout, and the manual checks of the prerequisites as a checklist). The runner prints the approve and reject commands on stderr. The wait comes before the workspace queue, so a waiting step holds one worker slot but not the workspace.
4. **Decisions.** `approve-step <job ID>` lets the step start. `reject-step <job ID> --reason TEXT` skips it with `approval_rejected`. The reason is required, one line, 1 to 500 characters. The decision goes to a `<job>.approval` file, created with a hard link so that the first decision wins and the file is always complete. The runner holds the record lock, so only the runner writes the record. A file that is not valid counts as a rejection (fail closed). **Cancel** ends the wait with `cancelled`.
5. **Timeout.** Default 60 minutes, settable from 1 to 1440. At the timeout, the step is skipped with `approval_timeout`.
6. **Surfaces.** The CLI, the live dashboard and the VS Code extension can approve or reject a waiting step. The record keeps the source (`cli` or `dashboard`; the extension runs the CLI). The dashboard still cannot start `parallel`. The terminal dashboard and the HTML snapshot only show the status. The HTML snapshot shows no checks and no reasons.

## Alternatives rejected

- *Step fields with a `min_runner_version` gate.* More data stays on the step, but users must write a version string, and the runner must enforce the gate field.
- *Step fields that fail open on older runners.* An older runner would start a step that needs approval.
- *Approval only in the CLI.* The user chose the dashboard and the extension too, because the dashboard is where users look first.
- *No default timeout.* Every jobs file with an approval would need one more field.
- *Release the worker slot while a step waits.* It needs a second queue in `schedule`. One slot per waiting step is a known, documented cost.

## Why

Checks that only a person can do stay visible and are never shown as passed. A risky chain can stop for a real decision, and every runner either honors the gate or refuses the jobs file.

## Consequences

- New output keys: `manual_checks`, `approve_before`, `approval_timeout_minutes`, and the per-step `manual_checks`, `needs_approval` (dry run) and `approval`.
- New stop reasons: `approval_rejected` and `approval_timeout`. New status: `awaiting_step_approval`.
- A click in the local dashboard can now let a waiting step start. The dashboard keeps its token, origin and same-site checks. The step runs only the prompt and `verify` of the jobs file that the user started in the terminal.
- Runner 1.9.0. The cache format stays 1, because all record fields are new and optional. Older dashboards show the new status as text.
- **Rollback:** revert the commits and remove the three fields from the jobs objects.
