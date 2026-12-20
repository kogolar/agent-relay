# Workflow Step Retries Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a `parallel` workflow step try again when its own check fails with exit code 1, the same way `dispatch --max-attempts` does.

**Architecture:** A new optional field `max_attempts` in the jobs object maps step IDs to 1–3 attempts. `run_queued` in `cmd_parallel` gets a loop around "run worker → run check". A retry uses the same provider, model and effort, in the same tree. It resumes the session when the session is resumable. The stop rules are the `dispatch` rules: only `verification_failed` retries, the same failure output twice stops, a cost limit stops, cancel stops.

**Tech Stack:** Python 3 stdlib, `unittest` (`skills/agent-relay/scripts/test_workflows.py`).

**Spec:** This plan. There is no separate spec. The "Design decisions" section below is the spec. It comes from the conversation of 2026-12-20: "why relay is not fixing unverified or test failed jobs?"

## Design decisions

| # | Decision | Reason |
|---|---|---|
| D1 | The field is top-level: `"max_attempts": {"<step>": 2}`. It is not a field on each job item. | Job items accept unknown keys, so a runner before 1.10.0 would ignore a per-item field without a message. Runners from 1.7.0 reject unknown top-level fields (see the comment at `orchestrator_job.py:2257`). This matches `manual_checks` and `approve_before`. |
| D2 | Values are integers 1, 2 or 3. `True` is refused. A step not listed has 1 attempt. | Same range as `dispatch --max-attempts` (`orchestrator_job.py:4108`). |
| D3 | A step in `max_attempts` must have `verify`. | Without a check there is no failure signal to retry on. |
| D4 | A step whose result other steps read (a `results_from` source, `plan["result_schema"]`) cannot use `max_attempts` in this version. | A resumed producer session must still return the schema answer. That path has no test today. See "Out of scope". |
| D5 | Only `verification_failed` from the step's own check starts a retry. `upstream_check_failed`, `verification_setup`, `snapshot_rejected` and all worker failures stop. | Same rule as `dispatch` (`orchestrator_job.py:3328`). |
| D6 | A retry uses the same provider, model and effort. No model escalation. | The workflow author pins the step's model. Escalation is a separate decision. |
| D7 | A retry runs in the tree of the previous attempt (`entry["cwd"]`), with no new worktree. It resumes `entry["session_id"]` if `entry["resumable"]`. A resumed run gets only the retry instruction and no skills. A fresh run gets the original prompt, a newline, then the retry instruction. | Same as `dispatch` (`orchestrator_job.py:3266-3271`, `3280`). |
| D8 | The retry instruction is `note + " Correct the failure. Preserve valid edits. The supervisor will verify again."`. `note` is the third value of `check_failure`. | Same text as `dispatch`. Extract it into one helper that both use. |
| D9 | Before a retry, stop when: the job is cancelled (`cancelled`), the provider breaker is set (`provider_stopped`), the same failure fingerprint was seen before (`repeated_failure`), or `budget_stop(attempts, {"cost_usd": max_budget_usd})` returns a reason. The cost limit applies only when the step sets `max_budget_usd`. The next attempt gets the cap minus the cost already spent. | Same as `dispatch` (`orchestrator_job.py:3262-3275`, `3318-3333`). |
| D10 | Between attempts the job status is `retry_pending`. `job.data["attempts"]` keeps every attempt. | `retry_pending` is already in `ACTIVE` (`job_state.py:22`) and the dashboard label exists (`dashboard.py:134`). The dashboards already count attempts. |
| D11 | A retry does not wait for approval again. | The approval is for the results of the prerequisites. They do not change. |

## Global Constraints

- Python stdlib only. No new dependency.
- All user-facing text follows ASD-STE100: short sentences, active voice.
- A step with no `max_attempts` must behave exactly as in runner 1.9.0: one attempt.
- Check output goes only to `--out-dir` files, never into records or printed rows (`orchestrator_job.py:2563`).
- Error messages name the field `max_attempts` and the step ID.
- Run the full suite before each commit: `cd skills/agent-relay/scripts && python3 -m unittest -q`.
- No Claude attribution lines in commits.

## Review Focus

1. **Cancel while `retry_pending`.** The user runs `cancel ID` after attempt 1 fails. Expected: no attempt 2 starts, and the stop reason is `cancelled`. Test in Task 2.
2. **A shared-workspace step (no `worktree`).** It holds the workspace lock for all attempts. Expected: attempt 2 runs in the same directory. Test in Task 2.
3. **Another step trips the provider breaker** (rate limit) while this step waits to retry. Expected: no attempt 2, and the stop reason is `provider_stopped`. Test in Task 2.
4. **A `base_from` consumer of a retried step.** Expected: the consumer starts from the snapshot of the passing attempt, not of the failed one. Test in Task 3.
5. **`recheck_upstream` on a retried step.** Expected: the upstream checks run once, after the attempt whose own check passed. Test in Task 3.

## Assumptions and unknowns

- `snapshot_worktree` overwrites the same ref with `update-ref` (`runtime_state.py:262`). So a second snapshot of the same job is safe. Verified by reading the code.
- Each check of a `base_from` source creates a new check tree with `prepare_tree` (a unique name for each call). A retried step leaves one more check tree for each attempt. The cleanup behavior is the same as today. This plan does not change it.
- The VS Code extension does not build jobs objects, so it needs no change. Verify with `grep -rn "approve_before" vscode-extension/src` before Task 4. If the extension builds them, file an issue (`area: vscode-extension`) and do not change it here.

## Out of scope (file as GitHub issues after the work)

- Retry for result producers (D4).
- Retry on `upstream_check_failed` (D5).
- Model escalation for workflow retries (D6).

---

### Task 1: Parse and validate `max_attempts`

**Files:**
- Modify: `skills/agent-relay/scripts/orchestrator_job.py:2196-2210` (`JOBS_OBJECT_FIELDS`, `JobsSpec`), `:2271` (options), `:2296-2305` (parse), `:2379-2423` (plan dict), `:2471-2474` (`gate_report`), `:2519-2541` (dry-run preview)
- Test: `skills/agent-relay/scripts/test_workflows.py` (next to `test_approval_fields_are_validated_before_launch`)

**Interfaces:**
- Produces: `MAX_STEP_ATTEMPTS = 3`; `JobsSpec.max_attempts: dict[str, int] = {}` (new last field); `parse_max_attempts(value: object, specs: list[dict[str, Any]], graph: dict[str, list[str]], producing: set[str]) -> dict[str, int]`; `plan["max_attempts"]: int` (1 when the step is not listed); `gate_report["max_attempts"]: dict[str, int]`; dry-run `preview["max_attempts"]: int`.
- `producing` is `producers(result_sources(specs, graph))`. `load_jobs_spec` computes it only when `"max_attempts"` is in the options.

- [ ] **Step 1: Write the failing test**

```python
def test_max_attempts_is_validated_before_launch(self) -> None:
    check = {"verify": ["true"], "worktree": "w"}
    specs = [{"id": "a", **check}, {"id": "b", "depends_on": ["a"]}]
    for value in ([], {}, {"x": 2}, {"a": 0}, {"a": 4}, {"a": "2"}, {"a": True}, {"a": 2.0}, {"b": 2}):
        with self.subTest(value=value):
            _, err = self.run_steps(specs, "--dry-run", jobs={"max_attempts": value}, expected=2)
            self.assertIn("max_attempts", err)
    producer = [{"id": "a", **check}, {"id": "b", "depends_on": ["a"], "results_from": ["a"]}]
    _, err = self.run_steps(producer, "--dry-run", jobs={"max_attempts": {"a": 2}}, expected=2)
    self.assertIn("max_attempts", err)
    report, _ = self.run_steps(specs, "--dry-run", jobs={"max_attempts": {"a": 3}})
    self.assertEqual(report["max_attempts"], {"a": 3})
    self.assertEqual([job["max_attempts"] for job in report["jobs"]], [3, 1])
    report, _ = self.run_steps(specs, "--dry-run")
    self.assertEqual(report["max_attempts"], {})
```

- [ ] **Step 2: Run it and see it fail**

Run: `cd skills/agent-relay/scripts && python3 -m unittest test_workflows -k test_max_attempts_is_validated -v`
Expected: FAIL. The jobs object rejects the unknown field `max_attempts` in the valid case.

- [ ] **Step 3: Implement**

Add `"max_attempts"` to `JOBS_OBJECT_FIELDS` and to the options tuple at line 2271. Write `parse_max_attempts` next to `parse_approvals`. Error texts:
- not a non-empty object: `"max_attempts must be an object that maps step IDs to 1, 2 or 3."`
- unknown step: `"max_attempts names an unknown step: {step}."`
- bad value (use `type(n) is int`): `"max_attempts of {step} must be 1, 2 or 3."`
- no verify: `"max_attempts of {step} needs verify, because only a failed check starts a retry."`
- producer: `"max_attempts of {step} is not supported, because other steps read its result."`

- [ ] **Step 4: Run it and see it pass, then run the full suite**

Run: `python3 -m unittest test_workflows -k test_max_attempts_is_validated -v && python3 -m unittest -q`
Expected: PASS, then `OK`.

- [ ] **Step 5: Commit**

```bash
git add skills/agent-relay/scripts/orchestrator_job.py skills/agent-relay/scripts/test_workflows.py
git commit -m "Accept max_attempts for workflow steps with a check"
```

---

### Task 2: Retry a step when its own check fails

**Files:**
- Modify: `skills/agent-relay/scripts/orchestrator_job.py`: `execute_plan` (`:2476`), `verify_step` (`:2648`), `run_queued` (`:2768-2812`), the dispatch loop (`:3270`), the public field tuple (`:1090-1098`)
- Test: `skills/agent-relay/scripts/test_workflows.py`

**Interfaces:**
- Consumes: `plan["max_attempts"]` (Task 1).
- Produces:
  - `retry_instruction(note: str) -> str`, at module level. It returns `note + " Correct the failure. Preserve valid edits. The supervisor will verify again."`. The `dispatch` loop at line 3270 calls it too.
  - `execute_plan(plan, prompt=None, *, cwd: Path | None = None, resume: str | None = None, max_budget_usd: float | None = None)`. When `cwd` is given: pass `cwd=cwd`, `worktree=None`, and `skills=[]` if `resume` else `plan["skills"]`. `resume` and `max_budget_usd` override the plan values when they are not `None`.
  - `verify_step(...) -> tuple[str | None, str | None, str]`: (reason, fingerprint, note) from `check_failure`. A runner error returns `(reason, None, "")`.
  - `entry["attempts"]`: the list of attempt records. Add `"attempts"` to the public field tuple.

Loop rules for `run_queued` (from D5–D11): append each record to `job.data["attempts"]`. Do not replace the list. Run the upstream checks only after the own check passes. Keep a `seen` set of fingerprints for each step. Before each retry, check in this order: `job.stop_reason()`, `breakers[prov].is_set()`, `budget_stop`. Then call `job.update("retry_pending", attempts=...)`.

- [ ] **Step 1: Add a counting fake worker and write the failing tests**

Add a module constant and a helper to the test class:

- `PASS_SECOND = [sys.executable, "-c", "import sys; from pathlib import Path; sys.exit(0 if len(Path('count.txt').read_text().splitlines()) >= 2 else 1)"]`
- `counting_worker(self, session: bool = False, replies: dict[str, dict] | None = None) -> Path`. The fake `claude` appends `sys.argv[1:]` as one JSON line to `<repo.parent>/calls.jsonl`. It appends one line to `count.txt` in its cwd. It prints `{"result": "done"}`, plus `"session_id": "s1"` when `session` is true, merged with `replies[<first line of the prompt>]` when that key exists. It returns the path of `calls.jsonl`.

```python
def test_failed_check_retries_until_it_passes(self) -> None:
    calls = self.counting_worker()
    report, _ = self.run_steps([{"id": "a", "worktree": "w", "verify": PASS_SECOND}],
                               jobs={"max_attempts": {"a": 3}})
    a = report["jobs"][0]
    self.assertEqual((a["ok"], a["verified"], len(a["attempts"])), (True, True, 2))
    record = oj.load_job(a["job_id"])
    self.assertEqual(len(record["attempts"]), 2)
    self.assertIn("retry_pending", [event["status"] for event in record["activity"]])
    second = json.loads(calls.read_text().splitlines()[1])[-1]
    self.assertIn("Correct the failure.", second)
    self.assertTrue(second.startswith("a\n"))   # fresh session: the original prompt comes first

def test_step_without_max_attempts_runs_once(self) -> None:
    self.counting_worker()
    report, _ = self.run_steps([{"id": "a", "worktree": "w", "verify": PASS_SECOND}], expected=1)
    a = report["jobs"][0]
    self.assertEqual((a["stop_reason"], len(a["attempts"])), ("verification_failed", 1))

def test_same_check_failure_twice_stops_retries(self) -> None:
    self.counting_worker()
    fail = [sys.executable, "-c", "import sys; print('same'); sys.exit(1)"]
    report, _ = self.run_steps([{"id": "a", "worktree": "w", "verify": fail}],
                               jobs={"max_attempts": {"a": 3}}, expected=1)
    a = report["jobs"][0]
    self.assertEqual((a["stop_reason"], len(a["attempts"])), ("repeated_failure", 2))

def test_setup_failure_of_the_check_is_not_retried(self) -> None:
    self.counting_worker()
    setup = [sys.executable, "-c", "raise SystemExit(2)"]
    report, _ = self.run_steps([{"id": "a", "worktree": "w", "verify": setup}],
                               jobs={"max_attempts": {"a": 3}}, expected=1)
    a = report["jobs"][0]
    self.assertEqual((a["stop_reason"], len(a["attempts"])), ("verification_setup", 1))

def test_retry_resumes_a_resumable_session(self) -> None:
    calls = self.counting_worker(session=True)
    self.run_steps([{"id": "a", "worktree": "w", "verify": PASS_SECOND}], jobs={"max_attempts": {"a": 2}})
    second = json.loads(calls.read_text().splitlines()[1])
    self.assertEqual(second[second.index("--resume") + 1], "s1")
    self.assertTrue(second[-1].startswith("Local verification exited with code 1."))

def test_unknown_cost_stops_a_retry_under_a_budget(self) -> None:
    self.counting_worker()
    spec = {"id": "a", "worktree": "w", "verify": PASS_SECOND, "max_budget_usd": 5}
    report, _ = self.run_steps([spec], jobs={"max_attempts": {"a": 3}}, expected=1)
    a = report["jobs"][0]
    self.assertEqual((a["stop_reason"], len(a["attempts"])), ("usage_unknown", 1))

def test_cancel_while_retry_pending_stops_the_step(self) -> None:   # Review Focus 1
    self.counting_worker()
    real = oj.verify_in_tree
    def check_then_cancel(job, *rest):
        result = real(job, *rest)
        oj.control(job.key, "cancel")
        return result
    with patch.object(oj, "verify_in_tree", side_effect=check_then_cancel):
        report, _ = self.run_steps([{"id": "a", "worktree": "w", "verify": PASS_SECOND}],
                                   jobs={"max_attempts": {"a": 3}}, expected=1)
    a = report["jobs"][0]
    self.assertEqual((a["stop_reason"], len(a["attempts"])), ("cancelled", 1))

def test_shared_workspace_step_retries_in_place(self) -> None:   # Review Focus 2
    self.counting_worker()
    report, _ = self.run_steps([{"id": "a", "verify": PASS_SECOND}], jobs={"max_attempts": {"a": 2}})
    a = report["jobs"][0]
    self.assertEqual((a["verified"], len(a["attempts"])), (True, 2))
    self.assertEqual(len((self.repo / "count.txt").read_text().splitlines()), 2)

def test_tripped_breaker_stops_a_retry(self) -> None:   # Review Focus 3
    self.counting_worker(replies={"b": {"is_error": True, "error": "rate_limit_error"}})
    jobs_dir = self.cache / "jobs"
    wait_for_b = [sys.executable, "-c",
                  "import json, sys, time; from pathlib import Path\n"
                  "for _ in range(2000):\n"
                  "    rows = [json.loads(p.read_text()) for p in Path(sys.argv[1]).glob('*.json')]\n"
                  "    if any(r.get('step_id') == 'b' and r['status'] == 'quota_blocked' for r in rows): break\n"
                  "    time.sleep(0.005)\n"
                  "sys.exit(1)", str(jobs_dir)]
    specs = [{"id": "a", "worktree": "w", "verify": wait_for_b}, {"id": "b"}]
    report, _ = self.run_steps(specs, "--max-workers", "2", jobs={"max_attempts": {"a": 3}}, expected=1)
    a = report["jobs"][0]
    self.assertEqual((a["stop_reason"], len(a["attempts"])), ("provider_stopped", 1))
```

- [ ] **Step 2: Run them and see them fail**

Run: `python3 -m unittest test_workflows -k retr -k runs_once -k budget -k retry_pending -k breaker_stops -v`
Expected: the retry tests FAIL with 1 attempt. `test_step_without_max_attempts_runs_once` fails only on the `attempts` key, because the key is not public yet.

- [ ] **Step 3: Implement** the interfaces above. Change the `dispatch` loop to call `retry_instruction(note)`.

- [ ] **Step 4: Run them and see them pass, then run the full suite**

Run: the command of Step 2, then `python3 -m unittest -q`
Expected: PASS, then `OK`. The dispatch retry tests in `test_orchestrator_job.py` must still pass with no edits.

- [ ] **Step 5: Commit**

```bash
git add skills/agent-relay/scripts/orchestrator_job.py skills/agent-relay/scripts/test_workflows.py
git commit -m "Retry a workflow step when its own check fails

A step in max_attempts gets another attempt after a check exit code 1,
with the same rules as dispatch: same model, same tree, a resumed session
when possible, and a stop on a repeated failure, a cost limit or cancel."
```

---

### Task 3: Snapshots and upstream checks after a retry

**Files:**
- Modify: `skills/agent-relay/scripts/orchestrator_job.py` (only if a test fails)
- Test: `skills/agent-relay/scripts/test_workflows.py` (next to `regression_steps`)

**Interfaces:**
- Consumes: the Task 2 loop. `entry["snapshot_commit"]` and `job.data["snapshot_commit"]` must hold the snapshot of the last attempt.

- [ ] **Step 1: Write the tests**

```python
def test_consumer_starts_from_the_snapshot_of_the_passing_attempt(self) -> None:
    self.counting_worker()
    three_lines = [sys.executable, "-c", "import sys; from pathlib import Path; "
                   "sys.exit(0 if len(Path('count.txt').read_text().splitlines()) == 3 else 1)"]
    specs = [{"id": "A", "worktree": "first", "verify": PASS_SECOND},
             {"id": "B", "worktree": "second", "depends_on": ["A"], "base_from": "A", "verify": three_lines}]
    report, _ = self.run_steps(specs, jobs={"max_attempts": {"A": 2}})
    a, b = report["jobs"]
    self.assertEqual((len(a["attempts"]), b["ok"]), (2, True))   # 2 lines from A, 1 line from B
    self.assertEqual(oj.load_job(b["job_id"])["input_commit"], a["snapshot_commit"])

def test_upstream_checks_run_once_after_the_passing_attempt(self) -> None:
    self.counting_worker()
    # B starts from A's snapshot, which already has 1 line. So B needs 3 lines, which takes 2 attempts.
    three_lines = [sys.executable, "-c", "import sys; from pathlib import Path; "
                   "sys.exit(0 if len(Path('count.txt').read_text().splitlines()) >= 3 else 1)"]
    specs = [{"id": "A", "worktree": "first", "verify": [sys.executable, "-c", "pass"]},
             {"id": "B", "worktree": "second", "depends_on": ["A"], "base_from": "A", "verify": three_lines}]
    report, _ = self.run_steps(specs, jobs={"recheck_upstream": True, "max_attempts": {"B": 2}})
    b = report["jobs"][1]
    self.assertEqual((b["ok"], len(b["attempts"])), (True, 2))
    self.assertEqual([(c["step"], c["passed"]) for c in b["upstream_checks"]], [("A", True)])
```

- [ ] **Step 2: Run them**

Run: `python3 -m unittest test_workflows -k passing_attempt -v`
Expected: PASS if Task 2 makes a new snapshot for each attempt. If a test fails, fix `verify_step` so that it makes a snapshot for each attempt. Then run again.

- [ ] **Step 3: Run the full suite**

Run: `python3 -m unittest -q`
Expected: `OK`.

- [ ] **Step 4: Commit**

```bash
git add skills/agent-relay/scripts/test_workflows.py skills/agent-relay/scripts/orchestrator_job.py
git commit -m "Prove that consumers and upstream checks use the passing attempt"
```

---

### Task 4: Documentation and decision record

**Files:**
- Create: `docs/adr/0026-workflow-step-retries.md`. Use the `decision-records` skill. Copy D1–D11 as the decision and "Out of scope" as the consequences. Link to this plan.
- Modify: `docs/adr/README.md` (index line)
- Modify: `skills/agent-relay/GUIDE.md`, section "Checks between steps" (`:776`): one paragraph and one JSON example with `max_attempts`
- Modify: `skills/agent-relay/SKILL.md:102`: keep "You cannot recover or retry a skipped step." Add: "A step in max_attempts retries after a check exit code 1. Only use it for approved retries."
- Modify: `README.md`, section "Parallel jobs and worktrees" (`:234`): add `max_attempts` to the list of jobs-object fields there
- Check: every reference table that lists the jobs-object fields. Add `max_attempts` to each, as commit f8f218c did for step approval.

- [ ] **Step 1: Write the ADR and the doc changes**
- [ ] **Step 2: Make sure that each list of jobs-object fields names `max_attempts`**

Run: `cd /Users/omi/Projects/model-orchestrator && grep -rl "approval_timeout_minutes" README.md docs skills/agent-relay/*.md | xargs grep -L "max_attempts"`
Expected: only files under `docs/superpowers/plans/` and older ADRs, or no output.

- [ ] **Step 3: Commit**

```bash
git add docs/adr README.md skills/agent-relay/GUIDE.md skills/agent-relay/SKILL.md
git commit -m "Document workflow step retries and record ADR-0026"
```

---

## After the tasks

- Run one real workflow: one step with a worktree, a check that fails once, and `"max_attempts": {"a": 2}`. Look at the step in the dashboard. Expected: "Retry pending" shows between the attempts, and the attempt count is 2.
- File the three "Out of scope" items as GitHub issues (`area: runner`).
- The release (runner 1.10.0 and the extension bundle) is a separate step. Do it only when the user asks.

## Rollback

Each task is one commit. To roll back, run `git revert` on the commits in reverse order. No data migration is necessary: old job records have one attempt, and the new code reads them as before.
