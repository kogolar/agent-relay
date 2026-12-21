# ADR-0023 Gate workflow steps with checks, and recheck earlier checks along a base_from chain

- **Date** 2026-12-20
- **Status** Proposed (Accepted after the real worker runs of the plan, Task 8)
- **Decider** User
- **Plan** [docs/superpowers/plans/2026-12-20-workflow-step-gates.md](../superpowers/plans/2026-12-20-workflow-step-gates.md)
- **Issues** #34, #41, #42, #43, #44, #22
- **Changes** ADR-0020 (a step without a worktree can now have `verify`)

## Context

- In `parallel`, a step starts when every prerequisite is `ok`. `ok` means that the worker ended without an error, plus a passed check if the step has `verify`. So an editing step without `verify` passes to its dependents unchecked.
- Before this change, `verify` needed a worktree label. A step without a worktree that edits the shared workspace could not have a check, so a user could avoid any gate if they removed the label (#41).
- A step in a `base_from` chain ran only its own check. In A → B → C, B could break A's test, and C still started from B's snapshot (#34).
- Runners up to 1.6.0 reject a top-level jobs value that is not an array. They ignore unknown step fields.
- Runners up to 1.6.0 stopped on every command when `settings.json` had a field that they did not know (#42).
- The dashboard only saves settings. It never starts `parallel` (ADR-0019 §10).

## Decision

1. **Warning, always on.** `parallel` lists each editing step that has dependents and no `verify` in `ungated_steps` (dry run and summary), and prints one warning per step on stderr. The run continues. An editing step is a step that is not read-only (`restricted`, a review task, Codex `sandbox: "read-only"`, or Claude `permission_mode: "plan"`), with or without a worktree.
2. **Strict mode, opt-in.** Strict mode rejects such a plan before any job record, ref or worker exists (exit 2). Sources, first one set wins: the `--strict-gates` / `--no-strict-gates` flag, the jobs object field `strict_gates`, the saved setting "Require checks between steps", then off. `--ignore-settings` drops the saved setting. The output field `strict_gates` names the source.
3. **Jobs object as a version gate.** `{"strict_gates": ..., "recheck_upstream": ..., "jobs": [...]}`. Unknown fields and values that are not booleans are rejected. The array form works unchanged.
4. **`recheck_upstream`, opt-in, jobs object only.** After a step's own check passes, the checks of its earlier `base_from` steps run again in the same tree, root first, and stop at the first failure. A failure gives `upstream_check_failed` and `verified: false`, so the `base_from` consumers are skipped with `base_unverified`. With the mode on, every step with `base_from` needs its own `verify`. Each record and row gets `upstream_checks` (step, passed, exit code, seconds). Failed check output goes only to `--out-dir` files (`<prefix>.upstream_check.stdout.txt` and `.stderr.txt`).
5. **Checks in the shared workspace (#41).** A step without a worktree can have `verify`. Its check runs in the step's directory while the step still holds the workspace lock. A read-only step without a worktree cannot have `verify`, because it does not hold the lock. `base_from` still needs worktrees.
6. **Older and newer settings (#42).** `load()` ignores saved fields that the runner does not know and prints one warning. `save()` stays strict.
7. **Labels (#44).** One rule: `true` or a non-blank name. A whitespace-only label, or a label that is not a boolean or a string, is rejected before launch.

## Alternatives rejected

- *Always require `verify` on editing steps with dependents.* It breaks existing jobs files, and users would add fake checks.
- *Require `verify` on every step with dependents.* Read-only steps would need fake checks.
- *A default verifier that the runner selects.* The runner cannot know the project's check.
- *A field on each step for strict gates or `recheck_upstream`.* Older runners ignore it and run without the gate (fail open).
- *"Any source that says on wins".* A user could not turn strict mode off for one run without dropping all settings. ADR-0004 gives the explicit flag priority.
- *Validate or start runs from the dashboard.* ADR-0019 §10.
- *Rerun earlier checks along `depends_on` too.* Without inherited code, A's check in B's tree tests code that B never had.
- *A CLI flag or a saved setting for `recheck_upstream`.* The choice belongs to the workflow.
- *For #41: reject shared-workspace editing steps in strict mode.* The user chose the option that lets such steps have a check, because it keeps the workflow shape and closes the gap.

## Why

Each check that a workflow earns should guard the later steps. The defaults do not change, so existing workflows keep working. The opt-in modes fail closed on older runners.

## Consequences

- The default behavior does not change, except for new warnings and new output keys (`ungated_steps`, `strict_gates`, `recheck_upstream`, `upstream_checks`).
- Existing workflows with editing shared-workspace steps now get warnings.
- A `verify` command of a shared-workspace step runs in the user's real directory. It can change files there.
- An earlier check runs in the later step's tree. The later step can change the files that the check runs, for example the tests. The ADR-0020 trust rule applies. A chain of n steps runs n × (n − 1) / 2 more checks.
- With `recheck_upstream`, a step that changes an earlier behavior on purpose fails until the earlier check changes too.
- A cancelled `base_from` source now gives its consumers `prerequisite_cancelled` (#22).
- Runner 1.6.0 and older stop with "Local settings are invalid" after a user saves the new setting. Runner 1.7.0 and newer only warn about unknown fields.
- The cache format stays 1.
- **Rollback:** revert the commits; change jobs objects back to arrays; reset "Require checks between steps" in the dashboard.
