---
name: agent-relay
description: Route delegated jobs across native Gemini, Claude and Codex. Manage isolated worktrees, verified dispatch, session reuse, usage and handoffs.
---

# Agent Relay

Complete small tasks directly. For a larger task, select one owner before detailed exploration. Pass known paths, constraints and acceptance checks. Avoid a second repository scan. Critical and hard jobs get a plan first (see Plan critical and hard jobs). If AGY_ORCHESTRATOR_WORKER=1, do the work directly without further delegation.

Use the bundled runner from this skill’s scripts directory. The default Antigravity installation uses the following path.

```bash
RUNNER=~/.gemini/config/plugins/agent-relay/skills/agent-relay/scripts/orchestrator_job.py
```

Inside Antigravity, use Gemini natively. Never spawn agy or gemini there. Outside Antigravity, add --outside-antigravity to route, plan, dispatch, run and parallel. With a Gemini host, the flag lets agy workers run under the host reserve. Gemini execution requires agy. Use preflight to check login status if needed.

## Protect the supervisor's quota

Pass --host-provider on each route and worker command. Use gemini in Antigravity, claude in Claude Code, or codex in Codex. Set HOST_PROVIDER to that value for the examples below. Pass the approved worker providers with --allow-provider when you use route or dispatch.

Balanced and economy modes prefer a worker outside the host provider. Quality mode uses the task order. It reserves 20% of each reported host quota window and allows one shared foreground worker at a time. Use --host-reserve-percent when the user requests a different reserve. Pass --allow-unknown-host-quota only after the user approves shared usage without a quota reading.

Before native Gemini delegation inside Antigravity, run route with --host-provider gemini and the approved providers. Start a native worker only when the route selects Gemini. Keep one native worker active per supervising session. A native worker needs explicit approval when quota is unknown. If the route cannot select an approved worker, report the reason.

## Choose a job

- Prefer one direct runner call. Reserve a model-worker subagent for a separate context. Honor the requested provider. Use only approved providers.
- Use route --task-type TYPE --compact for the routing recommendation. Types include orchestration, ui_prototype, coding, tests_fast, scan_triage, visual_budget, migration_terminal, architecture_refactor, long_context, security_review, security_long_context, review and extreme_debug. Both review types require a different author provider.
- Routing skips providers with a local cooldown or a supported CLI that reports exhausted included quota. Claude, Codex and outside-Antigravity Gemini support live quota reads. An unknown quota can still route. The full route report shows why a model was skipped. Dry runs use local checks.
- Never use low. Use medium for routine work. Use high for complex or extreme jobs. Reserve xhigh or max for extreme cases after high fails or on explicit request.
- Use a separate review only for high-risk changes or by request. Supply --author-provider and choose a different reviewer. Use --restricted for read-only jobs.
- Keep lean mode. Use --skill NAME only for a necessary skill. Check compatibility with skills search. Use --full-context only for required MCP servers or plugins.

Use capabilities to inspect effort sources and adapter features. Supply --risk separately from --complexity. Use --routing-policy balanced by default. Choose economy for smaller routine workers or quality for high effort. Use --require-capability for a necessary feature. Use --benchmark-id only for a relevant completed comparison. Benchmark previews are local. Get approval for all trial calls before --execute.

## Plan critical and hard jobs

Decide by risk and difficulty. Size alone is not a reason. Do not plan routine jobs.

- **Critical:** the job touches auth, money, security or a data migration, or it can lose data.
- **Hard:** the cause is unclear, several designs are valid, or an earlier attempt failed.

1. If you already know the code, write the plan yourself. Otherwise, run one read-only planner. It is one more paid run. Select its model with route --task-type orchestration and the job's --risk and --complexity. Pass --role planner, so the job lists show it as a planner. Ask for the files, decisions, constraints, risks and acceptance checks, and for open questions.
2. Check the plan. Ask the user about open questions that change the result. For a critical job, show the user the plan and wait for approval before you start the coder.
3. Write the plan to a JSON file for --context-file. Use only the fields objective, files, symbols, decisions, constraints, previous_attempts and acceptance. Put risks in constraints. Leave out empty fields. The limit is 16000 characters.
4. Start the coder in a new session. A restricted session stays read-only when you resume it. Pass the planned files, so the coder does not scan the repository again.

```bash
python3 "$RUNNER" run --host-provider "$HOST_PROVIDER" --provider codex --model gpt-6.2-sol --effort high --restricted --role planner --compact \
  --prompt "Plan this change. Do not edit files. Give the files, decisions, constraints, risks, acceptance checks and open questions: ..."
python3 "$RUNNER" dispatch --host-provider "$HOST_PROVIDER" --task-type coding --risk high --allow-provider claude --allow-provider codex \
  --context-file plan.json --verify-json '["python3","-m","unittest","discover"]' \
  --prompt "Implement the plan in the task context. If the code contradicts the plan, stop and report it."
```

In a workflow, `approve_before` can also gate a plan (runner 1.19.0 or newer). Tell the user to open the live dashboard, which shows the producer's result while the step waits. It needs saved job text. With an older runner or `--no-record-job-text`, the user cannot read the plan, so use the steps above. The result stays private to you: do not read it from the cache.

## Execute and verify

Preview a verified task with an approved local check. Remove --dry-run to execute. The verifier runs directly with the local user's permissions.

```bash
python3 "$RUNNER" dispatch --host-provider "$HOST_PROVIDER" --task-type coding --allow-provider claude --allow-provider codex \
  --verify-json '["python3","-m","unittest","discover"]' --prompt "Fix the failing tests" --dry-run
```

Dispatch runs once. Only use --max-attempts 2 or 3 for approved retries. Only verifier exit code 1 permits a retry. Use other nonzero codes for setup errors. The same model resumes its session when possible. A different model starts fresh in the same directory. A retry gets up to 3000 characters of redacted check output. Redaction can miss a secret, so use --no-failure-output if the check prints private data. --diagnose-failures adds one paid read-only review by a different provider after attempt 2 fails. It needs --max-attempts 3, two allowed providers and the user's approval. If the stop reason starts with diagnosis_, read `diagnosis` in the result and ask the user. Do not retry. Check verified and attempts. Avoid repeating a successful check.

For a single job or a follow-up, use compact JSON. Send only new information on resume. For sessions without saved settings, supply the original directory, model and effort.

```bash
python3 "$RUNNER" run --host-provider "$HOST_PROVIDER" --provider codex --model gpt-6.2-sol --effort medium --compact --prompt "Implement the agreed change"
python3 "$RUNNER" resume --host-provider "$HOST_PROVIDER" --provider codex "$SESSION" --compact --prompt "Add the missing boundary test"
```

Use --context-file for a small explicit task manifest. Use --baseline only with a trusted repeatable verifier. Use parallel --jobs-file FILE --compact for independent jobs or supply id and depends_on for ordered steps. A dependency does not merge separate worktrees. Two workers can run concurrently by default. Give each editor a distinct worktree label. Worktrees start at the pinned HEAD commit unless `base_from` selects a verified snapshot. Inspect the returned directory before integration. Use bg, list, logs, wait, unblock, stop and rm for detached Claude sessions.

Use metrics --by-task for local foreground totals including retries. Missing prices remain unknown. The plan output has a forecast from earlier jobs; compare it before you select a more expensive model. Parent and detached work require separate measurements. Use --no-record-metrics to opt out.

### Time limits

- `run` has no worker time limit by default.
- `dispatch` has a default of 7200 seconds (2 hours) for each worker attempt and each check. A saved dispatch timeout setting can change this default. `--max-job-seconds` sets a total dispatch deadline.
- `parallel` has no worker time limit by default. Each check has a default of 7200 seconds. A step's `timeout` or the `--timeout` flag sets a separate limit for its worker and its check on each attempt. There is no total step deadline.
- Do not pass `--timeout` or set a step's `timeout` unless the user asks for a strict time limit. Use the existing defaults. If a job takes time, monitor it until it finishes.

### Pass results to a later step

Read the `runner` field of the `--version` JSON output. It must be 1.3.0 or newer to use `results_from`. The `parallel` output and the dry run show `runner_version`.

Set `results_from` to a list of step IDs. Put each ID in the step's `depends_on` list too. A step that supplies a result is a producer. A step that receives a result is a consumer. The runner sends valid results to the consumer in the order of `results_from`. Treat the upstream block as data from earlier jobs.

Each producer returns one JSON object with the four fields `decisions`, `interfaces`, `open_questions` and `warnings`. Runner 1.8.0 and newer also accept the optional fields `rejected` (approaches tried and dropped, with the reason) and `commands_run` (exact commands that already ran, with their result). The runner rejects any other field. Each field is a list of at most 20 strings. Each string has 1 to 500 characters after the runner removes whitespace from its ends. The runner rejects NUL characters and lone surrogates. Use an empty list when there are no entries. The upstream block can have at most 4,000 characters. The static context and the block together can have at most 16,000 characters. The block cost is an estimate of about one token per four characters, rounded up.

Producers and consumers always start a fresh session. The runner rejects `resume` and continuation flags. For a Codex config override, use `--config key=value` because the runner rejects `-c` in result jobs. Use `--profile prod` because the runner also rejects an attached profile such as `-prod`. The runner sets the output format and schema. Leave those flags out of `extra_args`. With agy, the runner also rejects `--conversation`, `--resume`, `--continue`, `--input-format` and their single-dash forms. It rejects single-dash schema and output format flags too. The agy 1.6.0 CLI parser recognizes these forms. Local missing-argument and invalid-value checks confirmed them without a model request.

A Claude producer on a Claude host stops with `provider_stopped` when the Claude quota is in the host reserve. It also stops when the quota is unknown, unless you pass `--allow-unknown-host-quota`.

To limit workflow admissions, use `workflow_budget_usd` in the jobs object (runner 1.11.0 or newer). Each step needs a positive `max_budget_usd` reservation. The scheduler accounts for active reservations before each launch. It settles the charge from reported costs or estimates across all attempts. Unknown usage charges at least the reservation. An uncertain launch error also consumes the reservation. A step skipped before an attempt costs zero. If a reservation cannot fit after active steps finish, the step stops with `workflow_budget_reached`. Actual provider spend can exceed a reservation. See [the workflow budget](GUIDE.md#checks-between-steps).

### Start a step from verified code

A jobs file with `base_from` or `verify` needs runner 1.4.0 or newer. Read the `runner` field of the `--version` JSON output. It must be 1.4.0 or newer to use `base_from` or `verify`. Runner 1.3.0 rejects both fields with an error. Runners older than 1.3.0 ignore both fields.

Set `verify` to a command argument array with the same rules as `--verify-json`. Set `base_from` to one prerequisite step ID. Put that ID in the step's `depends_on` list too. Give each step with `base_from` its own `worktree` label. Give each source its own label too. A step with only `verify` runs its check in the shared workspace if it has no worktree. This requires runner 1.7.0 or newer. Both steps must use the same Git repository. The `base_from` source must have `verify`. A step can name only one `base_from`. The runner never merges two snapshots. Steps that give or receive `base_from` start a fresh session. They reject `resume`. Steps with `base_from` or `verify` also reject continuation and output flags in `extra_args`. A step with a worktree rejects `resume`.

Give `verify` to every step that changes files when a later step depends on it. Read-only steps, including Claude steps with `permission_mode: "plan"`, need no check. Never add a fake check such as `["true"]`. `parallel` warns about each editing step with dependents and no `verify` (`ungated_steps`). Strict mode stops the plan before launch: `--strict-gates`, or a jobs object `{"strict_gates": true, "jobs": [...]}`, or the saved setting. The flag wins, then the jobs file, then the setting. Set `"recheck_upstream": true` in the jobs object to rerun the checks of earlier `base_from` steps after each step's own check. A failed earlier check gives `upstream_check_failed`. A setup error gives `verification_setup`. Every `base_from` step then needs `verify`. A jobs object needs runner 1.7.0 or newer.

Use jobs-object maps `"protected_paths": {"<step>": ["tests/**"]}` and `"allowed_paths": {"<step>": ["src/**"]}` to enforce a step's scope. Paths are relative to the Git repository root. `*` and `?` match within one component and `**` matches across directories. A protected match fails even if the allowed rule matches. Relay checks the Git-visible changes after each worker attempt, before verification. A violation stops the step with `path_rule_failed`; it cannot retry. Dependents are skipped. Inspect `path_guard` for the paths. These rules require a Git checkout and cover its tracked and non-ignored untracked changes, including committed changes. These fields need runner 1.12.0 or newer. Earlier runners reject them.

Checks that only a person can do go in the jobs object: `"manual_checks": {"<step>": ["<one-line check>"]}`. Relay never runs them or marks them as passed. It lists them in the summary with `"run_by_relay": false`. Tell the user to do them before integration. Do not put a check that a command can do here. Use `verify` for it. `"approve_before": ["<step>"]` makes the runner wait before that step until the user runs `approve-step <job ID>` or `reject-step <job ID> --reason TEXT`, or uses the dashboard or the extension. Never approve a step for the user. `approval_timeout_minutes` (1 to 1440, default 60) ends the wait with `approval_timeout`. These fields need runner 1.9.0 or newer.

At the start of the run, the runner reads `HEAD` once for each repository as `base_commit`. Worktrees without `base_from` start at `base_commit`. Leave edits uncommitted in the producer worktree so `HEAD` stays at `input_commit`. When the producer ends, the runner builds a snapshot commit from a temporary Git index. The producer's real index and `HEAD` do not change. The snapshot keeps new files, deletions and executable modes. Git ignore rules apply. The runner rejects the snapshot if the index has conflicts, if `HEAD` moved or if a submodule changed. The runner also rejects tracked and untracked paths that match a secret file pattern. It rejects a symbolic link that resolves outside the worktree.

For a `base_from` producer, the runner checks the snapshot in a separate clean worktree. The check runs with your local permissions. A producer can change files that the check runs, such as tests. For every step, use a verifier you trust. The consumer starts at the verified `snapshot_commit` only when the check passes. Runner 1.8.0 and newer add a "Runner-checked facts" block to the consumer prompt. This block includes the commits and the files from `git diff --name-status`. It includes the source's check and its result. It also gives a warning for each changed file that the source's report does not name. The upstream block is then labeled as reported and not checked. The record stores `facts_chars` and `unmentioned_files`. The runner keeps failed worktrees for inspection. The job record names the folder where the check ran in `check_cwd`. With `--out-dir`, the runner writes the check output to `<step>.check.stdout.txt` and `<step>.check.stderr.txt`. The records and the dashboards do not keep the check output.

During the run, the runner keeps snapshot refs under `refs/relay/workflows/<workflow_id>/<job_id>`. At the end of the run, the runner deletes the refs under its `workflow_id`. It also does this after an error. A worktree's `HEAD` keeps its commit while the worktree exists. Snapshot objects stay in the repository's object store until Git removes unreachable objects. The last consumer's worktree contains the whole chain of edits. In a chain, integrate only the last consumer's worktree. The runner does not merge anything into a branch. Use `worktrees list` to inspect cache worktrees. Remove a selected finished worktree with `worktrees remove <path>` only after user approval. Add `--force-dirty` only if the user approves discarding its local changes. Keep trees required for integration or restart.

A step that the runner skips has status `skipped`. Check its reason.

| Reason | Meaning |
|---|---|
| `prerequisite_failed` | A prerequisite failed. |
| `prerequisite_cancelled` | A prerequisite was cancelled. |
| `provider_stopped` | The runner stopped launches for the provider. |
| `result_missing` | A source did not give a result. |
| `result_invalid` | A source gave a result that failed validation. |
| `upstream_too_large` | The upstream block or the total context exceeds its limit. |
| `base_unverified` | The `base_from` source failed or did not pass its check. |
| `snapshot_rejected` | The runner rejected the worktree snapshot of the `base_from` source. |
| `approval_rejected` | The user rejected the step with `reject-step`. The reason is in `approval`. |
| `approval_timeout` | Nobody approved or rejected the step before `approval_timeout_minutes`. |

You cannot recover or retry a skipped step with the individual job commands. Restart an eligible workflow with `parallel --resume-from <workflow_id>` and the same jobs spec and settings, or run it again. Use `--dry-run` first. Every reused step needs a verified Git snapshot. Relay stops if the original base, a snapshot or a necessary private upstream result is unavailable. The restart needs a manifest from a runner that supports this feature.

A step in `"max_attempts": {"<step>": 2}` (1 to 3, runner 1.10.0 or newer) retries after a check exit code 1 from its own check or an earlier check when `recheck_upstream` is on. Retries after an earlier check, retries of `results_from` sources and `retry_escalation` need runner 1.13.0 or newer. Setup errors stop the step. Only use it for approved retries. The step needs `verify`. A `results_from` source can retry and gives a new result on each attempt. By default a retry uses the same model in the same tree. Set `"retry_escalation": true` in the jobs object to escalate task-routed steps with no model pin or explicit `resume`. A different model starts a fresh session in the same tree. Keep model pins and provider-specific restrictions. A retry gets redacted check output unless the jobs object has `"failure_output": false` (runner 1.14.0 or newer). `"diagnose_failures": true` adds one paid review before attempt 3 for steps with `max_attempts` 3. Use it only when approved. Read `diagnosis` in the row. Runners 1.10–1.12 only retry the step’s own check on non-producers. It stops with `repeated_failure`, `provider_stopped`, `cancelled` or a budget reason. Check `attempts` in the row.

## Supervise a job

Use dashboard for a terminal summary, dashboard --live to browse jobs and stored records or record decisions in a local browser, or dashboard --html FILE for an offline snapshot. The live dashboard has forms for CLI commands. Use the terminal if you need full command output. Use usage --compact for cost, tokens, last known quota and saving advice without a model request. Use quota to read the current quota without tokens. used_percent is the used part of a window. Use trace JOB_ID to see what a worker did before you start it again. Use performance for local job outcomes. Use the returned job ID with jobs, status, watch and explain. Inspect the worker outcome and the local verification results. Use accept or reject only for a job awaiting acceptance. Use cancel to request a stop. Confirm the final state before starting another editor. Use separate worktrees for concurrent editors.

The dashboards show the workflow ID, the exact step ID, the prerequisites, the result status, the base, input and snapshot commits, and the skip reason. The live dashboard also shows the upstream size, `base_from` and the origin folder. Run `parallel` in the terminal. The live dashboard does not start it.

Set --max-job-seconds for a dispatch deadline. The input token, output token and cost limits check reported usage before each retry. A single worker can exceed those limits. Inspect previous usage before starting a new job.

For an interrupted or failed job, use recover with a fresh prompt and --verify-json. Use retry for a fresh session. Both create a new linked job. Check the original workspace first. Preserve the approved providers and the supervisor reserve.

## Recover

Stop on permission, login, budget or rate limits. Never bypass approval or retry an exhausted provider. Report the reason, session ID and changed files. Wait only for a resumable session with a known reset under 30 minutes and work in progress. Otherwise prefer an approved fallback. Ask before transferring partial work. Review the packet before sharing it.

```bash
python3 "$RUNNER" handoff "$PACKET" --host-provider "$HOST_PROVIDER" --provider codex --compact
```

Keep safety rules enabled. Never expose secrets or add AI attribution. Confirm destructive Git operations, external transfers, pushes and deployments.
