# Workflow step gates Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Warn about each editing workflow step that later steps depend on but that has no `verify`, give users an opt-in strict mode that rejects such a plan before any worker starts, and give users an opt-in `recheck_upstream` mode that reruns the checks of the earlier steps of a `base_from` chain.

**Architecture:** Two pure functions in `workflow.py` find the ungated steps and resolve the strict mode from three sources. `cmd_parallel` calls them after it builds the plans and before the dry-run branch, so a rejection happens before any job record or worker exists. The saved setting uses the existing `orchestrator_settings.FIELDS` schema and the existing dashboard Settings form. The dashboard only saves the value. A third pure function, `base_chain`, lists the earlier steps of a `base_from` chain, and `verify_step` reruns their checks after the step's own check passes.

**Tech Stack:** Python 3 standard library (`unittest`, `argparse`, `graphlib`), vanilla JS in `dashboard_live.html`. No new dependencies.

**Spec:** The user request of 2026-12-20 (parts A, B, C and the constraints), plus gap 5 of the Reddit feedback ("checks add up along a chain", issue #34), approved by the user on 2026-12-20 with two decisions: one jobs-object switch, and earlier checks only in `base_from` chains. §0 below keeps the facts that the plan depends on.

## Global Constraints

- The default behavior does not change. Existing jobs files (a JSON array) work unchanged. Strict mode is off by default. `recheck_upstream` is off by default.
- `recheck_upstream` exists only as a field of the jobs object. It has no CLI flag and no saved setting.
- Earlier checks rerun only along `base_from` chains, never along `depends_on` alone.
- The dashboard only saves the setting. It never starts `parallel` and never runs a verifier (ADR-0019 §10).
- Steps that do not edit files are never flagged, and strict mode never rejects them. The docs never suggest `verify: ["true"]`.
- `base_from` keeps its own rule: its source needs `verify`, and a failed check skips the consumer with `base_unverified`.
- Follow existing patterns: `FIELDS` in `orchestrator_settings.py`, `ValueError` with an actionable message (exit code 2), `argparse.BooleanOptionalAction` like `--record-metrics`.
- Do not use the word "handoff" in new names. ADR-0019 §1 reserves it for failure recovery. New names use "gate".
- Runner 1.6.0 → 1.7.0. Cache format stays 1. Extension 1.4.1 → 1.5.0 (it bundles the runner).
- Put new logic in `workflow.py`, not in `cmd_parallel`, so issue #17 (extract workflow state from `cmd_parallel`) does not get harder.
- Test command: `python3 -m unittest discover -s skills/agent-relay/scripts -p 'test_*.py' -v`

## Review Focus

1. A typo in the top-level jobs object, for example `"strict_gate": true` or `"recheck_upstrem": true`. Expected: the runner rejects the file. It must not run without the gate. (Task 2 test `test_jobs_object_rejects_unknown_fields`.)
2. `"strict_gates": "true"` or `1`, and the same values for `recheck_upstream`. Expected: rejected, not read as on or off. (Task 2 test `test_jobs_object_needs_boolean_strict_gates`, Task 5 test `test_recheck_upstream_must_be_boolean`.)
3. A worktree step that is read-only (`restricted: true`, a review `task_type`, or `sandbox: "read-only"`). Expected: not flagged, and strict mode allows it. (Task 4 test `test_read_only_steps_are_exempt`.)
4. A whitespace-only `worktree` label (`"  "`). Expected: the same rule as `check_base_jobs` (no label), so not flagged. (Task 1 test `test_worktree_label_rule_matches_base_checks`.)
5. An invalid saved value (`"--strict-gates": "yes"`) sent by the dashboard. Expected: HTTP 400, nothing saved. (Task 6 test `test_dashboard_saves_strict_gates_and_starts_nothing`.)

---

## 0. Facts, assumptions and unknowns

### Facts from the code (verified on 2026-12-20, commit 71d79c4)

| Fact | Where |
| --- | --- |
| In `schedule()`, a step is released when every prerequisite has `ok`. `ok` means the worker ended with no error, plus a passed check if the step has `verify`. | `workflow.py:125-169`, `orchestrator_job.py:2551-2562` |
| `verify` needs a worktree label. `check_base_jobs` raises "Job X needs a worktree label." for a step with `verify` and no label. So a step without a worktree **cannot** have a check. | `orchestrator_job.py:2165-2168` |
| The label rule is: `True`, or a string that is not empty after `strip()`. But `cmd_parallel` uses plain truthiness (`if plan["worktree"]`), so `"  "` differs. | `orchestrator_job.py:2166`, `2313` |
| A step with no worktree and `restricted` false edits the shared workspace. The runner serializes such steps with a lock per workspace. | `orchestrator_job.py:2334-2336` |
| `restricted` is resolved after the plan loop, also from a saved session (`resume`) and from review task types. Read-only is `restricted or sandbox == "read-only"`. | `orchestrator_job.py:2289`, `2333`, `2598` |
| `load_jobs_spec` needs a non-empty JSON **array**. Every runner up to 1.6.0 rejects any other top-level value with "Jobs specification must be a non-empty JSON array." | `orchestrator_job.py:2196-2198` |
| Saved settings map to CLI flags through `FIELDS`. A field with an empty command tuple is not applied by `parse_args`. The worker model fields use this. | `orchestrator_settings.py:39-65`, `188-201` |
| `validate()` rejects unknown keys. So runner 1.6.0 stops with "Local settings are invalid" when `settings.json` has a key from 1.7.0. Runner 1.6.0 had the same effect for `--record-job-text`. | `orchestrator_settings.py:68-70`, `99-106` |
| The dashboard renders settings from `view()["fields"]`. Only `--max-workers` and `--record-metrics` go to the Execution group. | `dashboard_live.html:1185-1189` |
| `parallel` is not in the dashboard form catalogue, and a request for it gets HTTP 400. | `dashboard_commands.py:114`, `test_workflows.py:1218` |
| The VS Code extension never runs `parallel`, never reads jobs files, and never writes `settings.json`. Its bundled runner is generated at publish time (`vscode:prepublish`) and is ignored by Git. | `grep` in `vscode-extension/`, `.gitignore:28` |
| Dashboard tests live in `test_workflows.py` (there is no separate dashboard test file). | `test_workflows.py:1060-1450` |
| No open GitHub issue covers this work. #17, #18 and #20 are near it but different. | `gh issue list` |
| A step has at most one `base_from`, and a `base_from` source must have `verify`. So a `base_from` chain is a line, and every earlier step in it has a check. | `workflow.py:96-107`, `orchestrator_job.py:2169-2170` |
| A step in a `base_from` chain runs only its own check. If B breaks A's test, C still starts from B's snapshot. | `orchestrator_job.py:2460-2485` |
| For a producer, `verify_step` runs the check in a clean check worktree at the snapshot. For any other step, it runs the check in the step's own worktree. | `orchestrator_job.py:2460-2471` |
| `verify_in_tree` overwrites the last attempt record with the result of its check. A second call would replace the result of the first check. | `orchestrator_job.py:2218-2225`, `verification.py:88-102` |
| The scheduler skips a `base_from` consumer with `base_unverified` when its source is not `ok` or not `verified`. | `workflow.py:146-150` |
| `job_status` maps an unknown stop reason to `failed`. `check_failure` returns `verification_setup` for `ImportError` and `ModuleNotFoundError`, so a deleted module looks like a setup error. | `verification.py:38-63` |
| Printed and saved producer rows keep only `PUBLIC_PRODUCER_FIELDS`. Check output goes only to `--out-dir` files (`check_streams`), never into records. | `orchestrator_job.py:1087-1104`, `2416-2417`, `2580-2585` |
| `parallel` exits 1 when any step does not succeed. | `orchestrator_job.py:2714` |

### Assumptions (need your approval)

1. **"Edits files" = worktree label AND not read-only.** The request says "has a worktree label (so it edits files)". The code shows that a worktree step can be read-only (`restricted`, review task, `sandbox: "read-only"`). A check on an unchanged tree is a fake check. So the plan also exempts read-only worktree steps. This follows the rule "do not push users toward fake checks".
2. **"The plan" output = the summary JSON of a real `parallel` run** plus one warning line per step on stderr before launch. `parallel` has no separate plan command.
3. **Strict mode also rejects in `--dry-run`.** A dry run shows what a run would do, so a strict dry run fails the same way (exit 2).
4. **Dependents = any step that lists the step in `depends_on`.** `results_from` and `base_from` are subsets of `depends_on`. A `base_from` source always has `verify`, so it is never flagged.
5. **The dashboards and the extension need no change for `recheck_upstream`.** They show a stop reason as text: no label map in `dashboard_live.html`, `dashboard*.py` or `vscode-extension/src` names `base_unverified`. So `upstream_check_failed` shows without a change. They do not show `upstream_checks`. See #45.

### Unknowns and gaps

- **Steps that edit the shared workspace (no worktree, not restricted) cannot be gated.** They cannot have `verify` today. The request exempts them. So strict mode does not cover them, and a user can avoid the gate by removing the worktree label. The docs must say this. This plan does not change it. See #41.
- **Older runners and the new setting.** When a user saves the setting in the dashboard, an older runner (for example the bundled runner in extension 1.4.1) stops with "Local settings are invalid" on every command that reads settings. Mitigation in this plan: release extension 1.5.0 with runner 1.7.0 at the same time, and say it in the changelog and the ADR. The root fix is #42.

## Decisions (names and precedence)

| Item | Name | Values |
| --- | --- | --- |
| Jobs-file field | top-level object `{"strict_gates": true, "jobs": [ ... ]}` | `true` or `false` |
| CLI flag on `parallel` | `--strict-gates` / `--no-strict-gates` | not set = no opinion |
| Saved setting | `"--strict-gates"` in `settings.json`, label "Require checks between steps" | `"on"` or `"off"` |
| Output (dry run and summary) | `ungated_steps: [{"id": "a", "dependents": ["b"]}]` and `strict_gates: {"enabled": false, "source": "default"}` | source: `flag`, `jobs_file`, `settings`, `default` |
| Jobs-file field | `{"recheck_upstream": true, "jobs": [ ... ]}` | `true` or `false`; absent = `false` |
| Stop reason | `upstream_check_failed` | job status `failed` |
| Record and row field | `upstream_checks: [{"step": "A", "passed": true, "exit_code": 0, "check_seconds": 0.4}]` | only the checks that ran, root first |
| Output (dry run and summary) | top level `recheck_upstream: true`; each dry-run row `upstream_checks: ["A", "B"]` (planned step IDs) | |
| `--out-dir` files | `<prefix>.upstream_check.stdout.txt` and `.stderr.txt` for the failed earlier check; row keys `upstream_check_stdout_file`, `upstream_check_stderr_file` | |

**How `recheck_upstream` runs:** the step's own check runs first, as today. If it passes, the checks of the earlier steps run in the same tree, root first, and the run stops at the first failure. A failure gives `upstream_check_failed` and `verified: false`, so the scheduler skips the step's `base_from` consumers with `base_unverified`. `verification_failed` and `verification_setup` from an earlier check both become `upstream_check_failed`, because a deleted module is a real regression in this case. Other reasons (cancel, timeout) stay as they are. Each earlier check uses its own step's timeout.

**Why every `base_from` step needs its own `verify` when the mode is on:** a step without a check would have no "own check first" stage, and its record would say `verified` because of checks that it did not choose. One rule keeps this simple: a step with `base_from` must have `verify`, else the runner rejects the file before launch.

**Which source wins:** flag > jobs file > saved setting > built-in off. `--ignore-settings` drops the saved setting. Reason: this is the ADR-0004 order (explicit flag first, then the most specific source). The jobs file states the author's intent for this workflow. The saved setting is a default for the cache. The output always names the source, so a user can see why strict mode is on or off.

**Why a top-level object and not a field on a step:** runners 1.0–1.6 ignore unknown step fields. A step field would run the workflow without the gate on an older runner (fail open). Every older runner rejects the object form (fail closed). This is the version gate that ADR-0020 §11 asks for.

**Extension decision:** the extension shows neither the setting nor the warnings. Reasons: (1) it never runs `parallel` (ADR-0019 §10 keeps it a terminal command); (2) the warnings exist only before launch and are not stored in job records, so the extension has nothing to show; (3) it does not edit `settings.json`. It still needs release 1.5.0, because its bundled runner must read the new settings key.

## File map

| File | Change |
| --- | --- |
| `skills/agent-relay/scripts/workflow.py` | Add `has_worktree_label`, `ungated_steps`, `gate_mode`, `base_chain` |
| `skills/agent-relay/scripts/orchestrator_job.py` | `check_base_jobs` uses `has_worktree_label` and checks `recheck_upstream`; `load_jobs_spec` accepts the object form; `cmd_parallel` warns and rejects; `--strict-gates` flag; `verify_step` reruns earlier checks; `PUBLIC_PRODUCER_FIELDS` gets `upstream_checks` |
| `skills/agent-relay/scripts/orchestrator_settings.py` | New `FIELDS` entry, labels, `saved_strict_gates()` |
| `skills/agent-relay/scripts/dashboard_live.html` | Put `--strict-gates` in the Execution group |
| `skills/agent-relay/scripts/test_orchestrator_job.py` | Unit tests for the pure functions |
| `skills/agent-relay/scripts/test_workflows.py` | CLI, settings and dashboard tests |
| `skills/agent-relay/SKILL.md`, `README.md`, `skills/agent-relay/GUIDE.md` | Rule, warning, strict mode, version gate |
| `docs/adr/0023-workflow-step-gates.md`, `docs/adr/README.md` | New ADR and index row |
| `skills/agent-relay/scripts/runtime_state.py`, `plugin.json`, `vscode-extension/package.json`, `vscode-extension/CHANGELOG.md` | Versions |

Order: Task 1 → 2 → 3 → 4 → 5 → 6 → 7 → 8. Tasks 2 and 3 do not depend on each other. Task 4 needs 1, 2 and 3. Task 5 needs 2 and Task 4's summary keys. Task 6 needs 3.

---

### Task 1: Pure gate functions in `workflow.py`

**Files:**
- Modify: `skills/agent-relay/scripts/workflow.py` (after `producers`, about line 121)
- Modify: `skills/agent-relay/scripts/orchestrator_job.py:2166-2168` (use the helper)
- Test: `skills/agent-relay/scripts/test_orchestrator_job.py` (new class `WorkflowGateTests`)

**Interfaces:**
- Produces:
  - `has_worktree_label(value: object) -> bool` — `True` for `True` or a string that is not empty after `strip()`.
  - `ungated_steps(graph: dict[str, list[str]], editing: set[str], verified: set[str]) -> list[dict[str, Any]]` — one `{"id": str, "dependents": list[str]}` per step in `editing - verified` that has at least one dependent. Both lists keep the order of `graph`.
  - `GateSource = Literal["flag", "jobs_file", "settings", "default"]`
  - `gate_mode(flag: bool | None, jobs_file: bool | None, saved: bool | None) -> tuple[bool, GateSource]` — the first value that is not `None` wins, in that order; else `(False, "default")`.

- [ ] **Step 1: Write the failing tests**

```python
class WorkflowGateTests(unittest.TestCase):
    GRAPH = {"a": [], "b": ["a"], "c": ["a", "b"], "d": []}

    def test_ungated_steps_lists_editing_steps_with_dependents(self):
        self.assertEqual(ungated_steps(self.GRAPH, {"a", "b", "d"}, set()),
                         [{"id": "a", "dependents": ["b", "c"]}, {"id": "b", "dependents": ["c"]}])

    def test_verified_and_leaf_and_read_only_steps_are_not_listed(self):
        self.assertEqual(ungated_steps(self.GRAPH, {"a", "d"}, {"a"}), [])   # a verified, d is a leaf
        self.assertEqual(ungated_steps(self.GRAPH, set(), set()), [])        # nothing edits

    def test_worktree_label_rule_matches_base_checks(self):
        for value, expected in ((True, True), ("x", True), ("  ", False), ("", False),
                                (False, False), (None, False), (1, False)):
            self.assertIs(has_worktree_label(value), expected, value)

    def test_gate_mode_precedence(self):
        cases = [((None, None, None), (False, "default")), ((None, None, True), (True, "settings")),
                 ((None, False, True), (False, "jobs_file")), ((False, True, True), (False, "flag")),
                 ((True, None, False), (True, "flag")), ((None, True, None), (True, "jobs_file"))]
        for args, expected in cases:
            self.assertEqual(gate_mode(*args), expected, args)
```

- [ ] **Step 2: Run the tests and see them fail**

Run: `python3 -m unittest skills/agent-relay/scripts/test_orchestrator_job.py -k WorkflowGate -v`
Expected: FAIL, `ImportError: cannot import name 'ungated_steps'`.

- [ ] **Step 3: Implement the three functions in `workflow.py`. Replace the label check in `check_base_jobs` with `if not has_worktree_label(spec.get("worktree")):`.** Keep the error text the same.

- [ ] **Step 4: Run the full suite**

Run: `python3 -m unittest discover -s skills/agent-relay/scripts -p 'test_*.py'`
Expected: all pass. The existing `base_from` label tests prove that the refactor kept the rule.

- [ ] **Step 5: Commit** — `git commit -m "Add pure functions that find workflow steps without a check"`

---

### Task 2: Jobs-file object form with `strict_gates`

**Files:**
- Modify: `skills/agent-relay/scripts/orchestrator_job.py:2186-2215` (`load_jobs_spec`), `2234` (caller)
- Test: `skills/agent-relay/scripts/test_workflows.py`

**Interfaces:**
- Produces: `class JobsSpec(NamedTuple): steps: list[dict[str, Any]]; strict_gates: bool | None` and `load_jobs_spec(args) -> JobsSpec`. The array form gives `strict_gates=None`. `cmd_parallel` reads `spec.steps` where it read `specs` before.

Validation rules (exact messages):
- Top level is an object: its keys must be a subset of `JOBS_OBJECT_FIELDS = ("jobs", "strict_gates")` and must contain `"jobs"`. Else: `"A jobs object can only have these fields: " + ", ".join(JOBS_OBJECT_FIELDS) + "."` Task 5 adds `"recheck_upstream"` to the tuple, so the message changes with it.
- `type(strict_gates) is bool`. Else: `"strict_gates must be true or false."`
- `jobs` follows the existing array rules and messages ("Jobs specification must be a non-empty JSON array.").
- `--jobs-file` and `--jobs-json` accept both forms.

- [ ] **Step 1: Write the failing tests** (in `WorkflowTests`; call `self.cli("parallel", "--dry-run", "--provider", "claude", "--default-cwd", str(self.repo), "--jobs-json", json.dumps(obj))`)
  - `test_jobs_object_runs_like_the_array`: `{"jobs": [{"id": "a", "prompt": "a"}]}` → exit 0, `len(report["jobs"]) == 1`. (Task 4 adds the assertion `report["strict_gates"] == {"enabled": False, "source": "default"}`.)
  - `test_jobs_object_rejects_unknown_fields`: `{"jobs": [...], "strict_gate": True}` → `expected=2`.
  - `test_jobs_object_needs_boolean_strict_gates`: values `"true"`, `1`, `None` → each `expected=2`.
  - `test_jobs_object_needs_jobs`: `{"strict_gates": True}` and `{"jobs": []}` → `expected=2`.
- [ ] **Step 2: Run them and see them fail** — `python3 -m unittest skills/agent-relay/scripts/test_workflows.py -k jobs_object -v`. Expected: the first test fails with exit 2 ("non-empty JSON array").
- [ ] **Step 3: Implement `JobsSpec` and the object branch in `load_jobs_spec`.**
- [ ] **Step 4: Run the full suite.** Expected: all pass.
- [ ] **Step 5: Commit** — `git commit -m "Accept a jobs object with strict_gates, so older runners fail closed"`

---

### Task 3: Saved setting `--strict-gates`

**Files:**
- Modify: `skills/agent-relay/scripts/orchestrator_settings.py` (`FIELDS`, `view()` labels and descriptions, new helper)
- Test: `skills/agent-relay/scripts/test_workflows.py`

**Interfaces:**
- Produces: `FIELDS` entry `("--strict-gates", "Require checks between steps", "choice", ("on", "off"), ())`. The empty command tuple keeps `parse_args` from applying it, so Task 4 can put the jobs file between the flag and the setting.
- Produces: `saved_strict_gates() -> bool | None` — `None` when the key is absent, else `value == "on"`.
- `view()`: `default_labels["--strict-gates"] = "Off"`. Description: "Parallel only. Stop a workflow before it starts when a step changes files in a worktree, later steps depend on it, and it has no verify. Read-only steps are never stopped. A jobs file or the --strict-gates flag takes precedence."

- [ ] **Step 1: Write the failing test** `test_strict_gates_setting_round_trip`: `save({"--strict-gates": "on"})` → `saved_strict_gates() is True`; `"off"` → `False`; `save({})` → `None`; `save({"--strict-gates": "yes"})` raises `ValueError`. The existing `test_settings_provide_help_for_every_field_and_task` loops over every field, so it also fails until the labels exist.
- [ ] **Step 2: Run and see it fail.**
- [ ] **Step 3: Implement the entry, the labels and `saved_strict_gates`.**
- [ ] **Step 4: Run the full suite.** Expected: all pass.
- [ ] **Step 5: Commit** — `git commit -m "Save the strict gates choice with the other local settings"`

---

### Task 4: Warning and strict mode in `cmd_parallel`

**Files:**
- Modify: `skills/agent-relay/scripts/orchestrator_job.py` — `cmd_parallel` (insert after the loop that ends at about line 2336, before `def execute_plan`), the dry-run payload (about line 2396), the summary (about line 2661), the `p_par` parser (about line 3954)
- Test: `skills/agent-relay/scripts/test_workflows.py`

**Interfaces:**
- Consumes: `has_worktree_label`, `ungated_steps`, `gate_mode` (Task 1); `JobsSpec` (Task 2); `saved_strict_gates` (Task 3).
- Produces: `p_par.add_argument("--strict-gates", action=argparse.BooleanOptionalAction, default=None, help="Stop before launch when a step that changes files and has dependents has no verify.")`
- In `cmd_parallel`:
  - `editing = {keys[p["index"]] for p in plans if has_worktree_label(p["worktree"]) and not (p["restricted"] or p["sandbox"] == "read-only")}`
  - `verified = {keys[p["index"]] for p in plans if p["verify"]}`
  - `saved = None if args.ignore_settings else orchestrator_settings.saved_strict_gates()`
  - `enabled, source = gate_mode(args.strict_gates, spec.strict_gates, saved)`
  - When `enabled` and the list is not empty: `raise ValueError(f"Strict gates are on (source: {source}). Add verify to these steps, because they change files and later steps depend on them: {ids}.")`. This happens before `workflow_id` exists, so no record, ref or worker exists.
  - Else, for each entry, print to stderr: `f"Warning: step {id} changes files and {', '.join(dependents)} depend on it, but it has no verify."`
  - Add `"ungated_steps": [...]` and `"strict_gates": {"enabled": enabled, "source": source}` to the dry-run payload and to the summary (normal and `--compact`). Both keys are always present.

- [ ] **Step 1: Write the failing tests** (specs use `worktree: "w-<id>"`; the `self.parallel` helper adds the prompts)
  - `test_ungated_step_is_listed_and_run_continues`: `a` (worktree, no verify) → `b` depends on `a`. Dry run: `report["ungated_steps"] == [{"id": "a", "dependents": ["b"]}]`, `report["strict_gates"] == {"enabled": False, "source": "default"}`. A real run with `install_workflow_worker({})` exits 0, and its summary has the same `ungated_steps`. Capture stderr once with `redirect_stderr` and assert `"Warning: step a changes files"`.
  - `test_no_warning_without_dependents_or_with_verify`: `a` with `verify: [sys.executable, "-c", "pass"]` → `b`, plus a lone worktree step `c`. → `ungated_steps == []`, no `"Warning: step"` on stderr.
  - `test_read_only_steps_are_exempt`: with `--strict-gates`, step `a` (with dependent `b`) as each of: `{}` (no worktree); `{"worktree": "w", "restricted": True}`; `{"worktree": "w", "provider": "codex", "sandbox": "read-only"}`; `{"worktree": "w", "task_type": next(iter(oj.REVIEWS)), "author_provider": "codex"}`. → exit 0, `ungated_steps == []`.
  - `test_strict_gates_reject_before_any_worker`: the worker fixture writes a marker file. With `--strict-gates` → `expected=2`; the marker is absent; `oj.recent_jobs()` has no record; `git for-each-ref refs/relay/workflows/` is empty. Same result with `--dry-run`.
  - `test_strict_gates_sources`: (a) saved `on` → exit 2; (b) saved `on` + `--ignore-settings` → exit 0, source `default`; (c) saved `on` + jobs object `strict_gates: false` → exit 0, source `jobs_file`; (d) jobs object `true` + `--no-strict-gates` → exit 0, source `flag`; (e) `--strict-gates` with a fully gated plan → exit 0, `enabled` true.
  - `test_existing_array_jobs_file_is_unchanged`: an existing array spec without gate fields → the same `jobs` rows as before, the same exit code.
  - Add the `strict_gates` assertion to `test_jobs_object_runs_like_the_array` (Task 2).
- [ ] **Step 2: Run and see them fail** — `python3 -m unittest skills/agent-relay/scripts/test_workflows.py -k "gate or ungated or read_only" -v`. Expected: `KeyError: 'ungated_steps'` and "unrecognized arguments: --strict-gates".
- [ ] **Step 3: Implement as in Interfaces.**
- [ ] **Step 4: Run the full suite.** Expected: all pass.
- [ ] **Step 5: Commit** — `git commit -m "Warn about editing steps without a check, and stop them in strict mode"`

---

### Task 5: Rerun earlier checks along a `base_from` chain

**Files:**
- Modify: `skills/agent-relay/scripts/workflow.py` (next to `base_sources`)
- Modify: `skills/agent-relay/scripts/orchestrator_job.py` — `JOBS_OBJECT_FIELDS` and `JobsSpec` (Task 2), `check_base_jobs` (`2156`), the plan dict in `cmd_parallel` (`2271-2276`), `verify_step` (`2460-2485`), the out-dir block (`2580-2585`), `PUBLIC_PRODUCER_FIELDS` (`1087`), the dry-run payload and the summary
- Test: `skills/agent-relay/scripts/test_orchestrator_job.py` (`WorkflowGateTests`), `skills/agent-relay/scripts/test_workflows.py`

**Interfaces:**
- Consumes: `JobsSpec`, `JOBS_OBJECT_FIELDS`, `load_jobs_spec` (Task 2); the summary keys of Task 4.
- Produces:
  - `base_chain(bases: dict[str, str], key: str) -> list[str]` in `workflow.py` — the earlier steps of `key` along `base_from`, root first; `[]` when `key` has no `base_from`.
  - `JOBS_OBJECT_FIELDS = ("jobs", "strict_gates", "recheck_upstream")` and `JobsSpec.recheck_upstream: bool` — `False` for the array form and when the key is absent. `type(value) is bool`, else `"recheck_upstream must be true or false."`
  - `check_base_jobs(specs, args, *, recheck_upstream: bool = False)` — when on, each job with `base_from` and no `verify` raises `ValueError(f"Job {key} needs verify, because recheck_upstream is on.")`. `load_jobs_spec` calls it also when only `recheck_upstream` is on.
  - Plan key `"upstream_verify": list[tuple[str, list[str], int]]` — `(step_id, verify, timeout or 0)` for each step of `base_chain`, root first; `[]` when the mode is off.
  - The values in the Decisions table: `upstream_check_failed`, `upstream_checks`, the dry-run and summary fields, the out-dir files. `"upstream_checks"` goes into `PUBLIC_PRODUCER_FIELDS`.
  - When the mode is on and no step has `base_from`: print `Warning: recheck_upstream is on, but no step uses base_from.` to stderr. The run continues.

- [ ] **Step 1: Write the failing tests**

In `WorkflowGateTests`:

```python
    def test_base_chain_lists_earlier_steps_root_first(self):
        bases = {"b": "a", "c": "b", "e": "d"}
        for key, expected in (("c", ["a", "b"]), ("b", ["a"]), ("a", []), ("e", ["d"]), ("x", [])):
            self.assertEqual(base_chain(bases, key), expected, key)
```

In `test_workflows.py`, add a helper `regression_steps(self) -> list[dict]`. It calls `self.snapshot_steps()` only to install the worker (each step writes `<id>.txt`), then returns three worktree steps: `A` with `verify` = `[sys.executable, "-c", "from pathlib import Path; assert not Path('B.txt').exists()"]`; `B` with `base_from: "A"` and `verify` = `[sys.executable, "-c", "from pathlib import Path; assert Path('B.txt').exists()"]`; `C` with `base_from: "B"` and `verify` = `[sys.executable, "-c", "pass"]`. So B breaks A's check, and B's own check passes. Run the object form through `self.cli("parallel", "--provider", "claude", "--default-cwd", str(self.repo), "--jobs-json", json.dumps({"recheck_upstream": ..., "jobs": [dict(s, prompt=s["id"]) for s in specs]}), ...)`.

  - `test_recheck_upstream_stops_a_step_that_breaks_an_earlier_check`: mode on, with `--out-dir`, `expected=1`. B: `stop_reason == "upstream_check_failed"`, `status == "failed"`, `verified is False`, `[(c["step"], c["passed"]) for c in upstream_checks] == [("A", False)]`. C: `("skipped", "base_unverified")`. B's row has `upstream_check_stderr_file`, and that file contains `AssertionError`. `oj.load_job(B)` has no key that holds the check output.
  - `test_recheck_upstream_off_keeps_todays_behavior`: the same specs as a plain array → exit 0; B succeeds; C runs; no row has `upstream_checks`.
  - `test_recheck_upstream_records_each_check_and_dry_run_plans_them`: A's `verify` = `[sys.executable, "-c", "pass"]`. Dry run → `report["recheck_upstream"] is True`; rows `upstream_checks`: A `[]`, B `["A"]`, C `["A", "B"]`. Real run → exit 0; C's `upstream_checks` steps `["A", "B"]`, all `passed`.
  - `test_recheck_upstream_needs_verify_on_every_base_from_step`: remove C's `verify` → `expected=2`; stderr contains `Job C needs verify, because recheck_upstream is on.`; no job record exists.
  - `test_recheck_upstream_must_be_boolean`: values `"true"`, `1`, `None` → each `expected=2`.
  - `test_recheck_upstream_ignores_depends_on_without_base_from`: B with `depends_on: ["A"]` and no `base_from` → exit 0, B has no `upstream_checks`.
  - `test_recheck_upstream_without_base_from_warns`: two independent steps, mode on → exit 0; stderr contains the warning.

- [ ] **Step 2: Run them and see them fail**

Run: `python3 -m unittest skills/agent-relay/scripts/test_orchestrator_job.py skills/agent-relay/scripts/test_workflows.py -k "base_chain or recheck_upstream" -v`
Expected: FAIL, `ImportError: cannot import name 'base_chain'`, and exit 2 ("A jobs object can only have these fields: jobs, strict_gates.").

- [ ] **Step 3: Implement `base_chain`, the jobs-object field, the `check_base_jobs` rule and the `upstream_verify` plan key.**

- [ ] **Step 4: Extend `verify_step` as in "How `recheck_upstream` runs".** Run the earlier checks with `execute_subprocess(argv, tree, timeout=timeout, job=job)`, not `verify_in_tree`, because `verify_in_tree` overwrites the attempt record. On failure, set `verified = False` in the last attempt record, add each check's `duration_sec` to its `seconds`, and keep the failed check's streams for the out-dir files only. An exception while an earlier check starts gives `verification_setup` and `runner_error` `"Could not run an earlier check. Check the command and working directory."` Store `upstream_checks` in `job.data` and in the entry.

- [ ] **Step 5: Run the full suite**

Run: `python3 -m unittest discover -s skills/agent-relay/scripts -p 'test_*.py'`
Expected: all pass. The existing `base_from` tests prove that the default did not change.

- [ ] **Step 6: Commit** — `git commit -m "Rerun earlier checks along a base_from chain when recheck_upstream is on"`

---

### Task 6: Dashboard Settings form

**Files:**
- Modify: `skills/agent-relay/scripts/dashboard_live.html:1187` — add `field.name === '--strict-gates'` to the Execution group condition.
- Test: `skills/agent-relay/scripts/test_workflows.py` (next to the `/api/settings` test at about line 1390)

**Interfaces:**
- Consumes: the `FIELDS` entry (Task 3). No change in `dashboard.py`: `/api/settings` already validates and saves through `orchestrator_settings.save`.

- [ ] **Step 1: Write the failing test** `test_dashboard_saves_strict_gates_and_starts_nothing`. Use the same `send` helper as the existing settings test. Patch `dashboard_commands.subprocess.Popen` and `orchestrator_job.cmd_parallel`.
  - `send("/api/settings", {"--strict-gates": "on"})` → 200; the response `fields` contain `--strict-gates`; `orchestrator_settings.saved_strict_gates() is True`.
  - `send("/api/settings", {"--strict-gates": "yes"})` → 400; the saved value stays `"on"`.
  - Without the token, or with another `Origin` → 403.
  - `Popen` and `cmd_parallel` were not called.
  - The text of `dashboard_live.html` contains `field.name === '--strict-gates'`.
- [ ] **Step 2: Run and see it fail** (the HTML assertion fails).
- [ ] **Step 3: Change the group condition.** Open `dashboard --live` and check that the field shows under Execution with "Default (Off)", saves, and resets.
- [ ] **Step 4: Run the full suite.** `test_parallel_is_not_in_the_catalogue_and_is_rejected` must still pass.
- [ ] **Step 5: Commit** — `git commit -m "Show the strict gates setting in the dashboard Execution group"`

---

### Task 7: Docs and ADR-0023

**Files:**
- Modify: `skills/agent-relay/SKILL.md` (after lines 73-75, the `verify` paragraph)
- Modify: `README.md` ("Dependent jobs", the table at lines 246-250)
- Modify: `skills/agent-relay/GUIDE.md` (Execution settings table near line 592, "Which setting wins" near line 729, jobs fields near line 759)
- Create: `docs/adr/0023-workflow-step-gates.md` (use the `decision-records` skill)
- Modify: `docs/adr/README.md` (index row)

Content to write (ASD-STE100):
- **Rule:** "Give `verify` to every step that changes files in a worktree when a later step depends on it. Do this also for small steps. Without a check, the next step starts when the worker only ended without an error."
- **No fake checks:** "Read-only steps cannot have a check and do not need one. Do not add `verify: [\"true\"]`. That check proves nothing."
- **Warning:** what `ungated_steps` means, and that the run continues.
- **Strict mode:** the three sources, the order flag > jobs file > setting > off, `--ignore-settings`, and the `strict_gates` output field.
- **Gap:** steps without a worktree that edit the shared workspace cannot have a check, so strict mode does not cover them. Use a worktree for an editing step that other steps depend on.
- **Earlier checks:** "Set `recheck_upstream: true` in the jobs object to run the checks of all earlier steps of a `base_from` chain again, after a step's own check passes. A step that breaks an earlier check stops with `upstream_check_failed`, and its `base_from` consumers are skipped. When the mode is on, every step with `base_from` needs its own `verify`."
- **Trust and cost:** "An earlier check runs in the later step's tree. The later step can change the files that the check runs, for example the tests. Use checks that you trust, and review changes to tests. A chain of n steps runs n × (n − 1) / 2 more checks."
- **Version gate:** "A jobs object (`{\"strict_gates\": ..., \"recheck_upstream\": ..., \"jobs\": [...]}`) needs runner 1.7.0 or newer. Older runners reject it with an error. Check that `--version` shows 1.7.0 or newer."

ADR-0023 outline (Status Accepted after the real run in Task 8; Decider: the user; links this plan):
- **Context:** the facts from §0 (the `ok` rule, `verify` needs a worktree, `base_from` is already gated, ADR-0019 §10).
- **Decision:** the warning is always on; strict mode is opt-in; the three sources and their order; the jobs object as a fail-closed version gate; the read-only exemption; the dashboard only saves; the extension is unchanged except its bundled runner. `recheck_upstream` is opt-in in the jobs object only; it reruns earlier checks only along `base_from` chains, own check first, root first, stop at the first failure; every `base_from` step then needs `verify`; the stop reason `upstream_check_failed` and the `upstream_checks` field.
- **Alternatives rejected:**
  - *Always require `verify` on editing steps with dependents.* This breaks existing jobs files. Some edits have no repeatable check, so users would add fake checks. Each check also costs time.
  - *Always require `verify` on every step with dependents.* Read-only steps cannot have `verify`. The only way to pass would be a fake check.
  - *A default verifier that the runner selects.* The runner cannot know the project's check, and it would run a command that the user did not select.
  - *A field on each step.* Older runners ignore it and run without the gate.
  - *Any source that says "on" wins.* A user could then not turn strict mode off for one run without `--ignore-settings`, which drops all settings. ADR-0004 gives the explicit flag priority.
  - *Validate or start runs from the dashboard.* ADR-0019 §10.
  - *`recheck_upstream` as a field on each step.* Older runners ignore it and run without the earlier checks (fail open).
  - *Rerun earlier checks along `depends_on` too.* Without inherited code, A's check in B's tree tests code that B never had.
  - *Rerun earlier checks for a step without its own `verify`.* The step would be `verified` by checks that it did not choose.
  - *A CLI flag or a saved setting for `recheck_upstream`.* The choice belongs to the workflow, so the jobs file is the place. YAGNI.
  - *On by default.* It costs check time, and it breaks workflows where a later step changes an earlier behavior on purpose.
- **Consequences:** the default does not change; new output keys; runner 1.6.0 and older stop with "Local settings are invalid" after a user saves the setting; the cache format stays 1. With `recheck_upstream`, a step that changes an earlier behavior on purpose fails until the earlier check changes too; the trust rule of ADR-0020 applies to every earlier check; **Rollback** (see below).

- [ ] **Step 1: Write the docs and the ADR.**
- [ ] **Step 2: Check the docs against the code:** every flag, field and message in the docs exists in the code (`grep -rn "strict-gates\|strict_gates\|ungated_steps\|recheck_upstream\|upstream_check"` over the code and the docs).
- [ ] **Step 3: Commit** — `git commit -m "Document the step check rule and record ADR-0023"`

---

### Task 8: Versions, release notes and a real run

**Files:**
- Modify: `skills/agent-relay/scripts/runtime_state.py:21` → `RUNNER_VERSION = "1.7.0"`. `CACHE_FORMAT` stays `1`.
- Modify: `plugin.json` → `1.7.0`; `skills/agent-relay/GUIDE.md:5` → runner 1.7.0, extension 1.5.0
- Modify: `vscode-extension/package.json` → `1.5.0`; `vscode-extension/CHANGELOG.md` → "Bundles runner 1.7.0: the strict gates setting, warnings for steps without a check, and the recheck_upstream option for base_from chains. Runner 1.6.0 and older stop when the cache has the new setting."

- [ ] **Step 1: Update the versions** (follow commit f19b2cb).
- [ ] **Step 2: Run all checks**
  - `python3 -m unittest discover -s skills/agent-relay/scripts -p 'test_*.py' -v` → all pass
  - `cd vscode-extension && npm run check && npm test` → all pass
- [ ] **Step 3: Exercise the real flow:**
  - `parallel --dry-run --jobs-file <scratch file: a → b, a edits in a worktree, no verify>` → `ungated_steps` lists `a`, exit 0.
  - The same file with `--strict-gates` → exit 2 with the message, and `dashboard` shows no new job.
  - Start `dashboard --live`, save "Require checks between steps" = On, and run the file again without the flag → exit 2, source `settings`. Reset the field.
  - One real run with a real worker on a two-step chain where `a` has `verify`, with `--strict-gates` → both steps succeed. Record the result in the ADR-0023 Consequences.
  - One real run with real workers on a three-step `base_from` chain in a scratch repository, with `recheck_upstream: true`. Prompt B to make a change that breaks A's test → B stops with `upstream_check_failed`, C is skipped with `base_unverified`, and `--out-dir` has B's `upstream_check` files. Record the result in the ADR-0023 Consequences.
- [ ] **Step 4: Commit** — `git commit -m "Release runner 1.7.0 and the VS Code extension 1.5.0"`

---

## Rollback

1. Revert the commits of Tasks 1–8. Each commit is one logical change, so a partial revert works: a revert of Task 4 alone removes the warning and strict mode, and a revert of Task 5 alone removes `recheck_upstream`.
2. In jobs files, change `{"strict_gates": ..., "recheck_upstream": ..., "jobs": [...]}` back to the bare array.
3. Remove the saved setting: reset "Require checks between steps" in the dashboard, or remove `"--strict-gates"` from `<cache>/settings.json`. Runner 1.6.0 stops with "Local settings are invalid" until you do this.
4. Go back to runner 1.6.0 and extension 1.4.1. The cache format did not change, and no job record has a new field.

## Out-of-scope issues (filed on 2026-12-20)

| # | Area | Title | Why |
| --- | --- | --- | --- |
| #41 | `area: runner` | Steps that edit the shared workspace cannot have a check | `verify` needs a worktree label (`orchestrator_job.py:2165-2168`), but unrestricted steps without a worktree edit files (`2334`). Strict mode cannot gate them. |
| #42 | `area: runner` | An older runner stops when `settings.json` has a field that it does not know | `validate()` rejects unknown keys on `load()` (`orchestrator_settings.py:68-70`). One newer setting breaks every command of an older runner on the same cache, for example the bundled runner of an older extension. `--record-job-text` in 1.6.0 had the same effect. |
| #43 | `area: dashboard` | "Save prompts and answers" shows in the Routing group | `dashboard_live.html:1187` puts only `--max-workers` and `--record-metrics` in Execution. `--record-job-text` falls through to Routing. |
| #44 | `area: runner` | A whitespace-only `worktree` label creates a worktree but counts as no label | `cmd_parallel` uses truthiness (`2313`), and `check_base_jobs` uses `strip()` (`2166`). |
| #45 | `area: dashboard` | The dashboards and the extension do not show `upstream_checks` | Task 5 stores the field in the record and the rows only. A user sees `upstream_check_failed`, but not which earlier check failed, unless they read the record or the out-dir files. |
