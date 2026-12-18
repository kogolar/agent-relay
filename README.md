<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-lockup-dark.svg">
    <img src="docs/assets/logo-lockup.svg" alt="Relay" width="420">
  </picture>
</p>

# Relay for Antigravity

Relay was called Model Orchestrator before. See [ADR-0016](docs/adr/0016-rename-to-agent-relay.md).

[![Tests](https://github.com/kogolar/agent-relay/actions/workflows/test.yml/badge.svg)](https://github.com/kogolar/agent-relay/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![VS Code Marketplace](https://img.shields.io/visual-studio-marketplace/v/kogolar.relay-agents?label=VS%20Code%20Marketplace)](https://marketplace.visualstudio.com/items?itemName=kogolar.relay-agents)

A zero-dependency Antigravity plugin that orchestrates **native Gemini 4** (`Gemini 4 Neon`, `Gemini 4 Carbon`, `Gemini 4 Hydrogen`), **Claude CLI** (`claude-haiku-5-5`, `claude-sonnet-5-5`, `claude-opus-5-5`, `claude-fable-5-2`), and **Codex CLI** (`gpt-6-luna`, `gpt-6.1-terra`, `gpt-6.2-sol`, `gpt-6.3-astra`) under one smart routing and safety layer.

## Table of contents

- [Documentation](#documentation)
- [Economy defaults](#economy-defaults)
- [Execution policy](#execution-policy)
- [Verified execution](#verified-execution)
  - [Supervise foreground jobs](#supervise-foreground-jobs)
  - [Dispatch limits](#dispatch-limits)
  - [Choose a model](#choose-a-model)
  - [Compare models](#compare-models)
  - [Context and verification](#context-and-verification)
  - [Dependent jobs](#dependent-jobs)
  - [VS Code extension](#vs-code-extension)
  - [Local dashboards](#local-dashboards)
  - [Single-model comparisons](#single-model-comparisons)
- [Architecture](#architecture)
- [Requirements](#requirements)
- [Installation](#installation)
  - [Option 1: Install script (recommended)](#option-1-install-script-recommended)
  - [Option 2: Clone directly into Antigravity's plugins folder](#option-2-clone-directly-into-antigravitys-plugins-folder)
- [Model Routing Matrix](#model-routing-matrix)
- [CLI Quickstart](#cli-quickstart)
- [Working Outside Antigravity (Backup Orchestrator Mode)](#working-outside-antigravity-backup-orchestrator-mode)
- [Development & Tests](#development--tests)
- [License](#license)

## Documentation

Read the full [Relay user guide](skills/agent-relay/GUIDE.md). It explains how Relay works, how to start a job from VS Code and from the terminal, each dashboard tab, every dashboard setting and VS Code extension setting, and which setting takes precedence. The live dashboard shows the same guide in its **Guide** tab.

**Not only for Antigravity.** The runner is a standalone Python CLI. Claude Code and Codex CLI users can install the skill with `./install.sh --all-clis` and route work across the CLIs that are signed in. See [Working Outside Antigravity](#working-outside-antigravity-backup-orchestrator-mode).

## Economy defaults

Finish small tasks in the current session. Delegate once when a specialist adds value. Give the worker known files and acceptance checks before it investigates. Avoid a second repository scan. Use independent review for high-risk changes or by request. The host agent follows these instructions. The Python runner enforces the limits below.

| Control | Default | Override |
| --- | --- | --- |
| Dispatch attempts | 1 | `--max-attempts 2` or `3` |
| Parallel workers | 2 concurrent jobs | `--max-workers N` |
| Reasoning | Medium for routine work, high for complex and extreme work | Extreme retries can use xhigh |
| Dispatch output | Final answer and check status | `--full-output` |
| Local foreground usage records | On | `--no-record-metrics` |
| Saved prompts and answers for the dashboard | On | `--no-record-job-text` |

The parallel limit controls concurrency. All queued jobs still run unless a provider stops. For the lowest usage, submit fewer jobs. Use `--compact` for route, run, resume, unblock, parallel, review and handoff to reduce output sent back to the parent.

## Execution policy

The router checks local CLI availability, the Codex model cache, model effort limits and provider cooldowns. Run `preflight` to check login status. The route table gives preferences. Remote access, prices and comparative quality require separate checks.

- Use `run` for one explicit job. Use `dispatch` for a verified job with bounded retries.
- Use `--author-provider` for independent reviews. The router excludes that provider even when all other providers are unavailable.
- Use `resume` with a session ID. The runner restores the saved directory, model and effort. For older sessions, supply the original directory, model and effort.
- Use `--worktree` for parallel editing. The runner creates a detached Git worktree from HEAD under the local cache. Uncommitted changes stay in the original directory. Keep the reported path until you integrate your changes.
- Routing checks live included quota through the Codex app server and the Antigravity CLI. It skips a provider that reports exhaustion and selects the next allowed model. An explicit run stops before launch if the provider reports exhaustion. The `route` response includes each candidate's quota status, remaining percentage, and reset time when available.
- Quota reads use the provider CLI's existing sign-in and time out after five seconds for Codex or 15 seconds for Antigravity. Exact exhaustion blocks a launch. A failed or unsupported read gives `unknown`, so the provider can still run. Claude and native Gemini inside Antigravity use the local cooldown check. Dry runs use local checks. Explicit worker arguments that can change the account or backend skip the live read.
- Pass `--host-provider gemini` in Antigravity, `--host-provider claude` in Claude Code, or `--host-provider codex` in Codex. Balanced routing prefers an eligible worker from another allowed provider and protects the last 20% of each reported host quota window. Set a different floor with `--host-reserve-percent`. If host quota is unknown, shared workers require explicit approval through `--allow-unknown-host-quota`. The override applies only to unknown quota.
- The runner permits one shared foreground worker per provider and local state directory. A concurrent shared launch returns a reason. Detached Claude sessions need a different host provider. Inside Antigravity, follow the route result before native Gemini delegation. Keep one native worker active in the supervising session.
- A rate limit stops the worker. Follow the reported recommendation. Wait only for a resumable session with a known reset under 30 minutes. Review the handoff packet before sharing it with another provider.

## Verified execution

Preview the plan first. Use only providers that you have permission to use.

```bash
RUNNER=skills/agent-relay/scripts/orchestrator_job.py
python3 "$RUNNER" dispatch --task-type coding \
  --allow-provider claude --allow-provider codex \
  --verify-json '["python3","-m","unittest","discover","-s","skills/agent-relay/scripts"]' \
  --prompt "Fix the failing tests and preserve existing behavior." \
  --dry-run
python3 "$RUNNER" metrics --by-task
```

Remove `--dry-run` to execute. The verifier runs locally in the worker directory with your permissions. Supply trusted arguments only. The runner starts the command directly without a shell. Use exit code 0 for success, 1 for a quality failure and another code for a setup failure. If your test tool uses 1 for setup errors, wrap it or set `--max-attempts 1`.

With retries enabled, only a successful worker followed by verifier exit code 1 can trigger another attempt. The runner reuses an available session for the same provider, model and directory. It sends a short follow-up and skips skill reinjection. A model change or unavailable session starts a fresh worker with the original task. All attempts use the same directory.

For example, an approved three-attempt coding job can use Sonnet medium, Sonnet high and Astra high. Extreme jobs start at high. An explicit pinned benchmark may request a higher effort.

### Supervise foreground jobs

Set `AGY_ORCHESTRATOR_HOST_PROVIDER` or pass `--host-provider` on each command. The flag takes precedence. A Claude or Codex host selects CLI routes outside Antigravity. A Gemini host uses native Gemini inside Antigravity. When you use Gemini in Antigravity and call the runner from another tool, also pass `--outside-antigravity`. Relay then sends Gemini work through `agy` and keeps the host reserve. The job saves this choice, and a later resume, retry or handoff cannot add it. Without a host, legacy calls have no supervisor reserve. Set the host explicitly in automation.

Use `plan` with the same arguments as `dispatch` to preview a job. It makes no live quota checks. A successful foreground worker returns a job ID in JSON. Use `--compact` for direct runs. A valid final answer is required. A dispatch also requires a passing verifier. Inspect the changes and results before acceptance.

| Command | Action |
| --- | --- |
| `jobs` | List foreground jobs in the current cache. |
| `status ID`, `watch ID` | Read a snapshot or follow state changes as JSON lines. |
| `explain ID` | Show the recorded selection, attempts and stop reason. |
| `cancel ID` | Ask the running controller to stop its worker or verifier. Check the final state. |
| `accept ID`, `reject ID` | Decide a job in `awaiting_acceptance`. Neither command changes files or merges code. |
| `recover ID` | Start one linked dispatch. Reuse the saved session when available. |
| `retry ID` | Start one linked dispatch with a fresh session in the same directory. |

Recovery and retry require a new prompt and a trusted verifier. They keep the saved model, effort, directory, provider limits and review restrictions. A new job gets its own usage allowance. Check the previous spend first. Use `--dry-run` to preview. Inspect the working directory before recovering an interrupted job. Confirm that the old worker has stopped.

```bash
python3 "$RUNNER" jobs
python3 "$RUNNER" status "$JOB_ID"
python3 "$RUNNER" explain "$JOB_ID"
python3 "$RUNNER" recover "$JOB_ID" --prompt "Finish the remaining test fix." \
  --verify-json '["python3","-m","unittest","discover","-s","skills/agent-relay/scripts"]' --dry-run
```

The runner stores local job records under `AGY_ORCHESTRATOR_CACHE_DIR/jobs`. The default directory is `~/.cache/agy-orchestrator/jobs`. These records contain paths, session IDs, routing decisions, usage and check status. They omit prompts, verifier commands and transcripts. The runner saves each job's prompt and final answer in a separate file under `AGY_ORCHESTRATOR_CACHE_DIR/job-text`, for the dashboard only. A workflow producer's answer is not saved. Use `--no-record-job-text` or the dashboard setting to stop this ([ADR-0022](docs/adr/0022-dashboard-job-text.md)). The separate handoff packets can contain prompts and diffs. Review them before sharing. The `--no-record-metrics` flag affects the metrics report only.

Foreground editors in one parallel batch queue on the Git worktree root. Separate controllers using the same cache reject an overlapping editor. The dispatch keeps ownership through verification and retries. Give independent editors separate worktrees to run concurrently. Detached sessions and native Gemini use their own lifecycle. Use `wait` for detached Claude jobs. It returns 0 for success, 1 for failure, 3 for blocked, 4 for quota, 5 for authentication, 6 for a missing session and 124 for timeout.

### Dispatch limits

Use `--max-job-seconds` to limit the combined worker and verification time across attempts. Planning time counts toward the limit. Setup operations such as quota reads can finish before the runner checks the deadline. The runner requests termination of the process group. If the OS denies this, it stops the direct child and warns you to check descendants. Dispatch returns 130 on cancellation and 124 on timeout.

Use `--max-input-tokens`, `--max-output-tokens` and `--max-job-cost-usd` to limit retries. The runner checks cumulative reported usage between attempts. Missing usage stops the next attempt. One attempt can exceed a limit. Claude also receives the remaining dollar budget. The verifier can still run after the worker reaches a usage limit.

Retries get a short diagnostic with recognized test names or error codes. Setup failures and repeated nonempty diagnostics stop retries. Inspect `attempts`, `skipped_attempts` and `stop_reason` even if a later provider fails to start.

### Choose a model

Use `capabilities` for the local CLI adapter features and effort levels. The report distinguishes cached Codex levels from local policy. It cannot confirm remote access. Native Gemini features remain unknown. Repeat `--require-capability` to require more than one feature. The filter checks runner support. Supply any actual inputs separately through the applicable worker command.

| Routing policy | Selection |
| --- | --- |
| `balanced` (default) | Prefer a different provider from the supervisor. Then use task order. |
| `economy` | Use smaller models for routine coding, tests and triage. Prefer a different provider and then lower estimated input plus output prices. |
| `quality` | Use high effort and the task's premium model order. The supervisor quota reserve still applies. |

Use `--risk low`, `--risk standard` or `--risk high` independently of `--complexity`. High risk raises automatic effort to high. Low risk keeps the medium effort floor. Extreme complexity retains the task's provider order. On an approved extreme retry, a candidate that lacks xhigh can still use high. Explicit model pins keep priority. All modes enforce provider restrictions, review independence and cooldowns.

```bash
python3 "$RUNNER" capabilities
python3 "$RUNNER" route --task-type coding --risk high --routing-policy balanced \
  --host-provider codex --allow-provider claude --allow-provider codex
python3 "$RUNNER" performance
```

The performance report groups jobs by task, complexity, risk and initial model and effort. It attributes retries to the initial selection. Median and 95th percentile times include worker and verification attempts. First-pass rates use verified dispatch checks. Acceptance and rejection rates use explicit supervisor decisions. Unknown costs stay unknown. Benchmark trials use separate reports.

### Compare models

The sample suite contains five small Python tasks. Use an isolated test repository. Review each prompt and command before execution. Verifiers run with your local permissions. This example previews ten trials and uses no model requests.

```bash
python3 "$RUNNER" benchmark --task-type coding --suite docs/benchmark-coding.json \
  --models claude-sonnet-5-5,gpt-6.2-sol --efforts medium \
  --allow-provider claude --allow-provider codex --host-provider codex
```

Add `--execute` only after you approve the full workload. Each trial uses the same Git commit, a fresh detached worktree and one pinned attempt. The report lists worktree paths for inspection. The runner keeps these worktrees. A failed quality check counts as a measurement. A provider failure or setup error stops the comparison.

Pass `--benchmark-id ID` to `route`, `plan` or `dispatch` to apply one completed report from the same cache. The task, complexity and risk must match. The runner ranks eligible candidates by first-pass rate for the requested effort. It needs at least five distinct cases per candidate and two comparable candidates. It preserves the host preference group in balanced and economy modes. Omit the ID to return to the static policy. The sample demonstrates the workflow. Use representative tasks for model decisions.

### Context and verification

Supply `--context-file task.json` on `run` or `dispatch`. Use a JSON object with an optional `objective` string and lists of strings for `files`, `symbols`, `decisions`, `constraints`, `previous_attempts` and `acceptance`. The runner removes duplicate entries. It sends up to 16,000 characters and rejects larger blocks. It does not open the files listed in the manifest. Same-session retries receive only the new diagnostic.

Use `dispatch --baseline` to run the trusted verifier once before the worker in its actual workspace. The runner reports added, resolved and remaining test identifiers for recognized failure lines. It also compares diagnostic fingerprints. A setup error stops the launch. Existing failures still require a passing final check. Choose a verifier that can safely run twice.

### Dependent jobs

Use `parallel --jobs-file jobs.json` with unique IDs. Each job can have a `depends_on` list and an inline `context` object. Set the provider for each worker. A task type selects a model inside that provider. You can also supply `risk`, `complexity` and `routing_policy`.

Check that `--version` is 1.3.0 or newer before you use `results_from`. The `parallel` output and the dry run show `runner_version`. In this example, `inspect` gets the result from `edit`. Put each ID in `results_from` in the same step's `depends_on` list.

```json
[
  {"id":"edit","provider":"claude","task_type":"coding","prompt":"Implement the agreed change."},
  {"id":"inspect","depends_on":["edit"],"results_from":["edit"],"provider":"codex","task_type":"review",
   "author_provider":"claude","prompt":"Review the changes in this checkout."}
]
```

The runner rejects cycles, missing prerequisites and duplicate IDs before launch. A failed prerequisite skips its dependents. If a source result is missing, invalid or too large to pass on, the runner skips the consumer. Independent branches continue. A dependency in `depends_on` waits for worker success. It does not imply supervisor acceptance or merge worktrees. Use a shared checkout for sequential jobs that inspect the same files, or use `base_from` and `verify` to start a worktree step from a prerequisite's verified code.

The runner adds the result to the consumer's prompt as data. The block can have at most 4,000 characters. The static context and the block together can have at most 16,000 characters. The block cost is an estimate of about one token per four characters, rounded up.

The runner never stores or prints a producer's result directly. Only the `--out-dir` stream files keep raw producer output. A consumer's own answer can repeat parts of the result.

A jobs file with `base_from` or `verify` needs runner 1.4.0 or newer. Check that `--version` is 1.4.0 or newer before you use `base_from` or `verify`. Runner 1.3.0 rejects both fields with an error. Runners older than 1.3.0 ignore both fields.

```json
[
  {"id":"impl","provider":"claude","task_type":"coding","worktree":"impl",
   "verify":["python3","-m","unittest"],"prompt":"Add the parser function and unit tests."},
  {"id":"extend","depends_on":["impl"],"base_from":"impl","provider":"codex","task_type":"coding",
   "worktree":"extend","prompt":"Use the parser function in the CLI."}
]
```

At the start of the run, the runner reads `HEAD` once for each repository as `base_commit`. Worktrees without `base_from` start at `base_commit`. Give each step with `base_from` or `verify` its own `worktree` label in the same Git repository. Put the `base_from` ID in `depends_on` too. Set `verify` on the `base_from` source. A step can name only one `base_from`. The runner never merges two snapshots.

When a `base_from` producer ends, the runner builds a snapshot commit from a temporary Git index. The producer worktree's real index and `HEAD` do not change. The runner rejects the snapshot if the index has conflicts, `HEAD` moved, a submodule changed, a tracked or untracked path matches a secret file pattern, or a symbolic link resolves outside the worktree. Then it runs `verify` in a separate clean worktree at the snapshot commit. The check runs with your local permissions. A producer can change files that the check runs, such as tests. For every step, use a verifier you trust. The consumer starts at the verified `snapshot_commit` only when the check passes. Otherwise the runner skips the consumer with `base_unverified` or `snapshot_rejected`. The runner keeps the failed worktrees for inspection.

During the run, the runner keeps snapshot refs under `refs/relay/workflows/<workflow_id>/<job_id>`. At the end of the run, also after an error, the runner deletes the refs under its `workflow_id`. A worktree's `HEAD` keeps its commit while the worktree exists. Snapshot objects stay in the repository's object store until Git removes unreachable objects. The last consumer's worktree contains the whole chain of edits. In a chain, integrate only the last consumer's worktree. The runner does not merge anything into a branch.

Producers, result consumers and `base_from` steps start fresh sessions. For the result fields, accepted arguments, snapshot rules and skip reasons, see [Pass results to a later step](skills/agent-relay/SKILL.md#pass-results-to-a-later-step) and [Start a step from verified code](skills/agent-relay/SKILL.md#start-a-step-from-verified-code).

### VS Code extension

Use **Relay** in the VS Code Activity Bar to preview jobs, run checks, and monitor jobs. Install it from the [VS Code Marketplace](https://marketplace.visualstudio.com/items?itemName=kogolar.relay-agents), or run `code --install-extension kogolar.relay-agents`. See the [VS Code extension setup](vscode-extension/README.md).

### Local dashboards

```bash
python3 "$RUNNER" dashboard --limit 20
python3 "$RUNNER" dashboard --watch 5
python3 "$RUNNER" dashboard --live
python3 "$RUNNER" dashboard --html jobs.html
```

The terminal view can refresh every five seconds. The HTML file is a searchable offline snapshot. Choose a new filename for each export. Counts cover all local foreground jobs. The table shows the most recent jobs. The dashboard reads cooldowns from local state and makes no live quota requests.

The dashboards show the workflow ID, the exact step ID, the prerequisites, the result status, the base, input and snapshot commits, and the skip reason. The live dashboard also shows the upstream size, `base_from` and the origin folder. You cannot recover or retry a `skipped` step. Run the workflow again.

Run `dashboard --live` in a second terminal and open the URL it prints. The **Jobs** view updates every two seconds. Use **Active**, **Needs review**, or **Decided** to filter jobs. Search the full cache by job ID, model, task, or status. Use `--limit` to set the number of jobs on each page. Select a job to inspect its activity, attempts, verification, routing decisions, and related records. Select **Record approval** or **Record rejection** after review. These buttons save your decision for the finished job. The worker stays stopped, and files stay as they are. Use **Request cancellation** to ask an active worker to stop. Older jobs can have only one activity entry.

Open **Commands** to prepare a runner command. Use **Model** and **Reasoning effort** when the command offers them. Check the command before you run it. The browser asks for confirmation before starting supported commands. Commands that need a terminal, such as raw logs and destructive removal, have a **Copy for terminal** action. Run a command in the terminal if you need its full output. The dashboard records the state and exit code of commands it starts. It keeps this list until you stop the dashboard. Run `parallel` in the terminal. The live dashboard does not start it.

Open **Settings** to save defaults for routing, allowed providers, the host quota reserve, dispatch model and effort, job limits, parallel workers, and usage records. Under **Task roles**, set the preferred model and reasoning effort for each task in Route, Plan, and Dispatch. The router uses the normal choices if the preferred model fails a routing check. For one command, set **Preferred model** and **Preferred reasoning effort** under **Commands**. Under **Worker models**, set provider defaults for new Run, Review, and Claude background commands. A model pin under **Routing** takes precedence over task preferences in Plan and Dispatch. The dashboard and CLI read the same `settings.json` in the active cache. A command option takes precedence over a saved setting. The host environment variable takes precedence over the saved host provider. In the VS Code extension, the **Host Provider** and **Host Reserve Percent** settings take precedence over both. Empty fields use the built-in defaults. Select **Clear form**, then **Save settings**, to reset the defaults. Use `--ignore-settings` on a supported command to bypass the saved defaults for that command.

Open **Stored records** to see usage, job performance, benchmark trials, saved session settings, provider cooldowns, and the cache inventory. The inventory lists handoff files and worktrees. It shows their names only. The dashboard reads one local cache. Start it with the same `AGY_ORCHESTRATOR_CACHE_DIR` as the jobs you want to inspect. Press Ctrl+C in the dashboard terminal to stop it.

### Single-model comparisons

Use `--model` and `--effort` with `dispatch` to pin one attempt. Compare candidates on the same 30 to 50 tasks in fresh worktrees at the same commit. Use identical checks and include regression tests. Use a separate `AGY_ORCHESTRATOR_CACHE_DIR` per benchmark to keep results separate from normal jobs.

Use `metrics` for model and effort details. Use `metrics --by-task` to combine all attempts across models. A failed paid attempt contributes to the total even if the next model succeeds. First-pass rates use only jobs with a verification command. A missing price leaves the combined cost unknown.

Local records contain the task type or command, model, effort, duration, check status, reported cost and token counts. When a provider omits the cost, the runner uses the local catalog to estimate it if both recorded token counts are positive and both rates are known. Estimates use base input and output rates. They omit cache discounts and account pricing. The dashboard and cost reports show estimates separately. A total that includes reported and estimated costs is available only when every attempt has one of those values. Budget checks use reported usage. The runner excludes prompts, paths, session IDs and transcripts from metrics. It measures foreground jobs only. Parent agents, native Gemini and detached jobs require separate measurement. Token counts and reported costs do not establish subscription charges.

The runner stores sessions, cooldowns, handoffs, worktrees and metrics under `~/.cache/agy-orchestrator/`. Keep active worktrees when you clean the cache. Handoffs can contain file paths and task information.

## Architecture

```mermaid
flowchart TD
    U["User in Antigravity"] --> G["Gemini 4 Neon / Carbon / Hydrogen (Native Orchestrator)"]
    G -- "Plan, UI/CSS, Browser, MCP, Security, Git/PR" --> G
    G -- "Direct delegation" --> R["orchestrator_job.py (Python stdlib)"]
    G -- "Separate context when needed" --> W["model-worker Subagent"]
    W --> R

    R --> S["On-Demand Skill Resolver (--skill)"]
    R --> C["Cooldown & Model Cache Checker"]

    R -- "Claude tasks (lean mode)" --> CL["claude CLI"]
    R -- "Codex tasks (lean mode)" --> CX["codex exec"]

    S -. "Injects only requested SKILL.md" .-> SK["Local Skill Roots"]
    CL --> H{"Limit or Block?"}
    CX --> H
    H -- "OK" --> V["Verify git diff & tests -> Report to Gemini"]
    H -- "Limit hit" --> P["Save Handoff Packet + cooldowns.json -> Live Choice / Fallback"]
```

---

## Requirements

- [Google Antigravity](https://antigravity.google) (runs Gemini 4 natively—no `gemini` CLI required)
- Python 3.10+ on macOS or Linux (standard library only)
- [Claude Code CLI](https://docs.anthropic.com/en/docs/claude-code) (`claude`, logged in via `claude auth login`)
- [OpenAI Codex CLI](https://github.com/openai/codex) (`codex`, logged in via `codex login`)

*(The orchestrator still works if only one of `claude` or `codex` is installed; `preflight` reports which providers are ready.)*

---

## Installation

### Option 1: Install script (recommended)

```bash
git clone https://github.com/kogolar/agent-relay.git
cd agent-relay

# Copy plugin into ~/.gemini/config/plugins/agent-relay
./install.sh

# Or symlink it so `git pull` updates Antigravity live
./install.sh --symlink

# Optional: also install into Claude Code (~/.claude/skills) and Codex CLI (~/.agents/skills)
# so Claude or Codex can act as backup orchestrator in terminal when outside Antigravity
./install.sh --symlink --all-clis
```

### Option 2: Clone directly into Antigravity's plugins folder

```bash
git clone https://github.com/kogolar/agent-relay.git \
  ~/.gemini/config/plugins/agent-relay
```

After installing, open **Customizations / Plugins** in Antigravity and verify **Relay** is enabled. If you also have another single-provider orchestrator plugin (such as `claude-orchestrator`), toggle it off so routing rules do not conflict.

To uninstall:

```bash
./install.sh --uninstall
```

---

## Model Routing Matrix

| Task Type (`route --task-type`) | Primary Model | Effort | Fallback Chain |
| --- | --- | --- | --- |
| `orchestration` | **Gemini 4 Neon** (native) | `medium` / `high` | `claude-sonnet-5-5` -> `gpt-6.2-sol` |
| `ui_prototype` | **Gemini 4 Neon** (native) | `medium` | `claude-sonnet-5-5` -> `gpt-6.1-terra` |
| `coding` | `claude-sonnet-5-5` | `medium` | `gpt-6.2-sol` -> **Gemini 4 Neon** |
| `tests_fast` | `gpt-6.2-sol` | `medium` | `claude-sonnet-5-5` -> **Gemini 4 Hydrogen** |
| `scan_triage` | `claude-haiku-5-5` | `medium` | `gpt-6-luna` -> **Gemini 4 Hydrogen** |
| `visual_budget` | `gpt-6.1-terra` | `medium` | **Gemini 4 Neon** -> `claude-sonnet-5-5` |
| `migration_terminal` | `gpt-6.3-astra` | `high` | `claude-opus-5-5` -> **Gemini 4 Carbon** |
| `architecture_refactor` | `claude-opus-5-5` | `high` | `gpt-6.3-astra` -> **Gemini 4 Carbon** |
| `long_context` | Gemini Neon | `medium` | Sol, Sonnet |
| `security_review` | Carbon, excluding the author | `high` | Astra, Opus, excluding the author |
| `security_long_context` | **Gemini 4 Carbon** (native) | `high` | `gpt-6.3-astra` -> `claude-opus-5-5` |
| `review` | Opposite family from author | `high` | Third unused family |
| `extreme_debug` | `claude-fable-5-2` / `gpt-6.3-astra` | `high` then optional `xhigh` | `claude-opus-5-5` |

---

## CLI Quickstart

```bash
RUNNER=~/.gemini/config/plugins/agent-relay/skills/agent-relay/scripts/orchestrator_job.py

# 1. Zero-token health, auth, Codex model cache, and cooldown check
python3 "$RUNNER" preflight

# 2. Check the local model preference and fallback order
python3 "$RUNNER" route --compact --task-type migration_terminal
python3 "$RUNNER" route --compact --task-type review --author-provider claude

# 3. Run a single lean job with an on-demand shared skill
python3 "$RUNNER" run \
  --provider codex --model gpt-6.2-sol --effort medium \
  --cwd /path/to/repo \
  --skill investigate \
  --compact \
  --prompt "Find and fix the race condition in worker.py (lines 40-120) and run pytest."

# 4. Run mixed Claude + Codex jobs in parallel git worktrees
python3 "$RUNNER" parallel --compact --jobs-json '[
  {"name": "auth-refactor", "provider": "claude", "model": "claude-sonnet-5-5", "effort": "medium", "cwd": "/path/to/repo", "worktree": "orch-auth", "prompt": "Refactor auth token refresh and run tests."},
  {"name": "billing-tests", "provider": "codex", "model": "gpt-6.2-sol", "effort": "medium", "cwd": "/path/to/repo", "worktree": "orch-billing", "prompt": "Add edge-case tests for billing proration."}
]'

# 5. Continue a mid-task stopped job on a fallback model using its Handoff Packet
python3 "$RUNNER" handoff ~/.cache/agy-orchestrator/handoffs/<id>.json \
  --provider codex --model gpt-6.3-astra --effort high

# 6. Search local shared skills
python3 "$RUNNER" skills search review
```

---

## Working Outside Antigravity (Backup Orchestrator Mode)

`orchestrator_job.py` is a standalone Python CLI and works from **Claude Code**, **Codex CLI**, or any terminal even when you are outside Antigravity or when Antigravity quota reaches 0:

1. Install with `./install.sh --all-clis` (or `./install.sh --symlink --all-clis`) so Claude Code and Codex CLI also see the `agent-relay` skill.
2. Run `python3 "$RUNNER" route --outside-antigravity --task-type <type>` to route across available CLI backends.
3. Use `--provider gemini --gemini-backend agy` outside Antigravity. The runner skips the standalone Gemini CLI because it cannot enforce the requested effort. Use another eligible provider during an Antigravity cooldown.
4. **Recursion protection**: Every spawned worker receives `AGY_ORCHESTRATOR_WORKER=1`, blocking accidental nested orchestrator loops.

---

## Development & Tests

Run the unit test suite (requires only Python 3.10+):

```bash
python3 -m unittest discover -s skills/agent-relay/scripts -p 'test_*.py' -v
```

See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md) for guidelines.

## License

[MIT](LICENSE)
