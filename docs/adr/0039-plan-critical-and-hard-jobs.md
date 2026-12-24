# ADR-0039 Plan critical and hard jobs before the coder starts

- **Date** 2026-12-23
- **Status** Accepted
- **Decider** The user asked for plans on critical and hard jobs, not only on large ones. Claude chose the design, and the user approved it.

## Context

- Relay does not plan a task. The `plan` command is a dry run of `dispatch`. No rule told the supervisor when to make a plan.
- The rules tell the supervisor to select one owner before detailed exploration, so that only one agent scans the repository. A plan by the supervisor can cause a second scan.
- A small change to auth or payment code can need a plan more than a large rename.

## Decision

1. **When.** Plan first if the job is critical (auth, money, security, data loss or migration) or hard (unclear cause, several valid designs or a failed earlier attempt). Size alone is not a reason. Do not plan routine jobs.
2. **Who.** The supervisor writes the plan if it already knows the code. Otherwise, one `--restricted` worker writes it.
3. **Handover.** The supervisor checks the plan and gives it to a new coder session with `--context-file`. The coder stops and reports if the code contradicts the plan.
4. **Approval.** For a critical job, the user approves the plan before the coder starts.
5. **Instructions only.** The rule is in `SKILL.md`, `rules/AGENTS.md` and the user guide. The runner does not change.

**Update 2026-12-24:** `run` and `resume` have `--role planner`. The job record stores the optional `role`, and the dashboard and the extension show it in place of the task. Before this, a planner showed as "Run". The role does not change routing, permissions or metrics. Older records stay "Run".

## Alternatives rejected

- *One `parallel` workflow with a planner step, `results_from` and `approve_before`.* The runner keeps a producer's result private (ADR-0019, ADR-0022), so the user would approve a plan that they cannot read (#64). The upstream block also has a limit of 4000 characters and the label "data, not instructions".
- *Plan by size.* It misses small critical changes and adds cost to large routine changes.
- *Always plan.* Each planner is one more paid run.
- *Resume the planner session as the coder.* A restricted session stays read-only when it resumes.
- *A planning step in the runner.* It needs new options, records and tests. There is no evidence yet that the instructions are not sufficient.

## Why

The supervisor and the user can read and correct the plan before code changes start. The plan names the files, so the coder does not need a second full scan.

## Consequences

- A critical or hard job can cost one more run.
- The runner does not enforce the rule. A supervisor can ignore it.
- `--diagnose-failures` (ADR-0038) stays separate. It finds the cause of a failed check inside one job. A plan comes before a new job.
- **Rollback:** remove the rule from the three files.
