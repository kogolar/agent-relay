<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-lockup-dark.svg">
    <img src="docs/assets/logo-lockup.svg" alt="Relay" width="420">
  </picture>
</p>

[![Tests](https://github.com/kogolar/agent-relay/actions/workflows/test.yml/badge.svg)](https://github.com/kogolar/agent-relay/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![VS Code Marketplace](https://img.shields.io/visual-studio-marketplace/v/kogolar.relay-agents?label=VS%20Code%20Marketplace)](https://marketplace.visualstudio.com/items?itemName=kogolar.relay-agents)

# Relay

**Relay lets one supervising agent route coding tasks to Gemini, Claude Code, and Codex CLI.**

Keep your main session open while workers edit code in separate Git worktrees. Relay can reserve quota for your host agent and run your tests before you review each result. If a worker hits a limit, you can pass the unfinished task to another approved provider.

[Quickstart](#quickstart) · [Install for VS Code](#vs-code) · [User guide](skills/agent-relay/GUIDE.md) · [Formerly Model Orchestrator](docs/adr/0016-rename-to-agent-relay.md)

## Table of contents

- [Why Relay](#why-relay) · [How it works](#how-it-works) · [Feature overview](#feature-overview)
- [Requirements](#requirements) · [Installation](#installation) · [Quickstart](#quickstart)
- [Supported models and routing matrix](#supported-models-and-routing-matrix) · [Core concepts](#core-concepts) · [Working outside Antigravity](#working-outside-antigravity)
- [Documentation](#documentation) · [Development and tests](#development-and-tests) · [Contributing](#contributing) · [License](#license)

## Why Relay

- **Keep quota for your own work.** Set a host provider. Relay prefers other providers and protects the last 20% of each reported host quota window by default.
- **Check the result yourself.** Give Relay a test command. See the exit code and the changed files in one job record.
- **Run independent tasks together.** Give each worker a separate checkout so one edit cannot overwrite another in the same folder.
- **Get an independent review.** Exclude the provider that wrote the code, even when no other provider is available.

## How it works

The host is the agent you work with. A worker does one task. You can also start a job from a terminal or VS Code without a host.

```text
Host agent, terminal or VS Code
  → Python runner → Route by task, permissions and quota
  → Worker CLI (claude, codex or agy)
  → Local verifier → Result in the terminal, VS Code and dashboard
```

This is the path for a verified job, called a **dispatch**. Inside Antigravity, the host can also delegate directly to native Gemini after it checks the route.

Relay runs locally. Each CLI sends the task to its own provider with your sign-in. There is no Relay server.

## Feature overview

| Feature | What it does | Command or flag |
| --- | --- | --- |
| Readiness | Check CLIs, sign-ins and cooldowns without a model request. | `preflight` |
| Routing | See the model, effort and fallback order. | `route --task-type coding` |
| Preview | Inspect the planned attempts, and the usual cost and time of your earlier jobs, without live quota checks. | `plan` or `dispatch --dry-run` |
| Verification | Run a trusted check after the worker finishes. | `dispatch --verify-json` |
| Direct work | Start one worker without a verifier or continue a session. | `run`, `resume` |
| Review | Request a read-only review from Claude or Codex. | `review --author-provider` |
| Workflows | Run independent jobs or wait for earlier steps. | `parallel --jobs-file jobs.json` |
| Handoff | Continue a stopped task with another provider. | `handoff` |
| Supervision | Follow a job, read what the worker does, and inspect why it stopped. | `watch ID`, `trace ID`, `explain ID`, `dashboard --live` |
| Decisions | See the steps, stopped jobs and results that need your decision, with the most urgent first. | `dashboard --live`, VS Code |
| Usage | See where money and tokens go and how much quota you used, and get advice to pay less. | `usage`, `quota`, `dashboard --live` |
| Comparison | Compare attempts, time, cost and results. | `metrics --by-task`, `performance`, `benchmark` |

## Requirements

- macOS or Linux with Python 3.10 or later. The runner uses only the Python standard library.
- On Windows, run `orchestrator_job.py` directly with Python for `route`, `preflight` and `capabilities`. Worker execution and the VS Code extension require macOS or Linux.
- At least one signed-in CLI for terminal jobs. Use [Claude Code](https://docs.anthropic.com/en/docs/claude-code) (`claude auth login`), [Codex CLI](https://github.com/openai/codex) (`codex login`) or the [Antigravity](https://antigravity.google) CLI (`agy`). Native Gemini in Antigravity needs no separate `gemini` CLI.
- A trusted local check command for dispatch. The quickstart uses Python and Git.

## Installation

### VS Code

Install [Relay from the VS Code Marketplace](https://marketplace.visualstudio.com/items?itemName=kogolar.relay-agents) or run this command.

```sh
code --install-extension kogolar.relay-agents
```

The extension includes the runner. It shows your jobs, the decisions that wait for you, and what your jobs cost. Open a trusted local folder in desktop VS Code 1.90 or later. Select **Relay** in the Activity Bar. In **Relay Jobs**, select **Preview and Run Job**. Choose the providers, task and check. Read the plan before you select **Run Job**.

Expand the finished job to review each diff. See the [extension guide](vscode-extension/README.md) for jobs from a selection, a file or editor text.

### Terminal and agent setup

```sh
git clone https://github.com/kogolar/agent-relay.git
cd agent-relay
```

For the [terminal quickstart](#quickstart), use this checkout directly. To let an agent find Relay, choose one install command. The installer replaces existing files at its target paths. Keep your source checkout outside those paths.

| Command | Effect |
| --- | --- |
| `./install.sh` or `./install.sh --copy` | Copy the Antigravity plugin to `~/.gemini/config/plugins/agent-relay`. |
| `./install.sh --symlink` | Link the plugin to this checkout so `git pull` updates it. |
| `./install.sh --all-clis` | Also copy the skill to `~/.claude/skills/agent-relay` and `~/.agents/skills/agent-relay` for Claude Code and Codex CLI. |
| `./install.sh --symlink --all-clis` | Link all three locations to this checkout. |
| `./install.sh --uninstall` | Remove all three installs and any old `model-orchestrator` installs. |
| `./install.sh --help` | Show the install options. |

For Antigravity alone, you can also clone directly into `~/.gemini/config/plugins/agent-relay`. Open **Customizations / Plugins** and enable **Relay**. Disable any other plugin with conflicting routing rules, such as `claude-orchestrator`.

## Quickstart

Run these five steps in the same Bash or Zsh terminal from the Relay checkout. This example uses one signed-in CLI. Only step 4 sends a task to the provider and uses model quota.

**1. Check your setup.** Find a ready provider in the output.

```sh
RUNNER="$PWD/skills/agent-relay/scripts/orchestrator_job.py"
python3 "$RUNNER" preflight
```

**2. Check the route.** Set `PROVIDER` to `claude`, `codex` or `gemini`. Choose only a provider you trust with this task.

```sh
PROVIDER=claude
python3 "$RUNNER" route --outside-antigravity --task-type coding --allow-provider "$PROVIDER"
```

**3. Preview the job.** The worker will read the plugin name and write it to a new file in a separate worktree. The verifier checks the file against the expected name, `Relay`.

```sh
TASK='Read plugin.json. Write its displayName as one line in relay-demo.txt. Change nothing else.'
CHECK='["python3","-c","import pathlib, sys; sys.exit(pathlib.Path(\"relay-demo.txt\").read_text().strip() != \"Relay\")"]'
python3 "$RUNNER" plan --outside-antigravity --task-type coding --allow-provider "$PROVIDER" \
  --worktree --prompt "$TASK" --verify-json "$CHECK"
```

If you saved defaults in the dashboard **Settings** tab, add `--ignore-settings` to steps 3 and 4. A saved model pin can conflict with `--allow-provider`.

**4. Run the verified dispatch.** Check the plan first. A passing check gives `verified: true` and leaves the job in `awaiting_acceptance`.

```sh
python3 "$RUNNER" dispatch --outside-antigravity --task-type coding --allow-provider "$PROVIDER" \
  --worktree --prompt "$TASK" --verify-json "$CHECK"
```

**5. Open the live dashboard.** Run the command and open the local URL it prints.

```sh
python3 "$RUNNER" dashboard --live
```

Select **Needs action**. Open the job and check that `relay-demo.txt` contains `Relay` in the reported worktree. Record your decision. Approval and rejection leave the files in place. Press Ctrl+C in the terminal to stop the dashboard.

## Supported models and routing matrix

| Provider | Models |
| --- | --- |
| Gemini | Gemini 4 Neon, Gemini 4 Carbon, Gemini 4 Hydrogen |
| Claude Code | `claude-haiku-5-5`, `claude-sonnet-5-5`, `claude-sonnet-5-6`, `claude-opus-5-5`, `claude-opus-5-6`, `claude-fable-5-2` |
| Codex CLI | `gpt-6-luna`, `gpt-6.1-terra`, `gpt-6.2-sol`, `gpt-6.3-astra` |

The table shows the starting order for `route --task-type`. Read each row from left to right. Policy, host quota, provider restrictions and local availability can change the selection. For Gemini model flags, use `gemini-4-neon`, `gemini-4-carbon` or `gemini-4-hydrogen`.

| Task type | First choice | Effort | Fallback order |
| --- | --- | --- | --- |
| `orchestration` | Gemini 4 Neon | `medium` | `claude-sonnet-5-6` → `gpt-6.2-sol` |
| `ui_prototype` | Gemini 4 Neon | `medium` | `claude-sonnet-5-6` → `gpt-6.1-terra` |
| `coding` | `claude-sonnet-5-6` | `medium` | `gpt-6.2-sol` → Gemini 4 Neon |
| `tests_fast` | `gpt-6.2-sol` | `medium` | `claude-sonnet-5-6` → Gemini 4 Hydrogen |
| `scan_triage` | `claude-haiku-5-5` | `medium` | `gpt-6-luna` → Gemini 4 Hydrogen |
| `visual_budget` | `gpt-6.1-terra` | `medium` | Gemini 4 Neon → `claude-sonnet-5-6` |
| `migration_terminal` | `gpt-6.3-astra` | `high` | `claude-opus-5-6` → Gemini 4 Carbon |
| `architecture_refactor` | `claude-opus-5-6` | `high` | `gpt-6.3-astra` → Gemini 4 Carbon |
| `long_context` | Gemini 4 Neon | `medium` | `gpt-6.2-sol` → `claude-sonnet-5-6` |
| `security_review` | Gemini 4 Carbon | `high` | `gpt-6.3-astra` → `claude-opus-5-6` |
| `security_long_context` | Gemini 4 Carbon | `high` | `gpt-6.3-astra` → `claude-opus-5-6` |
| `review` | `gpt-6.3-astra` | `high` | `claude-opus-5-6` → Gemini 4 Carbon |
| `extreme_debug` | `claude-fable-5-2` | `high` | `gpt-6.3-astra` → `claude-opus-5-6` → Gemini 4 Carbon |

For `review` and `security_review`, supply `--author-provider`. Relay excludes that provider from the entire row. For example, use `route --task-type review --author-provider claude` for code that Claude wrote.

## Core concepts

### Routing policy and host quota

Set `--host-provider gemini` in Antigravity, `--host-provider claude` in Claude Code or `--host-provider codex` in Codex. Without a host, Relay keeps no reserve. Repeat `--allow-provider` to permit more than one provider.

| `--routing-policy` | How Relay selects a worker |
| --- | --- |
| `balanced` (default) | Prefer another provider, then follow the task order. |
| `economy` | Prefer another provider and smaller models for routine coding, tests and triage. Compare estimated input and output prices. |
| `quality` | Use high effort and the premium model order for the task. Keep the host reserve. |

Relay skips providers on cooldown or with confirmed exhaustion. A direct run stops before launch if the provider reports exhaustion. Set `--host-reserve-percent` to change the 20% threshold. Relay blocks a shared worker at or below that threshold in any reported window.

Native Gemini uses local cooldowns. When host quota is unknown, Relay blocks shared work unless you approve `--allow-unknown-host-quota`. This option cannot override a known limit. Relay allows one shared foreground worker per provider and cache. Detached Claude sessions need a different host if you set one.

<details>
<summary>Quota checks, model preferences and effort</summary>

Relay uses your existing sign-in to read quota from the Codex app server (5-second timeout), Claude Code (`claude -p "/usage"`, 15 seconds) and `agy` (15 seconds). The read starts no model and costs no tokens. The full `route` report shows status, remaining percentage and reset time when available. A failed or unsupported read gives unknown quota. A non-host provider can still run. Dry runs use local checks. Worker arguments that can change the account or backend, such as `--bare` for Claude, skip the live read.

The router checks installed CLIs, the Codex model cache and effort limits. `capabilities` distinguishes cached Codex levels from local policy. Native Gemini features remain unknown. Repeat `--require-capability` to filter by runner support. Supply the actual inputs separately. Check remote access, prices and comparative quality separately.

Set `--risk` independently of `--complexity`. Low and standard risk keep a medium effort floor. High risk, complex work and extreme work use at least high effort. Orchestration can therefore use medium or high. Extreme complexity keeps the task provider order. An approved extreme retry can use `xhigh` or stay at high if the model lacks it.

Use `--preferred-model` and `--preferred-effort` to keep fallback available. A dispatch pin (`--model` and `--effort`) takes priority and fixes one attempt. A pinned comparison can request higher effort. All policies keep provider restrictions, review independence and cooldowns.

</details>

### Verified dispatch and retries

A worker must return a valid final answer. For `dispatch`, your check must also pass. Relay runs the JSON argument list directly in the worker folder with your permissions, without a shell. **Use a trusted check.** A worker can change code that the check runs.

Relay looks for the program of the check before it starts a worker. If the program is not on your `PATH`, the dispatch stops and costs nothing.

| Verifier exit code | Result |
| --- | --- |
| `0` | Review the answer and diff. Use `accept ID` or `reject ID` to record your decision. Neither changes files or merges code. |
| `1` | Only a successful worker followed by this code can trigger a retry. The default is one attempt. Permit more with `--max-attempts 2` or `--max-attempts 3`. |
| Other | Relay stops for a setup failure. If your tool returns 1 for setup errors, wrap it or keep one attempt. |

Retries use the same directory. With the same provider and model, Relay reuses the session when possible. It sends a short diagnostic and a redacted part of the check output, without loading skills again. Redaction uses patterns and can miss a secret. If your check prints private data, use `--no-failure-output` (runner 1.14.0 or newer). With `--max-attempts 3`, `--diagnose-failures` asks a different provider for the cause before the last attempt. See [ADR-0038](docs/adr/0038-failure-diagnosis.md). A new session starts with the original task. See [checks and retries](skills/agent-relay/GUIDE.md#how-the-check-and-the-retries-work) and [job recovery](skills/agent-relay/GUIDE.md#recover-or-retry-a-stopped-job).

<details>
<summary>Context, baselines, limits and recovery</summary>

Use `--context-file task.json` with `run` or `dispatch`. The object can contain an `objective` string and string lists for `files`, `symbols`, `decisions`, `constraints`, `previous_attempts` and `acceptance`. Relay removes duplicates and rejects blocks over 16,000 characters. It does not open the listed files.

`dispatch --baseline` runs a repeatable check before the worker in its workspace. Relay compares diagnostic fingerprints and reports added, resolved and remaining test IDs for recognized failures. A setup error stops launch. The final check must still pass.

An approved three-attempt coding job can use Sonnet medium, Sonnet high and Astra high. Relay sends recognized test names or error codes. Setup errors and repeated nonempty diagnostics stop retries. Inspect `attempts`, `skipped_attempts` and `stop_reason` even if a later launch fails.

`--timeout` limits each worker attempt. `--max-job-seconds` covers planning, workers and checks across attempts. Setup such as quota reads can finish before the next deadline check. Relay requests process group termination. If the OS refuses, Relay stops the direct child and warns you to check descendants. Dispatch returns 130 on cancellation and 124 on timeout.

`--max-input-tokens`, `--max-output-tokens` and `--max-job-cost-usd` check cumulative reported usage before retries. Missing usage stops the next attempt. One attempt can exceed a limit. Claude also gets the remaining dollar budget. The verifier can still run after a worker reaches a usage limit.

Use the returned job ID with `status ID` for a snapshot or `watch ID` for JSON lines. A workflow step in `approve_before` waits until you run `approve-step ID` or `reject-step ID --reason TEXT`. The live dashboard shows the results that you approve. After `cancel ID`, confirm that the worker or verifier stopped. Check the directory and previous spend. Preview `recover ID` or `retry ID` with `--dry-run`, a new prompt and a trusted verifier. Both keep the original restrictions, including review exclusions. Each linked dispatch has a new usage allowance. Recovery can reuse a session. Retry starts fresh.

</details>

### Parallel jobs and worktrees

Run `parallel --jobs-file jobs.json` in the terminal. The default is two concurrent workers. `--max-workers` limits concurrency. Queued jobs still run unless blocked. Submit fewer jobs to reduce total usage.

Give each editor a distinct `worktree` label. Relay reads `HEAD` once per repository as `base_commit`. Detached worktrees start there unless you specify `base_from`. Uncommitted changes stay in the original folder. Keep the reported paths until you integrate your changes.

Editors in one batch queue on the same Git worktree root. Separate controllers with the same cache reject overlapping edits. Dispatch keeps the workspace through verification and retries.

### Dependent jobs

Use unique step IDs and set each provider. A task type selects a model within that provider. A step can also set `risk`, `complexity`, `routing_policy` and inline `context`. See the [example jobs file](skills/agent-relay/GUIDE.md#workflows-with-many-steps).

| Field | What the next step gets |
| --- | --- |
| `depends_on` | Wait for worker success. This gives no supervisor approval and merges no files. |
| `results_from` | Receive structured results as prompt data. Requires runner 1.3.0 or later. |
| `base_from` | Start from one prerequisite’s verified code snapshot. Set `verify` on the source. Both fields require runner 1.4.0 or later. |

Include each source in `depends_on`. Check the `runner` field of the `--version` JSON output first. Runner 1.3.0 rejects `base_from` and `verify`. Older versions ignore them. Failed prerequisites skip dependent steps. Independent branches continue. Restart an eligible workflow or run it again for skipped steps.

Give `verify` to every step that changes files when a later step depends on it. `parallel` warns about each such step without `verify` (`ungated_steps`). Strict mode (`--strict-gates`, `"strict_gates": true` in a jobs object, or the saved setting) stops the workflow before launch. `"recheck_upstream": true` in a jobs object runs the checks of the earlier `base_from` steps again after each step's own check. A jobs object needs runner 1.7.0 or later. See [Checks between steps](skills/agent-relay/GUIDE.md#checks-between-steps).

Some checks need a person. List them per step in the jobs object, and add `approve_before` when a step must wait for your decision (runner 1.9.0 or newer):

```json
{"manual_checks": {"build": ["Open /login and see the new banner"]},
 "approve_before": ["deploy"], "approval_timeout_minutes": 60,
 "jobs": [{"id": "build", "prompt": "..."}, {"id": "deploy", "depends_on": ["build"], "prompt": "..."}]}
```

Relay never runs manual checks and never marks them as passed. The summary lists them with `"run_by_relay": false`. Before `deploy` starts, the runner waits until you run `approve-step <job ID>` or `reject-step <job ID> --reason TEXT`, or use the buttons in the live dashboard or the VS Code extension. A rejection or a timeout skips the step with `approval_rejected` or `approval_timeout`. Unlike `verify`, manual checks do not gate a step by themselves.

A workflow step does not retry by default. `"max_attempts": {"build": 3}` in the jobs object gives `build` up to three attempts (runner 1.10.0 or newer). The step needs `verify`. A check exit code 1 from its own check or an earlier check when `recheck_upstream` is on can start another attempt, in the same tree. Setup errors stop the step. The retry gets a redacted part of the check output. Set `"failure_output": false` in the jobs object to turn this off, or `"diagnose_failures": true` to get a review before attempt 3 (runner 1.14.0 or newer). Retries after an earlier check, retries of result producers and `retry_escalation` need runner 1.13.0 or newer. The model stays the same by default. Use `"retry_escalation": true` in the jobs object to opt in for task-routed steps with no model pin or explicit `resume`. Runners 1.10–1.12 only retry the step’s own check on non-producers. See [Checks between steps](skills/agent-relay/GUIDE.md#checks-between-steps) and [ADR-0026](docs/adr/0026-workflow-step-retries.md).

Restart a finished workflow with `parallel --resume-from <workflow_id> --jobs-file jobs.json`. Use the original jobs specification and execution settings. Relay reuses successful steps with verified Git snapshots and starts only the remaining steps in fresh worktrees. It keeps the original pinned base. If a required commit or private `results_from` answer is unavailable, the restart stops before launch. The command needs a workflow manifest from a runner that supports restart. Use `--dry-run` to check eligibility. See [ADR-0042](docs/adr/0042-workflow-restart.md).

Use `workflow_budget_usd` in a jobs object to limit which steps the runner starts (runner 1.11.0 or newer). Each step needs its own `max_budget_usd` reservation. Actual provider spend can exceed a reservation. See the [workflow budget rules](skills/agent-relay/GUIDE.md#checks-between-steps).

From runner 1.8.0, a result can also have `rejected` and `commands_run`. A step with `base_from` gets a "Runner-checked facts" block before the upstream results. This block includes the commits and the files from `git diff --name-status`. It also includes the source's check and its result. Relay adds a warning for each changed file that the source's report does not name. The upstream results are then labeled as reported and not checked. See [What the next step gets](skills/agent-relay/GUIDE.md#what-the-next-step-gets) and [ADR-0024](docs/adr/0024-runner-checked-facts.md).

<details>
<summary>Result limits, snapshot checks and Git cleanup</summary>

`parallel` and its dry run show `runner_version`. Relay rejects duplicate IDs, missing prerequisites and cycles before launch. Use a shared checkout for sequential steps that inspect the same files. Producers, result consumers and steps that pass or receive code start fresh sessions.

Missing, invalid or oversized results skip the consumer. Relay omits producer results from job records and normal output. It saves a result in the local job text only when you must approve it. Raw `--out-dir` streams can retain them. Consumer answers can repeat them. See the [result schema, size limits and token estimate](skills/agent-relay/SKILL.md#pass-results-to-a-later-step).

```json
[
  {"id":"impl","provider":"claude","task_type":"coding","worktree":"impl",
   "verify":["python3","-m","unittest"],"prompt":"Add the parser function and unit tests."},
  {"id":"extend","depends_on":["impl"],"base_from":"impl","provider":"codex","task_type":"coding",
   "worktree":"extend","prompt":"Use the parser function in the CLI."}
]
```

Give each step with `base_from` a separate worktree in the same repository. A step with only `verify` can also run in the shared checkout. Its check then runs there while the step holds the checkout. Relay never merges snapshots. Relay uses a temporary Git index to make the source snapshot. It keeps the real index and `HEAD` unchanged. Relay rejects conflicts, a moved `HEAD` and changed submodules. It also rejects paths that match secret patterns, including untracked paths. It rejects symlinks that point outside the worktree.

Relay runs the trusted check in a clean worktree at the snapshot. Only a passing `snapshot_commit` can start the consumer. Look for `base_unverified` or `snapshot_rejected` on skipped jobs. Relay keeps failed worktrees for inspection.

Relay removes temporary refs under `refs/relay/workflows/<workflow_id>/<job_id>` at the end of the run, including after errors. Worktree heads retain their commits. Unreachable objects can remain until Git cleans them up. Integrate only the last worktree in a chain. See the [snapshot rules and skip reasons](skills/agent-relay/SKILL.md#start-a-step-from-verified-code).

Use `worktrees list` to inspect the cache. Use `worktrees remove <path>` to remove a selected finished worktree. Accept or reject pending reviews first. If the tree has local changes, add `--force-dirty` only after you confirm that you can discard them. Cleanup can make a workflow snapshot unavailable. See the [cleanup rules](skills/agent-relay/GUIDE.md#remove-finished-worktrees).

</details>

### Handoff packets

A rate limit stops the worker. Follow the reported recommendation. Wait only for a resumable session with work in progress and a known reset under 30 minutes. Otherwise, inspect the packet in `handoffs/`. It can contain the prompt, file paths and diffs. Get approval before you share it with another provider.

```sh
python3 "$RUNNER" handoff "$PACKET" --provider codex --model gpt-6.3-astra --effort high --dry-run
```

Set `PACKET` to the reported file path first. Remove `--dry-run` to continue. For the original session, `resume` restores the saved directory, model and effort. Supply them for older sessions that lack these settings. Native Gemini and detached Claude jobs have separate lifecycles. Use `wait` for detached Claude jobs. See the [exit codes](skills/agent-relay/GUIDE.md#exit-codes).

### Dashboards

Use `dashboard --watch 5` for a terminal view or `dashboard --html jobs.html` for a searchable offline copy. Choose a new filename each time. Counts cover all foreground jobs in the cache. `--limit 20` shows 20 recent jobs or sets the live page size. Dashboard views read local records. The live dashboard also reads the provider quota every 3 minutes, without tokens. Change the interval or turn it off with **Check automatically** in the **Usage** tab.

The [live dashboard](skills/agent-relay/GUIDE.md#the-dashboard) updates **Jobs** every two seconds. Search the cache, inspect attempts, request cancellation or record a decision. Workflow details include step IDs, prerequisites, result status, base, input and snapshot commits, and skip reasons. The live view also shows upstream size, `base_from` and the origin folder.

The [Usage tab](skills/agent-relay/GUIDE.md#usage-tab) shows cost, tokens and results by model, task and project. It also shows the used part of each quota window, and if you use it faster than the time passes. It gives advice from fixed rules and makes no model requests. **All spend for each day** adds your other Claude Code and Codex chats from their local logs. To turn this off, see [chats outside Relay](skills/agent-relay/GUIDE.md#chats-outside-relay). `usage` prints the same report as JSON. See [quota checks](skills/agent-relay/GUIDE.md#quota-checks) for the interval.

![The Usage tab with the Relay cost for each day, the cost of each model, and the used quota of Claude, Codex and Gemini. The data is a demo.](docs/assets/dashboard-usage.png)

**Needs action** in the **Jobs** tab lists the workflow steps that wait for approval, the jobs that stopped in the last 3 days, and the results that wait for a review.

Use **Commands** to preview and confirm supported commands. Use the terminal for full output and `parallel`. **Stored records** shows local usage and the cache inventory. **Settings** saves defaults in `settings.json`. See [dashboard settings](skills/agent-relay/GUIDE.md#dashboard-settings) and [which setting wins](skills/agent-relay/GUIDE.md#which-setting-wins). Use `--ignore-settings` on supported commands to skip saved defaults.

### Metrics and model comparisons

`metrics` groups local foreground usage by model and effort. `metrics --by-task` includes all attempts across models, even paid failures. Measure parent agents, native Gemini and detached jobs separately. `performance` groups jobs by task, complexity, risk and initial model and effort. It attributes retries to the first selection.

First-pass rates use verified checks. Approval and rejection rates use explicit decisions. Median and 95th percentile times include worker and verifier attempts. Reported costs and token counts do not establish subscription charges.

<details>
<summary>Cost estimates and reproducible benchmarks</summary>

If a provider omits cost, Relay estimates it only when both token counts are positive and both catalog rates are known. Estimates use the base input and output rates, and the lower rate for cached input if the price list has it. They do not include long-context rates or your account pricing. Reports identify estimates separately. Combined cost stays unknown if any attempt lacks both a report and an estimate. Budgets use reported usage.

For a single-model comparison, pin `--model` and `--effort`. Compare the same 30 to 50 representative tasks in fresh worktrees at one commit. Include regression tests and identical checks. Use a separate `AGY_ORCHESTRATOR_CACHE_DIR` for each comparison.

The [sample suite](docs/benchmark-coding.json) has five Python tasks. This preview makes no model requests and shows ten trials.

```sh
python3 "$RUNNER" benchmark --task-type coding --suite docs/benchmark-coding.json \
  --models claude-sonnet-5-6,gpt-6.2-sol --efforts medium \
  --allow-provider claude --allow-provider codex --host-provider codex
```

Use an isolated test repository. Review every prompt and command. Add `--execute` only after approval for all trials. Each trial uses one pinned attempt in a fresh detached worktree at the same commit. Relay keeps the worktrees and reports their paths. A failed quality check counts as a measurement. Provider and setup errors stop the comparison.

Benchmark reports stay separate. Pass `--benchmark-id ID` to `route`, `plan` or `dispatch` to use a completed report in the same cache. Match the task, complexity and risk. Relay ranks eligible candidates by first-pass rate at the requested effort. It needs two comparable candidates with at least five distinct cases each. Balanced and economy keep their host preferences. Omit the ID to restore static ranking.

</details>

### Safety defaults

- Finish small tasks in the host session. For larger tasks, give one worker the known files, constraints and acceptance checks. Avoid a second scan. Request separate review for high-risk changes or when asked.
- Keep the default lean context. Use `skills search review` to find local skills and `--skill NAME` to load only the requested skill. Use a `model-worker` subagent for separate context. Relay sets `AGY_ORCHESTRATOR_WORKER=1` to prevent nested delegation.
- Dispatch normally returns the final answer and check status. `--full-output` adds raw transcripts and verifier output. Use `--compact` with `route`, `run`, `resume`, `unblock`, `parallel`, `review` or `handoff` to reduce output.
- Review every diff. Relay does not commit to your branches, merge or push. Use Git to keep or undo edits.

**Local data.** Relay uses `~/.cache/agy-orchestrator/` unless you set `AGY_ORCHESTRATOR_CACHE_DIR`. Start the dashboard with the same cache. Keep active worktrees during cleanup. The [job records](skills/agent-relay/GUIDE.md#where-relay-keeps-data) in `jobs/` contain paths, session IDs, routing, usage and check status. They omit prompts, verifier commands and transcripts.

Relay saves prompts and final answers separately in `job-text/` by default. It withholds result producers’ answers, except when a step in `approve_before` waits for your approval of them. Use `--no-record-job-text` to stop saving job text. Existing provider traces and handoffs can still be visible in the dashboard. See [ADR-0022](docs/adr/0022-dashboard-job-text.md). Usage records exclude prompts, paths, session IDs and transcripts. `--no-record-metrics` affects only metrics.

## Working outside Antigravity

Claude Code, Codex CLI or any terminal can run `orchestrator_job.py` even when Antigravity has no quota. Install the skill with `./install.sh --all-clis` to let either agent supervise. You can also use the installed plugin runner at `~/.gemini/config/plugins/agent-relay/skills/agent-relay/scripts/orchestrator_job.py`.

For example, ask Claude Code to route a coding task to Codex. The equivalent route check is below.

```sh
python3 "$RUNNER" route --outside-antigravity --host-provider claude --allow-provider codex --task-type coding
```

Set `AGY_ORCHESTRATOR_HOST_PROVIDER` for automation. A command flag takes precedence. Claude and Codex hosts select CLI routes. For Gemini outside the editor, use `--outside-antigravity` and choose `--provider gemini --gemini-backend agy` for a direct run. The standalone Gemini CLI cannot enforce the requested effort.

If Gemini also supervises, set `--host-provider gemini` with `--outside-antigravity` from the start. A later resume, retry or handoff cannot add that permission. Inside Antigravity, use native Gemini only when the route selects it. Keep one native worker active per supervising session.

## Documentation

- [Relay user guide](skills/agent-relay/GUIDE.md) · [Terminal commands](skills/agent-relay/GUIDE.md#command-reference) · [Troubleshooting](skills/agent-relay/GUIDE.md#troubleshooting). The live **Guide** tab shows the same guide.
- [VS Code settings](skills/agent-relay/GUIDE.md#vs-code-extension-settings) · [VS Code extension changelog](vscode-extension/CHANGELOG.md)
- [Agent skill](skills/agent-relay/SKILL.md) · [Architecture decision records](docs/adr/README.md) · [Contributing](CONTRIBUTING.md) · [Security policy](SECURITY.md)

## Development and tests

Run the unit tests from the repository root with Python 3.10 or later.

```sh
python3 -m unittest discover -s skills/agent-relay/scripts -p 'test_*.py' -v
```

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md) before you submit a change. Follow [SECURITY.md](SECURITY.md) to report a security problem.

## License

[MIT](LICENSE)
