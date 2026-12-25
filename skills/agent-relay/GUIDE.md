# Relay user guide

This guide tells you how Relay works and how to use it. It covers the VS Code extension, the terminal runner, the dashboard, and every setting. You can read the guide on GitHub or in the **Guide** tab of the dashboard. The two copies come from the same file.

This guide is for runner 1.23.1 and the VS Code extension 1.21.1. To see your runner version, run `python3 "$RUNNER" --version`. The runner prints JSON, for example `{"runner": "1.17.0", "cache_format": 1}`.

## Contents of this guide

| Part | Read it when you want to |
| --- | --- |
| [What Relay is](#what-relay-is) | Know what Relay does and what it does not do. |
| [How Relay works](#how-relay-works) | Understand routing, quota protection, checks, and retries. |
| [Install Relay](#install-relay) | Install the extension, the skill, or both. |
| [Words used in this guide](#words-used-in-this-guide) | Look up a term. |
| [Start a job from VS Code](#start-a-job-from-vs-code) | Use the extension. |
| [Start a job from the terminal](#start-a-job-from-the-terminal) | Use the runner directly, or through an agent such as Claude Code. |
| [Follow and review a job](#follow-and-review-a-job) | Know the job statuses and what to do after a job. |
| [The dashboard](#the-dashboard) | Use each dashboard tab. |
| [Dashboard settings](#dashboard-settings) | Know each field in the dashboard **Settings** tab. |
| [VS Code extension settings](#vs-code-extension-settings) | Know each `agentRelay.*` setting in VS Code (Cmd+, or Ctrl+,). |
| [Which setting wins](#which-setting-wins) | Know what happens when two settings disagree. |
| [Workflows with many steps](#workflows-with-many-steps) | Run dependent jobs with `parallel`. |
| [Where Relay keeps data](#where-relay-keeps-data) | Find the cache, the records, and the environment variables. |
| [Command reference](#command-reference) | Look up a runner command. |
| [Exit codes](#exit-codes) | Use Relay in a script. |
| [Troubleshooting](#troubleshooting) | Fix a problem. |

## What Relay is

Relay sends a coding task to an AI coding agent on your computer. It can use three agents:

| Provider name | Agent | Models |
| --- | --- | --- |
| `claude` | Claude Code CLI (`claude`) | `claude-haiku-5-5`, `claude-sonnet-5-5`, `claude-sonnet-5-6`, `claude-opus-5-5`, `claude-opus-5-6`, `claude-fable-5-2` |
| `codex` | Codex CLI (`codex`) | `gpt-6-luna`, `gpt-6.1-terra`, `gpt-6.2-sol`, `gpt-6.3-astra` |
| `gemini` | Gemini 4. Inside Antigravity, Gemini runs natively. Outside Antigravity, Relay uses the Antigravity CLI (`agy`). | `gemini-4-neon`, `gemini-4-carbon`, `gemini-4-hydrogen` |

Relay does these things for each job:

1. It selects a provider, a model, and a reasoning effort for the type of work.
2. It checks the quota and the cooldowns of each provider before it starts a worker.
3. It starts the worker in your folder, with your own sign-in for that agent.
4. It runs your check command (for example your tests) after the worker.
5. It tries again, if you permit more attempts and the check fails.
6. It saves a job record on your computer. The extension, the dashboard, and the terminal read these records.

Relay does not do these things:

- It does not commit to your branches, merge, or push. You keep or undo the changes with your usual Git tools.
- It does not send data to a Relay server. There is no Relay server. Each agent CLI sends the task to its own provider.
- It does not approve a result for you. A finished job waits for your review.

Relay has three parts. They all use the same runner and the same local records.

```text
 VS Code extension          Terminal / host agent           Dashboard (browser)
 (Relay Jobs view)          (Claude Code, Codex,            (dashboard --live)
        |                    Antigravity, any shell)               |
        |                            |                             |
        +------------+---------------+--------------+--------------+
                     |                              |
                     v                              v
          orchestrator_job.py (the runner)    reads the same records
                     |
        +------------+-------------+
        v            v             v
     claude        codex      Gemini (native or agy)
                     |
                     v
     ~/.cache/agy-orchestrator  (jobs, settings, cooldowns, metrics)
```

## How Relay works

### The life of a dispatch job

A **dispatch** is a job that runs a worker and usually a check command. The VS Code extension always starts a dispatch. This is the sequence:

```text
 1. Plan      Relay reads your options and the saved settings.
              It makes a list of candidate models for the task type.
 2. Route     It removes providers that you did not permit, providers on
              cooldown, and providers that report no quota.
              It protects the quota of the host provider (if you set one).
 3. Run       The worker starts in your folder.            -> status: running
 4. Check     Relay runs your check command.               -> status: verifying
 5a. Pass     Exit code 0. The job waits for your review.  -> awaiting_acceptance
 5b. Fail     Exit code 1. If attempts remain, Relay tries
              again with the redacted check output.        -> retry_pending -> running
 5c. Stop     Another exit code, a limit, or a provider
              problem stops the job.                       -> failed, timed_out, ...
 6. Review    You record approval or rejection.            -> completed or rejected
```

### How Relay selects a model

Each task type has an order of models. Relay tries the first model. If that model cannot run, Relay tries the next model in the order.

| Task type | Use it to | Model order | Effort |
| --- | --- | --- | --- |
| `orchestration` | Plan the work, choose specialists, and coordinate their results. | gemini-4-neon, claude-sonnet-5-6, gpt-6.2-sol | medium |
| `ui_prototype` | Build an early version of a screen or flow. | gemini-4-neon, claude-sonnet-5-6, gpt-6.1-terra | medium |
| `coding` | Implement a feature or fix a bug. This is the default. | claude-sonnet-5-6, gpt-6.2-sol, gemini-4-neon | medium |
| `tests_fast` | Run or update focused tests. | gpt-6.2-sol, claude-sonnet-5-6, gemini-4-hydrogen | medium |
| `scan_triage` | Scan a codebase or report to find and sort issues. | claude-haiku-5-5, gpt-6-luna, gemini-4-hydrogen | medium |
| `visual_budget` | Check screenshots, layouts, or small visual changes at a lower cost. | gpt-6.1-terra, gemini-4-neon, claude-sonnet-5-6 | medium |
| `migration_terminal` | Run migrations or tasks with many terminal commands. | gpt-6.3-astra, claude-opus-5-6, gemini-4-carbon | high |
| `architecture_refactor` | Change the structure of a codebase. | claude-opus-5-6, gpt-6.3-astra, gemini-4-carbon | high |
| `long_context` | Read and analyze large files or many sources together. | gemini-4-neon, gpt-6.2-sol, claude-sonnet-5-6 | medium |
| `security_review` | Check changes for security problems. Use a provider that did not write the changes. | gemini-4-carbon, gpt-6.3-astra, claude-opus-5-6 | high |
| `security_long_context` | Analyze security risks across a large codebase. | gemini-4-carbon, gpt-6.3-astra, claude-opus-5-6 | high |
| `review` | Get an independent check for defects. Use a provider that did not write the changes. | gpt-6.3-astra, claude-opus-5-6, gemini-4-carbon | high |
| `extreme_debug` | Find the cause of a difficult failure. | claude-fable-5-2, gpt-6.3-astra, claude-opus-5-6, gemini-4-carbon | high |

Relay then changes the order with these rules:

- **Allowed providers.** Relay uses only the providers that you permit. It never uses another provider, also when all permitted providers are unavailable.
- **Review independence.** For `review` and `security_review`, give the provider that wrote the changes with `--author-provider`. Relay does not use that provider.
- **Routing policy.** `balanced` (the default) prefers a provider that is not the host, then uses the task order. `economy` prefers smaller models and a lower estimated price. `quality` uses high effort and the premium order of the task.
- **Preferred model.** A preferred model goes first in the order. If it fails a routing check, Relay uses the normal order.
- **Pinned model.** A pinned model (`--model`) is the only model for that attempt. Relay does not fall back to another model.
- **Risk and complexity.** `--risk high` raises the effort to high. `--complexity extreme` keeps the provider order of the task.
- **Effort.** Relay never uses `low`. It uses `medium` for routine work and `high` for complex work. It uses `xhigh` or `max` only for extreme retries or when you ask.

### How Relay protects your quota

You can use an agent yourself while Relay runs jobs. For example, you can chat with Claude Code in VS Code. Relay calls that agent the **host provider**. If you tell Relay the host provider, Relay does these things:

- In `balanced` and `economy` routing, Relay prefers the other providers.
- Relay keeps a **reserve** of each host quota window for you. The default reserve is 20%. Relay does not start a host worker when the remaining quota is at or below the reserve.
- Relay starts only one shared foreground worker for each provider at a time.
- If Relay cannot read the host quota, it does not send work to the host. You can change this with **Allow unknown host quota**. Then Relay cannot keep the reserve.

Relay reads live quota from Claude Code, from the Codex app server and from the Antigravity CLI. If a read fails, the quota is unknown. Relay then uses a local cooldown check. Native Gemini always uses the cooldown check.

> **Note:** If you set no host provider, Relay keeps no reserve. It can use all of the quota of every permitted provider.

### How the check and the retries work

The check command (the verifier) runs in the worker folder with your permissions. Relay starts it directly, without a shell. Use only a command that you trust.

| Check exit code | What Relay does |
| --- | --- |
| `0` | The check passed. The job goes to **Needs review** (`awaiting_acceptance`). |
| `1` | The check failed. If attempts remain, Relay starts the next attempt. Otherwise the job is `failed`. |
| Any other code | Relay thinks that the setup is broken. It stops and does not retry. |

Relay also stops the retries in these cases:

- The check output shows a setup error, such as `ModuleNotFoundError:`, `ImportError:`, `PermissionError:`, or `command not found:`.
- Two attempts fail with the same failure.
- A token limit, a cost limit, or the total time limit is reached. Relay checks these limits between attempts. One attempt can go past a limit.

On a retry, Relay reuses the same session when the provider, the model, and the folder stay the same. Then it sends only a short failure summary and a part of the check output. A different model starts a fresh session with the original task and the same failure information.

The part of the check output has at most 3000 characters. Relay first replaces values that look like secrets with `[redacted]`. This uses patterns, so it can miss a secret. If your check prints private data, turn it off with `--no-failure-output`, or with `"failure_output": false` in a jobs object. Relay does not save this text in its job records. These options need runner 1.14.0 or newer. See [ADR-0037](../../docs/adr/0037-failure-output-in-retries.md).

With `--diagnose-failures`, Relay asks a different provider for the cause after two failed attempts. The reviewer cannot change files. This needs `--max-attempts 3` and two allowed providers, and it adds one paid run. In a jobs object, use `"diagnose_failures": true`. It applies to steps with `max_attempts` 3.

| The reviewer says | What Relay does | What you do |
| --- | --- | --- |
| The code is wrong | Starts the last attempt with the diagnosis. | Wait. |
| The check is wrong (`diagnosis_test_wrong`) | Stops the job. | Read the evidence. Correct the check, or retry if you do not agree. |
| The task is not clear (`diagnosis_task_unclear`) | Stops the job. | Write a clearer task, then retry. |
| The environment is the cause (`diagnosis_environment`) | Stops the job. | Correct the tool or the setup, then retry. |

If no reviewer is available, the job continues without a diagnosis. If routing gives fewer than three attempts, for example because Relay protects the quota of your host provider, no review can run and Relay shows a warning. The result of the command shows the full text in `diagnosis`. The job record keeps only the verdict. The job details in the dashboard and in VS Code show it. The review counts against your token and dollar limits. Relay uses the estimated cost if the provider reports none, and one review can go past a limit. See [ADR-0038](../../docs/adr/0038-failure-diagnosis.md).

You can save both options (runner 1.20.0 or newer). Use **Send check output to retries** and **Review repeated failures** in the dashboard settings, or [the extension settings](#agentrelayfailureoutput). A saved review applies only to a dispatch that can have one. Other jobs run without it.

If your test tool uses exit code 1 for setup errors, wrap the tool in a script, or use one attempt only.

If no trusted check is available, select **Skip check** in VS Code. Runner 1.11.0 or newer permits one attempt without a check. A successful worker waits for your review and the job records that verification was skipped.

A workflow step uses the same rules when you give it `max_attempts` in the jobs object (runner 1.10.0 or newer). A workflow step keeps its model by default. Set `"retry_escalation": true` in the jobs object to opt in to model escalation (runner 1.13.0 or newer). See [Checks between steps](#checks-between-steps).

## Install Relay

### What you need

| You need | Details |
| --- | --- |
| macOS or Linux | Required for worker execution and the VS Code extension. Windows supports only `route`, `preflight` and `capabilities` through the Python script. |
| Python 3.10 or later | The runner uses only the Python standard library. |
| At least one agent CLI, signed in | `claude` (sign in with `claude auth login`), `codex` (sign in with `codex login`), or `agy` for Gemini. |
| A check command | For example `npm test` or `python3 -m pytest`. |

### Install the VS Code extension

Search for **Relay** in the Extensions view, or run this command:

```bash
code --install-extension kogolar.relay-agents
```

The extension includes a runner. You do not have to install the runner for VS Code.

### Install the skill for the terminal and for agents

```bash
git clone https://github.com/kogolar/agent-relay.git
cd agent-relay
./install.sh                       # Copy the plugin into Antigravity
./install.sh --symlink             # Link it instead, so git pull updates it
./install.sh --symlink --all-clis  # Also install the skill for Claude Code and Codex
./install.sh --uninstall           # Remove all installs
```

The install script puts the skill in these folders:

| Tool | Folder |
| --- | --- |
| Antigravity | `~/.gemini/config/plugins/agent-relay` |
| Claude Code (with `--all-clis`) | `~/.claude/skills/agent-relay` |
| Codex CLI (with `--all-clis`) | `~/.agents/skills/agent-relay` |

In the examples in this guide, `RUNNER` is the path to the runner script. For example:

```bash
RUNNER=~/.claude/skills/agent-relay/scripts/orchestrator_job.py
python3 "$RUNNER" preflight
```

`preflight` makes no model requests. It shows which agent CLIs are installed and signed in, and which providers are on cooldown.

## Words used in this guide

| Word | Meaning |
| --- | --- |
| Runner | The Python program `orchestrator_job.py`. It does all the work. The extension and the dashboard start it. |
| Provider | An agent family: `claude`, `codex`, or `gemini`. |
| Worker | The agent process that does the task. |
| Host provider | The agent that you use yourself at the same time. Relay protects its quota. Balanced routing prefers other providers for workers. |
| Task type | The kind of work, for example `coding`. It sets the model order and the effort. |
| Effort | The reasoning level of the model: `medium`, `high`, `xhigh`, or `max`. |
| Check command, verifier | The command that Relay runs after the worker, for example your tests. |
| Attempt | One run of the worker and the check. A job can have 1 to 3 attempts. |
| Job record | A JSON file for each job in the local cache. It holds the status, the attempts, and the routing decisions. It does not hold your prompt, your check command, or the transcript. |
| Saved job text | A separate JSON file for each job in the local cache, in `job-text`. It holds the prompt and the final answer, for the dashboard only. |
| Cache | The local folder with all Relay data. The default is `~/.cache/agy-orchestrator`. |
| Cooldown | A local block on a provider after it reported a rate limit. |
| Worktree | A separate Git checkout of your repository that Relay makes for a job. |
| Handoff packet | A file that lets another provider continue a job that stopped in the middle. |

## Start a job from VS Code

### Before you start

1. Open a local project folder in desktop VS Code and trust it. Relay stays off in Restricted Mode, in remote windows, and in virtual workspaces.
2. Select the **Relay** icon in the Activity Bar. The **Relay Jobs** view opens.

The view title bar has three buttons:

| Button | Command | What it does |
| --- | --- | --- |
| Play | **Relay: Preview and Run Job** | Starts a new job. |
| Refresh | **Relay: Refresh Jobs** | Reads the job records again. |
| Dashboard | **Relay: Open Dashboard** | Starts the live dashboard and opens it in your browser. |

The view puts the jobs of one chat under an **Orchestrator** row. Select the button on this row to open the activity of the chat in the dashboard.

### Four ways to start a job

| Start from | Command | Relay sends to the agent |
| --- | --- | --- |
| The play button in the **Relay Jobs** view | **Relay: Preview and Run Job** | The task that you type. |
| Selected code (right-click in the editor) | **Relay: Run Job with Selection** | Your instruction, the file path, the line numbers, and the selected code. A selection of more than 20,000 characters is not sent. Relay asks the agent to read the lines from the file instead. |
| A file (right-click in the Explorer or on an editor tab) | **Relay: Run Job for This File** | Your instruction and the file path. |
| An editor that holds the task text | **Relay: Run Job from Editor Text** (Command Palette) | All the text in that editor. The limit is 100,000 characters. |

Use **Run Job from Editor Text** for a long task with steps, file names, and acceptance checks.

### The steps

1. **Select the folder.** If you have more than one workspace folder, Relay asks: "Select the job folder". The selection and file commands use the folder of the file.
2. **Select the providers.** Relay asks: "Select the providers that can receive the task". The providers in **Relay: Providers** are selected first. Only the providers that you select can receive the task. If you select none, the job does not start.
3. **Select the task type.** Relay asks for the task type. The router uses it to select the model. The type in **Relay: Task Type** is first, so press Enter to keep it. If you press Esc, the job does not start.
4. **Type the task.** Only **Preview and Run Job** asks for the task. The selection and file commands ask for an instruction.
5. **Select the check command.** The list shows the command that you used last in this folder ("Last used"), and the commands that Relay finds in your project ("Detected"). To type another command, select **Enter a command…** and type a JSON array, for example `["npm", "test"]`. Select **Skip check** only if you will review the result yourself.
6. **Read the plan.** Relay runs `plan` and shows the dialog "Run this Relay job?". The dialog shows the folder, the providers, the options, the host provider and its reserve, each planned attempt (provider / model / effort), the check command, and the start of the task.
7. **Change the options (optional).** Select **Change Options** to change the task type, workspace, attempts, cost limit, timeout, model or effort. Select **Workspace**, then **New Git worktree**, to keep the job separate from the open checkout. These changes apply to this job only. Relay then makes a new plan. You cannot change the host settings here.
8. **Run the job.** Select **Run Job**. A notification "Running Relay job" stays open until the job ends. Select **Cancel** in the notification to stop the job.

Relay finds these check commands in the root of the folder:

| Project file | Command that Relay offers |
| --- | --- |
| `package.json` with a `test`, `typecheck`, `lint`, or `check` script | The script, with `pnpm`, `yarn`, `bun`, or `npm` (from the lock file). |
| `Makefile` with a `test:` target | `make test` |
| `pyproject.toml`, `pytest.ini`, `setup.cfg`, or `tox.ini` | `python3 -m pytest` |
| `Cargo.toml` | `cargo test` |
| `go.mod` | `go test ./...` |
| `pubspec.yaml` | `flutter test` or `dart test` |

> **Note:** Live quota can change the model when the job starts. The plan can show a model that the job then skips. Relay always stays inside the providers that you selected.

### What the extension sends to the runner

The extension runs the runner with your Python. It does not use a terminal. This is the command that it builds:

```text
python3 <runner> dispatch --task-type <type> --cwd <folder> --allow-provider <p> ...
        --verify-json <check> [options from your settings] --prompt -
```

The task goes to the runner on standard input. The job runs in the background. It continues when you close VS Code. Open the same folder again to see its current state.

### The Relay Jobs view

The view shows the jobs whose folder is inside an open workspace folder. Jobs that you start in a terminal or through an agent show too, because all jobs use the same records. The view updates every 3 seconds while a job is active and the **Relay Jobs** or **Needs Action** view is visible. It updates every 10 seconds while the view is hidden, and every 30 seconds when no job is active. It also updates when a job record changes.

Each job shows an icon:

| Icon | Status | Meaning |
| --- | --- | --- |
| Spinning | planned, running, verifying, retry pending | The job is active. |
| Question mark | awaiting step approval | A workflow step waits for your decision before it starts. |
| Eye | awaiting acceptance | The job is done. Review the changes. The icon is green when the check passed. |
| Check mark | completed | You approved the result. |
| Cross | rejected | You rejected the result. |
| Slash | cancelled | The job was stopped. |
| Warning | quota blocked, rate limited | The provider reached a usage limit. |
| Skip | skipped | A workflow step did not start. |
| Error | failed, interrupted, sign-in required, budget blocked, timed out | The job stopped with a problem. |

Each row shows the cost, the time, and the status. Point to a job to see its model and tokens. Expand a job to see its attempts and its changed files. Each attempt shows the model, the effort, the result, the time, the cost, and the tokens.

| Action on a job | What it does |
| --- | --- |
| **Show Job Logs** | Opens the **Relay** output channel. It shows the state changes and the result of each attempt. For an active job, new lines appear live. The log does not show the model output. |
| **Show Worker Activity** | Opens the messages and the tool calls of the last attempt in an editor tab. The text updates while the job is active. |
| **Show Job Details** | Shows the status, the check result, the model, and the changed files. Select a file to open it. |
| **Cancel Active Job** | Asks the runner to stop the worker. |
| **Accept Job**, **Reject Job** | Record your review decision for a finished job that waits for acceptance. |
| **Approve Workflow Step** | For a step that waits for approval: lets it start. A dialog lists the manual checks of its prerequisites. Relay does not run them. |
| **Reject Workflow Step** | For a step that waits for approval: skips it. You must give a one-line reason. |
| **Show Orchestrator Activity** | On an **Orchestrator** row: opens the latest activity of your chat in the dashboard. |
| Select a changed file | Opens a diff against `HEAD`, or against the recorded base for a finished worktree job. |
| **Open Source Control** | Opens the normal Git view. |
| **Open Worktree** | Opens a Relay worktree in a new window. It is for a file in a worktree job. |
| **Apply Worktree Changes** | Transfers the changes of a finished successful worktree job. Open the original repository root first. Relay stops on a conflict. |

When a job ends, a notification shows the result and the cost, with **Show Logs** and **Show Changes**. If the check passed and the job waits for your review, the notification also has **Accept**. To turn off the notification, clear **Relay: Notify On Finish**.

### The Overview and Needs Action views

These views need runner 1.18.0 or later.

| Part | What it shows |
| --- | --- |
| **Overview** view | The cost of today and of the last 30 days for Relay jobs and your [other chats](#chats-outside-relay), a chart of the last 14 days, the used quota of each provider, and one piece of advice. It includes all projects. |
| **Needs Action** view | The jobs of this workspace that need your decision, with the most urgent job first. The icon in the Activity Bar shows their number. |
| **Relay: Show Usage Insights** | The full usage report in an editor tab. It is the same report as the [Usage tab](#usage-tab) of the dashboard. |
| Status bar | The number of active jobs, the number of jobs that need your decision, and the cost of today for the Relay jobs of all projects. Point at it to see your other chats too. |
| **R** mark in the Explorer | A job changed this file in the last 24 hours, and the result waits for your review. |

A job needs your decision in three cases:

| Case | What you can do |
| --- | --- |
| A workflow step waits for approval | Approve or reject the step. The row shows the time that is left and the number of steps that wait. |
| A job stopped with a problem in the last 3 days | Recover it, or leave it. After 3 days, the job is only in **Relay Jobs**. |
| A finished job waits for a review | Accept or reject the result. |

To decide on several finished jobs together, run **Relay: Review Waiting Jobs**. Select the jobs, then select **Accept All** or **Reject All**. The dialog shows how many of the jobs did not pass a local check. This records your decision. It does not change files.

## Start a job from the terminal

You can use the runner in three ways from the terminal.

### Ask your agent

Install the skill with `./install.sh --all-clis`. Then ask Claude Code, Codex, or Gemini in Antigravity to delegate a task with Relay. The agent reads the skill and runs the runner for you. Tell the agent which providers it can use. The agent passes its own provider as the host, for example `--host-provider claude` in Claude Code.

### Preview and run a dispatch

Always preview first. `plan` (or `dispatch --dry-run`) makes no model requests and no live quota checks.

```bash
python3 "$RUNNER" plan --task-type coding \
  --allow-provider claude --allow-provider codex \
  --host-provider claude \
  --verify-json '["python3","-m","pytest"]' \
  --prompt "Fix the failing tests and keep the current behavior."
```

Then run it. Replace `plan` with `dispatch`. Add options as necessary:

| Option | What it does |
| --- | --- |
| `--max-attempts 2` or `3` | Permits retries after a failed check. The default is 1. |
| `--no-failure-output` | Does not send the check output to a retry. By default, a retry gets a redacted part of it. |
| `--diagnose-failures` | Asks a different provider for the cause before the third attempt. Adds one paid run. |
| `--skip-check --verify-json '["true"]'` | Runs one attempt without a check when you have chosen to review the result yourself. Requires runner 1.11.0 or newer. |
| `--max-job-cost-usd 2.50` | Stops retries when the reported cost reaches the limit. |
| `--timeout 1800` | The time limit in seconds for each worker attempt and for each check. The default is 7200, unless a saved setting overrides it. |
| `--max-job-seconds 3600` | The time limit for all attempts and checks together. |
| `--worktree` | Runs the job in a new Git worktree, not in your folder. |
| `--baseline` | Runs the check once before the worker and compares the results. |
| `--context-file task.json` | Sends a small JSON manifest with files, decisions, constraints, and acceptance checks. |
| `--preferred-model M` | Tries model M first. |
| `--model M --effort E` | Pins one model and effort. Relay does not fall back. |
| `--routing-policy economy` | Selects a routing policy. |
| `--outside-antigravity` | Tells the runner that it does not run inside Antigravity. Then Gemini work goes through `agy`. |
| `--ignore-settings` | Ignores the saved dashboard settings for this command. |

The preview shows a `forecast` for each planned model. It is the usual cost and time of your earlier jobs with the same model and effort. Relay uses the jobs of the same task type if there are at least 3. If not, it uses the jobs of all task types. With fewer than 3 jobs, there is no forecast.

Before a worker starts, Relay looks for the program of your check. If the program is not on your `PATH`, the dispatch stops and costs nothing. If a tool such as `npm` or `cargo` has no project file in the folder, Relay prints a warning and continues.

### Run one worker without a check

`run` starts one worker with the provider, the model, and the effort that you give. It does not run a check.

```bash
python3 "$RUNNER" run --provider codex --model gpt-6.2-sol --effort medium \
  --cwd /path/to/repo --compact --prompt "Find and fix the race condition in worker.py."
```

Use `resume` with a session ID to continue a session. Use `review` for a read-only review by Claude or Codex. Use `bg` to start a detached Claude background session.

### Plan a critical or hard job first

Relay does not plan a task before it codes. The `plan` command only previews the route. Your agent makes the plan, or it asks a read-only worker to make it.

| Job | Plan first? |
| --- | --- |
| Critical: auth, money, security, data loss, or a data migration | Yes, and you approve the plan |
| Hard: the cause is unclear, several designs are valid, or an earlier attempt failed | Yes |
| Routine: the change is clear and easy to check, even if it is large | No |

**Get the plan.** `--restricted` makes the worker read-only. `--role planner` shows the job as "Planner" in the dashboard and the extension. This is one more paid run.

```bash
python3 "$RUNNER" run --provider codex --model gpt-6.2-sol --effort high --restricted --role planner --compact \
  --prompt "Plan this change. Do not edit files. Give the files, decisions, constraints, risks, acceptance checks and open questions: ..."
```

**Check the plan.** Read it, answer its open questions, and save the agreed plan in `plan.json`. You can use the fields `objective` (text) and `files`, `symbols`, `decisions`, `constraints`, `previous_attempts` and `acceptance` (lists of text). Leave out empty fields. The limit is 16,000 characters.

```json
{
  "objective": "Expire sessions after 30 minutes without activity.",
  "files": ["src/session.py", "tests/test_session.py"],
  "decisions": ["Store the last activity time on the server, because a client can change its own clock."],
  "constraints": ["Risk: existing sessions have no activity time. Treat them as active once."],
  "acceptance": ["An idle session gives a 401 response after 30 minutes."]
}
```

**Start the coder.** Use `dispatch` in a new session, with `--context-file plan.json` and a check. Tell it to stop and report if the code contradicts the plan. Do not resume the planner session, because it stays read-only.

In a workflow, you can also approve a plan with `approve_before` (runner 1.19.0 or newer). The live dashboard shows the result of the planner step while the next step waits. This needs **Save prompts and answers**. With an older runner, you cannot read the plan at that point.

### Follow a job in the terminal

```bash
python3 "$RUNNER" jobs              # List the jobs
python3 "$RUNNER" status JOB_ID     # Show one job
python3 "$RUNNER" watch JOB_ID      # Follow the job until it stops
python3 "$RUNNER" explain JOB_ID    # Show the routing decisions and the stop reason
python3 "$RUNNER" trace JOB_ID      # Show the latest messages and tool calls of the worker
python3 "$RUNNER" cancel JOB_ID     # Ask the job to stop
python3 "$RUNNER" accept JOB_ID     # Record approval
python3 "$RUNNER" reject JOB_ID     # Record rejection
python3 "$RUNNER" approve-step JOB_ID                 # Let a waiting workflow step start
python3 "$RUNNER" reject-step JOB_ID --reason "TEXT"  # Skip a waiting workflow step
```

## Follow and review a job

### Job statuses

| Status | Dashboard name | Meaning | What you can do |
| --- | --- | --- | --- |
| `planned` | Planned | Relay made the job record. | Wait, or cancel. |
| `running` | Running | The worker is working. | Wait, or cancel. |
| `verifying` | Verifying | Relay runs the check. | Wait, or cancel. |
| `retry_pending` | Retry pending | The check failed. Relay starts the next attempt. | Wait, or cancel. |
| `awaiting_step_approval` | Waits for step approval | A workflow step in `approve_before` waits for your decision. Its prerequisites are done. | Read their results in the live dashboard and do the manual checks. Then approve or reject the step, or cancel it. |
| `awaiting_acceptance` | Needs review | The worker finished. For a dispatch, the check passed. | Review the changes. Then record approval or rejection. |
| `completed` | Approved | You recorded approval. | Nothing. Commit the changes with Git if you keep them. |
| `rejected` | Rejected | You recorded rejection. | Undo the changes with Git, or recover or retry the job. |
| `failed` | Failed | The check failed on every attempt, or the worker had an error. | Read the logs. Recover or retry. |
| `cancelled` | Cancelled | You stopped the job. | Recover or retry. |
| `interrupted` | Interrupted | The runner stopped before the job ended, for example after a crash. | Check the folder. Make sure that the old worker stopped. Then recover or retry. |
| `quota_blocked` | Quota blocked | The provider reported a rate limit. | Wait for the reset, or permit another provider. |
| `budget_blocked` | Budget blocked | The job reached a token or cost limit. | Raise the limit, or make the task smaller. |
| `timed_out` | Timed out | The attempt or the job ran too long. | Make the task smaller. Make sure that the check ends on its own. |
| `authentication_required` | Sign-in required | The agent CLI is not signed in. | Sign in to that CLI in a terminal. |
| `waiting_for_approval` | Waiting for approval | The worker needs a permission. | For Claude, approve it with `unblock`. For Gemini, the details show the denied tools. Add a narrow rule to `permissions.allow` in the `agy` settings, or put the necessary text in the prompt. Then start the job again. |
| `skipped` | Skipped | A workflow step did not start, because a step before it failed, you rejected it (`approval_rejected`), or nobody decided in time (`approval_timeout`). | Restart an eligible workflow or run it again. The individual recovery commands cannot start a skipped step. |

### Review the changes

The worker changes the files in your folder directly. It commits nothing. Start a job on a clean working tree when you can. Then the diff shows only the changes of the agent.

1. Review each changed file. In VS Code, select the file in the job. In the terminal, use `git diff`.
2. Keep the changes with `git commit`, or undo them with Git.
3. Record your decision. Use **Record approval** or **Record rejection** in the dashboard, or `accept` or `reject` in the terminal.

> **Note:** Approval and rejection only save your decision in the job record. They do not change files, commit, or merge. The performance reports use them.

### Recover or retry a stopped job

| Action | What it does |
| --- | --- |
| `recover JOB_ID` | Starts one new linked dispatch. It reuses the saved session of the old job when it can. |
| `retry JOB_ID` | Starts one new linked dispatch with a fresh session in the same folder. |

Both need a new prompt and a check command (`--verify-json`). Both keep the model, the effort, the folder, the allowed providers, the limits, and the host reserve of the old job. They do not read the saved settings. The new job gets its own usage allowance, so check the cost of the old job first. You can recover or retry a job that you rejected. You cannot recover or retry an active job, a job that waits for review, an approved job, or a skipped step. The dashboard and the terminal use the same rule.

## The dashboard

The dashboard is a local web page. It reads the records in the cache on your computer. While it runs, it also reads the quota of each provider every 3 minutes. You can change this interval or turn it off. See [Quota checks](#quota-checks).

### Start the dashboard

| From | How |
| --- | --- |
| VS Code | Run **Relay: Open Dashboard**, or select the dashboard button in the **Relay Jobs** view. VS Code opens the page in your browser. |
| Terminal | Run `python3 "$RUNNER" dashboard --live`. Open the URL that it prints, for example `http://127.0.0.1:53017/`. Press Ctrl+C to stop it. |

The dashboard has other forms for the terminal:

| Command | What it shows |
| --- | --- |
| `dashboard` | One table of the recent jobs in the terminal. Use `--limit N` to show N jobs (default 20). |
| `dashboard --watch 5` | The same table. It updates every 5 seconds. |
| `dashboard --html jobs.html` | A searchable offline HTML file. Use a new file name each time. |
| `dashboard --live` | The live dashboard with all tabs. |

The live dashboard listens only on `127.0.0.1`, on a new port each time. Only the page from the printed URL can change jobs or settings. It reads one cache. Start it with the same `AGY_ORCHESTRATOR_CACHE_DIR` as the jobs that you want to see.

The top bar shows the connection state. "Live" means that the page gets updates. "Updates unavailable. Retrying…" means that the page cannot reach the dashboard process.

### Jobs tab

The **Jobs** tab (Job explorer) updates every 2 seconds. It shows all jobs in the cache, also jobs from other folders.

The four cards at the top filter the list:

| Card | Shows |
| --- | --- |
| All jobs | Every job in this cache. |
| Active | Planned, running, verifying, or retry pending jobs. |
| Needs action | Workflow steps that wait for approval, jobs that stopped in the last 3 days, and finished jobs that wait for a review. The most urgent job is first. |
| Decided | Approved or rejected jobs. |

Jobs that one chat started are together under an **Orchestrator** row. The orchestrator is your chat in Claude Code, Codex, or Antigravity. A job has no orchestrator if you started it from the dashboard or the extension, if it has no host provider, or if it is from an older version of Relay.

Select the **Orchestrator** row to see its jobs. Open **Activity** to load the latest messages and tool calls of the chat. Relay reads them from the session file of the host and does not save a copy. It does not show your own messages or the reasoning text. Select **Reload activity** to read the file again.

Use **Search jobs** to find a job by job ID, workflow, step, role, task, model, provider, status, or stop reason. Use **Status** to show one status. Use **Previous** and **Next** to change the page. `--limit` sets the number of jobs on each page.

Select a job to see its details on the right. The details have these sections:

| Section | Shows |
| --- | --- |
| Header | The status, the task type, the job ID, and the buttons. |
| Summary | The worker model and effort, the phase, the start time, the last update, the stop reason, the check result, the folder, and the cost across attempts. |
| Workflow | For a workflow step: the workflow ID, the step, its prerequisites, its commits, the earlier checks, the manual checks, the approval, and the skip reason. |
| Answer | The final answer of the worker, from the last attempt that gave one. A workflow job that gives its result to other steps shows no answer. |
| Prompt | The task as you gave it, without guardrails, skills, or retry notes. |
| Changed files | The files that the job changed, with their Git status. |
| Activity log | Each status change, with the time, the phase, and the model. Older jobs can have only one entry. |
| Attempts and verification | Each attempt: provider, effort, worker result, check exit code, failure, tokens, time, and cost. It also shows the baseline check, if you used `--baseline`. |
| Work trace | Loads when you open it. The model's messages and each tool call with its input and output, from the session of the last attempt. The trace shows the number of reasoning steps, but not their text. |
| Handoff packet | Only for a job with a handoff file. Loads when you open it. The original prompt, the changed files, the diff, and the suggested fallbacks. |
| Routing decisions | The routing policy, the risk, the complexity, the host provider and reserve, the allowed providers, the limits, the planned attempts, the candidate models, and the skipped attempts. |
| Related records | The benchmark, the handoff file, the stdout and stderr files of `parallel --out-dir`, and the parent job. |

The buttons depend on the status:

| Status | Buttons |
| --- | --- |
| Needs review | **Record approval**, **Record rejection**. The browser asks you to confirm. The worker stays stopped, and the files stay as they are. |
| Active | **Request cancellation**. The browser asks you to confirm. |
| Waits for step approval | **Approve step**, **Reject step**, **Request cancellation**. The header shows the results and the manual checks of the prerequisites. **Reject step** asks for a one-line reason. The first decision wins. |
| Stopped or rejected (not approved, not skipped) | **Recover job**, **Retry job**. These open the **Commands** tab with the job ID filled in. |

A cost marked "(includes estimates)" uses the local price list for attempts without a reported cost. Estimates use the base input and output rates, and the lower rate for cached input if the price list has it. They do not include long-context rates or your account pricing.

### Usage tab

The **Usage** tab shows where your money and your tokens go. It reads the job records of all projects. It makes no model requests. Select the time range, and filter by provider, task, project, or host.

All amounts are values at API prices. With a subscription, they are not the amount that you pay.

| Section | Shows |
| --- | --- |
| All spend for each day | The cost of Relay jobs and of your other Claude Code and Codex chats. See [Chats outside Relay](#chats-outside-relay). |
| Relay numbers | The cost, the cost of today, the tokens, the part of the input that came from the cache, the jobs, the part of the jobs that passed the first check, the cost of a job, and the worker time. |
| Advice | Tips from fixed rules, for example a cheaper model that passed the same type of check. Select **Show jobs** to see the jobs behind a tip. |
| Relay cost for each day | The cost or the tokens of the Relay jobs of each provider over time. |
| Provider quota | The used part of each quota window of Claude, Codex and Gemini, with its history. The line on the bar shows how much of the time is gone. Set **Check automatically**, or select **Check quota now**. See [Quota checks](#quota-checks). |
| Token mix | New input, cached input, and output tokens. |
| Where the money goes | The cost, jobs, tokens, check results, approvals, and time by model, task, project, provider, effort, or host. Select **Export CSV** to save the table. |
| Which model does which task | The cost for each task and model. A stronger color means a higher cost. |
| When jobs start, How jobs end | The busy hours, and the results of the jobs. |
| Most expensive jobs, Latest workflows | The jobs and workflows with the highest cost or the latest start. Select a job to open it. |

"≥" before a cost means that the real cost is at least this amount, because some attempts have no known cost. Point to the cost to see how many. Costs are not the same as your subscription charges.

In the terminal, use `usage`, for example `usage --days 7 --task coding`. Add `--compact` for a short result that an agent can read.

#### Chats outside Relay

The section **All spend for each day** also counts the chats that you had without Relay. Relay reads them from the local logs of Claude Code and Codex.

- **What Relay reads:** the times, models, token counts, session IDs and folders. It does not save prompts or answers. It sends nothing to a server.
- **What is not included:** Gemini chats, because agy does not report their tokens in a log. Requests to a model without a known price are not in the cost. The report shows their number.
- **Relay workers:** their sessions are not counted again. The other sections and the filters for task, project and host use only Relay jobs. **Relay: Daily Spend Alert Usd** also uses only Relay jobs, unless you turn on **Relay: Daily Spend Alert Includes Chats**.
- **Deleted logs:** Relay keeps the counts when a CLI deletes an old log.

To turn this off, set **Count chats outside Relay** to off in the **Settings** tab. To delete the saved counts, delete `chat-usage.json` from the cache folder.

#### Quota checks

A quota check asks Claude Code, Codex and the Antigravity CLI for the used quota. It uses your existing sign-in, starts no model, and costs no tokens.

| Check | How |
| --- | --- |
| Automatic | Every 3 minutes while the dashboard runs or VS Code is open with a trusted local workspace. |
| Manual | Select **Check quota now** in the **Usage** tab, or run `quota`. This always works. |

You can change the interval in these places:

- **Check automatically** in the **Provider quota** section, in the dashboard and in VS Code. Select **Off, manual only** to stop the automatic checks.
- **Quota check interval (minutes)** in the **Settings** tab, from 0 to 1440. 0 means manual only.
- `quota --save-interval 10` in a terminal.
- **Relay: Quota Check Minutes** in the VS Code settings. If you set it, it applies to VS Code only and comes first there.

The first three places change the same saved value. The dashboard and all VS Code windows share the time of the last check, so they do not check twice in one interval. If a provider gives no reading, the section shows "The last check got no reading." and the age of the last reading.

### Stored records tab

The **Stored records** tab shows the data that Relay saved in the cache. It shows the path of the cache at the top. Select **Refresh records** to read the data again.

| Section | Shows |
| --- | --- |
| Cache inventory | The number of jobs, metrics, benchmarks, sessions, handoffs, and worktrees. For handoffs and worktrees, it shows the names only. |
| Recorded usage | Totals for each task type, model, and effort: attempts, retries, worker failures, checks passed, first-pass rate, tokens, time, and cost. |
| Usage by attempt | One row for each recorded attempt. |
| Job performance | Results grouped by task, complexity, risk, and the first model and effort: first-pass rate, approval rate, rejection rate, retry rate, median and 95th percentile time, tokens, and cost. |
| Benchmarks | Each model comparison, with a summary and each trial. |
| Saved session settings | The folder, model, effort, and policy that Relay saved for each session. Relay uses them on `resume`. |
| Provider cooldowns | Each provider on cooldown, with the reset time. |

Usage records contain the task type, the model, the effort, the time, the check result, the cost, and the tokens. They do not contain prompts, paths, session IDs, or transcripts. Token counts and reported costs do not show your subscription charges.

### Commands tab

The **Commands** tab prepares a runner command for you.

1. Select a command in **Command**. The list shows all runner commands except `parallel`.
2. Fill in the fields. The fields have the names of the command options, for example `--task-type`. **Model** and **Reasoning effort** show only the values that the selected provider and model support.
3. Select **Prepare command**. The dashboard shows the full command. It adds your saved settings to the command and adds `--ignore-settings`, so the command shows every value that it uses.
4. Check the command.
5. Select **Run command** to run it in the dashboard, or **Copy for terminal** to run it yourself. The browser asks you to confirm before it runs a command.

If you change a field after you prepare the command, prepare it again.

The dashboard can run these commands: `preflight`, `route`, `plan`, `dispatch`, `recover`, `retry`, `capabilities`, `run`, `resume`, `review`, `skills list`, `skills search`, `cooldowns list`, `cooldowns clear`, `quota`, `bg`, `unblock`, `list`, `stop`, `accept`, `reject`, `cancel`, `approve-step`, `reject-step`.

You must run these commands in a terminal: `jobs`, `status`, `watch`, `explain`, `trace`, `usage`, `benchmark`, `dashboard`, `performance`, `metrics`, `handoff`, `logs`, `wait`, `rm`, and `parallel`. A command also becomes terminal-only if you use an option that needs files or more trust, for example `--prompt-file`, `--context-file`, `--add-dir`, `--full-context`, `--sandbox danger-full-access`, or `--permission-mode bypassPermissions`.

**Command activity** lists the commands that you started in this dashboard session, with their state and exit code. It keeps the last 24 commands until you stop the dashboard. Up to 4 commands can run at the same time. The dashboard shows the result only for short reports, such as `preflight`, `route`, `plan`, and `capabilities`. For a job, look in the **Jobs** tab.

### Settings tab

The **Settings** tab saves default values for new commands. The dashboard and the terminal use the same defaults. The extension uses them too, for every value that its own settings leave empty. See [Dashboard settings](#dashboard-settings) for each field and [Which setting wins](#which-setting-wins) for the order.

The tab shows the active cache. If the terminal that started the dashboard sets `AGY_ORCHESTRATOR_HOST_PROVIDER`, the tab says so. Point to the **i** button next to a field to read its description.

- Select **Save settings** to save the form. The dashboard checks each value first.
- Select **Clear form**, then **Save settings**, to go back to the built-in defaults.
- An empty field uses the built-in default.

### Guide tab

The **Guide** tab shows this guide. Use the contents list on the left to go to a section.

## Dashboard settings

The dashboard saves these settings in `settings.json` in the cache. The column "Used by" lists the commands that read the setting. A command option always takes precedence over a saved setting.

### Routing

| Field | Option | Default | Used by | What it does |
| --- | --- | --- | --- | --- |
| Host provider | `--host-provider` | No host provider | route, plan, dispatch, benchmark, run, resume, unblock, handoff, parallel, review, bg | The provider that you use yourself at the same time. Relay protects its quota. Balanced routing prefers other providers. To choose workers, use Allowed providers, Task roles or Pinned dispatch model. `AGY_ORCHESTRATOR_HOST_PROVIDER` overrides this setting. |
| Allowed providers | `--allow-provider` | Route can use any provider. Plan, Dispatch, and Benchmark need a selection. | route, plan, dispatch, benchmark | The providers that the router can use. A model must belong to an allowed provider, also when you set it as a task preference. |
| Routing policy | `--routing-policy` | Balanced | route, plan, dispatch | Balanced follows the normal model order of the task. Economy prefers a lower estimated cost. Quality prefers higher-tier models. |
| Host quota reserve (%) | `--host-reserve-percent` | 20% with a host provider | the same as Host provider | The part of each reported quota window that Relay keeps for the host. A shared worker does not start when the remaining quota is at or below this reserve. Relay ignores it when no host provider is set. |
| Pinned dispatch model | `--model` | Automatic routing | plan, dispatch | Uses this model for each Plan or Dispatch attempt. A pin takes precedence over the task preferences. It turns off the automatic fallback. |
| Pinned model effort | `--effort` | Set by routing | plan, dispatch | The reasoning effort for the pinned model. Select a pinned model first. |

> **Note:** A pinned dispatch model also applies to the jobs that you start in VS Code. Then the extension setting **Preferred Model** has no effect. Leave this field empty unless you want one model for all jobs.

### Task roles

There is one box for each task type. Each box has **Model** and **Reasoning effort**.

| Field | Option | Default | Used by | What it does |
| --- | --- | --- | --- | --- |
| Model | `--<task>-model`, for example `--coding-model` | The first model in the order of the task, for example `claude-sonnet-5-6` for `coding` | route, plan, dispatch | The model to try first for this task type. It becomes `--preferred-model`. If it fails a routing check, Relay uses the normal order. |
| Reasoning effort | `--<task>-effort` | The effort of the task, for example medium for `coding` | route, plan, dispatch | The effort for the preferred model of this task. |

A task role does not apply when a model is pinned, or when the command gives `--preferred-model`.

### Worker models

| Field | Option | Default | Used by | What it does |
| --- | --- | --- | --- | --- |
| Claude model | `--claude-model` | claude-sonnet-5-6 | run, bg, review | The model for a new Claude worker when the command gives no model. |
| Claude reasoning effort | `--claude-effort` | Medium | run, bg, review | The effort for the saved Claude model. |
| Codex model | `--codex-model` | gpt-6.2-sol | run, review | The model for a new Codex worker when the command gives no model. |
| Codex reasoning effort | `--codex-effort` | Medium | run, review | The effort for the saved Codex model. |
| Gemini model | `--gemini-model` | gemini-4-neon | run | The model for a new Gemini worker when the command gives no model. |
| Gemini reasoning effort | `--gemini-effort` | Medium | run | The effort for the saved Gemini model. |

These settings apply only to `run`, `bg`, and `review`. They do not apply when you continue a session with `--resume` or `--continue`. `bg` always uses Claude. `review` uses Codex unless you give `--provider`. With empty fields, `review` uses `claude-opus-5-6` or `gpt-6.3-astra` with high effort.

### Dispatch limits

| Field | Option | Default | Used by | What it does |
| --- | --- | --- | --- | --- |
| Dispatch attempts | `--max-attempts` | 1 | plan, dispatch | The maximum number of attempts, from 1 to 3. Only a failed check (exit code 1) starts the next attempt. |
| Send check output to retries | `--failure-output` | On | plan, dispatch, parallel | Sends a redacted part of the failed check output to the next attempt. For `parallel`, `failure_output` in the jobs file comes first. |
| Review repeated failures | `--diagnose-failures` | Off | plan, dispatch | Asks a different provider for the cause before the third attempt. Adds one paid run. It has no effect with fewer than three attempts, fewer than two allowed providers, a pinned model or a skipped check. |
| Dispatch attempt timeout (seconds) | `--timeout` | 7200 (2 hours) | plan, dispatch | The time limit for each worker attempt and each check. |
| Total dispatch time (seconds) | `--max-job-seconds` | No limit | plan, dispatch | The time limit for the full dispatch, with all attempts and checks. |
| Input token limit | `--max-input-tokens` | No limit | plan, dispatch | The input token limit for all attempts together. Relay checks it before a retry. |
| Output token limit | `--max-output-tokens` | No limit | plan, dispatch | The output token limit for all attempts together. Relay checks it before a retry. |
| Job cost limit (USD) | `--max-job-cost-usd` | No limit | plan, dispatch | The cost limit in US dollars. Relay checks the reported cost before a retry. It also gives the remaining budget to Claude. |

Relay checks token and cost limits between attempts. One attempt can go past a limit. If an attempt does not report its usage, Relay does not start the next attempt.

### Parallel jobs and usage records

| Field | Option | Default | Used by | What it does |
| --- | --- | --- | --- | --- |
| Parallel workers | `--max-workers` | 2 | parallel | The maximum number of workers that `parallel` runs at the same time. |
| Record usage metrics | `--record-metrics` | On | plan, dispatch, run, resume, unblock, handoff, parallel, review | Saves local usage records: tokens, time, and cost. Off affects only the metrics reports. The job records stay. |
| Save prompts and answers | `--record-job-text` | On | plan, dispatch, run, resume, unblock, handoff, parallel, review | Saves each job's prompt and final answer in a local file, so the dashboard can show them. The job record never holds them. Benchmark trials also follow this setting. |
| Require checks between steps | `--strict-gates` | Off | parallel | Stops a workflow before it starts when a step changes files, later steps depend on it, and it has no `verify`. A jobs file or the flag takes precedence. See [Checks between steps](#checks-between-steps). |
| Quota check interval (minutes) | none | 3 | dashboard, VS Code | How often Relay reads the quota while the dashboard or VS Code is open. 0 means manual only. See [Quota checks](#quota-checks). |

A runner ignores saved fields that it does not know, and prints one warning. A newer runner can have saved them.

## VS Code extension settings

Open the VS Code settings (Cmd+, on macOS, Ctrl+, on Linux) and search for `agentRelay`. You can change most job options for one job with **Change Options** in the plan.

Some settings have the mark "User only". VS Code reads them only from your user settings. A workspace or a cloned repository cannot change them. So a project cannot remove your cost limit, your host reserve, or your runner choice.

### Runner settings

#### agentRelay.runnerPath

- Type: text. Default: empty. User only.
- Leave it empty. Then the extension uses the newest runner that it finds. It checks the skill installs in `~/.agents/skills/agent-relay`, `~/.claude/skills/agent-relay`, and `~/.gemini/config/plugins/agent-relay`, and the runner inside the extension. It asks each runner for its version. If two runners have the same version, an installed runner wins, so the terminal and the extension use the same files.
- Set it to an absolute path of `orchestrator_job.py` to use a runner from a source checkout. Then the extension always uses that runner.
- The **Relay** output channel shows the runner that the extension uses. If an installed skill is older, the extension shows a warning once. Run `install.sh` again to update the skill.

#### agentRelay.pythonPath

- Type: text. Default: `python3`. User only.
- The Python 3.10 or later program that runs the runner. Use a name on your `PATH` or an absolute path.

### Job settings

#### agentRelay.providers

- Type: list. Default: `claude`, `codex`. Values: `claude`, `codex`, `gemini`.
- The providers that are selected first when you start a job. You can change the selection for each job.
- The extension always sends the providers that you select. So this setting and your selection take precedence over **Allowed providers** in the dashboard.

#### agentRelay.taskType

- Type: choice. Default: `coding`. Values: the 13 task types in [How Relay selects a model](#how-relay-selects-a-model).
- The kind of work. The router uses it to select the model and the effort. The extension always sends it.
- The dashboard **Task roles** box for this task type applies, unless you set **Preferred Model**.

#### agentRelay.maxAttempts

- Type: number or empty. Default: empty. Values: 1, 2, 3.
- The number of attempts for each job. A failed check starts the next attempt.
- Empty: the extension sends nothing. Relay uses **Dispatch attempts** from the dashboard, or 1.

#### agentRelay.failureOutput

- Type: true, false or empty. Default: empty. User only. Needs runner 1.14.0 or newer.
- Sends a redacted part of the failed check output to the next attempt. Redaction can miss a secret. Set it to `false` if your check prints private data.
- Empty: the extension sends nothing. Relay uses **Send check output to retries** from the dashboard, or on.

#### agentRelay.diagnoseFailures

- Type: true, false or empty. Default: empty. User only. Needs runner 1.14.0 or newer.
- After two failed attempts, asks a different provider for the cause. This adds one paid run.
- The extension sends it only if **Max Attempts** is 3 and you select two or more providers. The plan shows if the review is on.
- Empty: the extension sends nothing. Relay uses **Review repeated failures** from the dashboard, or off.

#### agentRelay.maxJobCostUsd

- Type: number or empty. Default: empty. User only.
- The cost limit for each job, in US dollars.
- Empty: the extension sends nothing. Relay uses **Job cost limit (USD)** from the dashboard. If that is empty too, there is no limit.

#### agentRelay.attemptTimeoutMinutes

- Type: whole number or empty. Default: empty.
- The time limit for each attempt, in minutes. The extension sends it to the runner in seconds (`--timeout`).
- Empty: the extension sends nothing. Relay uses **Dispatch attempt timeout (seconds)** from the dashboard, or 120 minutes.

#### agentRelay.preferredModel

- Type: text. Default: empty. Example: `claude-sonnet-5-6`.
- The model that the router tries first. The router uses it only when it passes the routing and quota checks. The model must belong to a selected provider. If the runner does not know the model, the job does not start.
- Set: it takes precedence over the dashboard **Task roles**.
- Empty: Relay uses the dashboard **Task roles** for the task type, or the normal model order.
- A **Pinned dispatch model** in the dashboard takes precedence over this setting.

#### agentRelay.preferredEffort

- Type: choice. Default: empty. Values: `medium`, `high`, `xhigh`, `max`.
- The reasoning effort for **Preferred Model**. It applies only when **Preferred Model** is set. The model must support the effort.
- Empty with a preferred model: Relay uses the effort of the task type.

### Host quota settings

#### agentRelay.hostProvider

- Type: choice. Default: empty. Values: `claude`, `codex`, `gemini`. User only.
- The agent that you use at the same time as Relay, on the same account. Relay then keeps **Host Reserve Percent** of its quota for you. See [How Relay protects your quota](#how-relay-protects-your-quota).
- Set: it takes precedence over the dashboard **Host provider** and over `AGY_ORCHESTRATOR_HOST_PROVIDER`.
- Empty: the extension sends nothing. Relay uses `AGY_ORCHESTRATOR_HOST_PROVIDER` from the environment of VS Code, or the dashboard **Host provider**. Without either, Relay keeps no reserve.

| Host Provider | What Relay does |
| --- | --- |
| empty | See the item above. |
| `codex` | Relay prefers the other providers. It uses Codex only while more than the reserve of each Codex quota window is left. |
| `claude` | Relay prefers the other providers. Relay uses Claude only while more than **Host Reserve Percent** of each Claude quota window is left. If the Claude quota is unknown, select **Allow Unknown Host Quota** to permit Claude. |
| `gemini` | Relay prefers the other providers. It sends Gemini work through `agy` only while more than the reserve of each Gemini quota window is left. In the Antigravity editor, Relay does not use `agy`, because Antigravity runs Gemini itself. |

#### agentRelay.hostReservePercent

- Type: whole number from 0 to 100, or empty. Default: empty. User only.
- The part of each host quota window that Relay does not use. It applies only when a host provider is set.
- Set and **Host Provider** set: it takes precedence over the dashboard **Host quota reserve (%)**.
- Empty: Relay uses **Host quota reserve (%)** from the dashboard, or 20%.
- The extension does not send this value when **Host Provider** is empty.

#### agentRelay.allowUnknownHostQuota

- Type: on or off. Default: off. User only.
- Lets Relay send work to the host provider when it cannot read the quota of that provider. Then Relay cannot keep the reserve.
- It applies only when **Host Provider** is set. There is no dashboard setting for it.

### Quota check setting

#### agentRelay.quotaCheckMinutes

- Type: a whole number from 0 to 1440, or empty. Default: empty.
- How often VS Code reads the quota of each provider, in minutes. 0 checks only when you select **Check quota now**.
- Empty: VS Code uses **Quota check interval (minutes)** from the dashboard, or 3 minutes.
- Only your user settings can set it. See [Quota checks](#quota-checks).

### Notification setting

#### agentRelay.notifyOnFinish

- Type: on or off. Default: on.
- Shows a notification when a job in this workspace ends. This includes the jobs that you start in a terminal.
- The runner does not use this setting.

### Usage and display settings

The runner does not use these settings.

#### agentRelay.showStatusBar

- Type: on or off. Default: on.
- Shows the active jobs, the jobs that need your decision, and the cost of today in the status bar.

#### agentRelay.markChangedFiles

- Type: on or off. Default: on.
- Marks a file with **R** in the Explorer when a job changed it in the last 24 hours and the result waits for your review. Files in a worktree get no mark.

#### agentRelay.dailySpendAlertUsd

- Type: a number larger than 0, or empty. Default: empty.
- Shows one warning each day when the jobs of all projects cost this amount. It does not stop jobs. To set a limit for a job, use **Max Job Cost Usd**.

#### agentRelay.dailySpendAlertIncludesChats

- Type: on or off. Default: off.
- Also counts your Claude Code and Codex [chats outside Relay](#chats-outside-relay) for **Daily Spend Alert Usd**. The warning shows both amounts.
- This needs runner 1.23.0 or later, and **Count chats outside Relay** must be on. If the cost of the chats is not available, the alert counts only Relay jobs, and the tooltip of the status bar says so.

## Which setting wins

Relay takes each value from the first source that has it:

```text
 1. An option on the command
    (a terminal option, a field in the Commands tab, or a value
     that the VS Code extension sends from its settings or from Change Options)
 2. The AGY_ORCHESTRATOR_HOST_PROVIDER environment variable   (host provider only)
 3. The saved dashboard settings (settings.json)
 4. The built-in default
```

The VS Code extension sends a value only when its setting is not empty. An empty extension setting does not mean "no limit". It means "use the dashboard setting, or the built-in default".

`--ignore-settings` skips step 3 for one command. `recover` and `retry` do not read the saved settings. They copy the values of the old job.

This table shows the result for each value in a job that you start in VS Code:

| Value | Extension setting | Dashboard setting | The job uses |
| --- | --- | --- | --- |
| Providers | `agentRelay.providers` (your selection) | Allowed providers | Always your selection in VS Code. |
| Task type | `agentRelay.taskType` | none | Always the extension value. |
| Attempts | `agentRelay.maxAttempts` | Dispatch attempts | The extension value. If empty: the dashboard value, or 1. |
| Check output in retries | `agentRelay.failureOutput` | Send check output to retries | The extension value. If empty: the dashboard value, or on. |
| Failure review | `agentRelay.diagnoseFailures` | Review repeated failures | The extension value. If empty: the dashboard value, or off. |
| Cost limit | `agentRelay.maxJobCostUsd` | Job cost limit (USD) | The extension value. If empty: the dashboard value, or no limit. |
| Attempt timeout | `agentRelay.attemptTimeoutMinutes` | Dispatch attempt timeout (seconds) | The extension value. If empty: the dashboard value, or 120 minutes. |
| First model | `agentRelay.preferredModel` and `agentRelay.preferredEffort` | Task roles | A dashboard pinned model, if set. Otherwise the extension value. If empty: the task role, or the normal order. |
| Pinned model | none | Pinned dispatch model and effort | The dashboard value. It turns off fallback for VS Code jobs too. |
| Routing policy | none | Routing policy | The dashboard value, or balanced. |
| Total time, token limits | none | Total dispatch time, Input and Output token limit | The dashboard value, or no limit. |
| Usage records | none | Record usage metrics | The dashboard value, or on. |
| Saved prompts and answers | none | Save prompts and answers | The dashboard value, or on. |
| Strict gates | none | Require checks between steps | The `--strict-gates` flag, then the jobs file, then the dashboard value, or off. |
| Host provider | `agentRelay.hostProvider` | Host provider | The extension value. If empty: `AGY_ORCHESTRATOR_HOST_PROVIDER`, then the dashboard value, then none. |
| Host reserve | `agentRelay.hostReservePercent` | Host quota reserve (%) | The extension value, if a host provider is set in the extension. Otherwise the dashboard value, or 20%. No reserve without a host provider. |
| Unknown host quota | `agentRelay.allowUnknownHostQuota` | none | The extension value, if a host provider is set in the extension. |
| Quota check interval | `agentRelay.quotaCheckMinutes` | Quota check interval (minutes) | In VS Code: the extension value. If empty: the dashboard value, or 3 minutes. The dashboard always uses its own value. |

The plan dialog in VS Code shows the host provider and the reserve that the job uses, from all sources. Read it before you select **Run Job**.

## Workflows with many steps

`parallel` runs many jobs from one JSON file. Run it in a terminal. The dashboard does not start it.

```bash
python3 "$RUNNER" parallel --jobs-file jobs.json --compact
```

```json
[
  {"id": "edit", "provider": "claude", "task_type": "coding", "verify": ["python3", "-m", "unittest"],
   "prompt": "Implement the agreed change."},
  {"id": "inspect", "depends_on": ["edit"], "results_from": ["edit"], "provider": "codex",
   "task_type": "review", "author_provider": "claude", "prompt": "Review the changes in this checkout."}
]
```

| Field | What it does |
| --- | --- |
| `id` | A unique name for the step. |
| `depends_on` | The steps that must succeed first. A failed step skips the steps that depend on it. |
| `results_from` | Gives the result of an earlier step to this step as data. It needs runner 1.3.0 or later. |
| `worktree` | Runs the step in its own Git worktree with this label (`true` or a name). A blank label is an error. |
| `verify` | A check for the step. It needs runner 1.4.0 or later. A step without a worktree can have it from runner 1.7.0. |
| `base_from` | Starts the worktree of this step from the verified code of an earlier step. It needs runner 1.4.0 or later. |

`--max-workers` (or **Parallel workers** in the dashboard) sets the number of steps that run at the same time. The default is 2. Relay rejects cycles, missing steps, and duplicate IDs before it starts. Relay never merges worktrees. In a chain of worktree steps, integrate only the last worktree. For the full rules, read the "Dependent jobs" part of the README on [GitHub](https://github.com/kogolar/agent-relay#dependent-jobs).

### Checks between steps

Give `verify` to every step that changes files when a later step depends on it. Do this also for small steps. Without a check, the next step starts when the worker only ended without an error. Read-only steps (`restricted`, review tasks, Codex `sandbox: "read-only"`, or Claude `permission_mode: "plan"`) do not need a check. Do not add `verify: ["true"]`. That check proves nothing.

- **Warning:** `parallel` and its dry run list each editing step that has dependents and no `verify` in `ungated_steps`, and print a warning. The run continues.
- **Strict mode:** strict mode stops the workflow before any worker starts (exit code 2). Turn it on with `--strict-gates`, with `"strict_gates": true` in a jobs object, or with **Require checks between steps** in the dashboard. The first source that is set wins, in this order: the flag (`--strict-gates` or `--no-strict-gates`), the jobs file, the saved setting. Else it is off. `--ignore-settings` drops the saved setting. The output field `strict_gates` shows the value and its source.
- **Steps without a worktree:** a step that edits the shared workspace can have `verify`. Its check runs in the step's directory while the step still holds the workspace. The check command can change files there. A read-only step without a worktree cannot have `verify`.
- **Earlier checks:** set `"recheck_upstream": true` in the jobs object to run the checks of all earlier steps of a `base_from` chain again, after a step's own check passes. A step that breaks an earlier check retries if its `max_attempts` permits it. If the check still fails, the step stops and its `base_from` consumers are skipped. The failure reason is `upstream_check_failed` or `repeated_failure`. A setup error stops the step with `verification_setup`. When the mode is on, every step with `base_from` needs its own `verify`. Each step shows the earlier checks that ran on its last attempt in `upstream_checks`. The dashboards and the VS Code extension show each earlier check, with its step, its result and its exit code ("Earlier checks"). The full output of a failed earlier check on the last attempt goes only to the `--out-dir` files `<prefix>.upstream_check.stdout.txt` and `.stderr.txt`.
- **Trust and cost:** an earlier check runs in the later step's tree. The later step can change the files that the check runs, for example the tests. Use checks that you trust, and review changes to tests. A chain of n steps runs n × (n − 1) / 2 more checks.
- **Version gate:** a jobs object (`{"strict_gates": ..., "recheck_upstream": ..., "jobs": [...]}`) needs runner 1.7.0 or newer. Older runners reject it with an error. Check that the `runner` field of the `--version` JSON output is 1.7.0 or newer.
- **Manual checks:** some checks need a person, for example "open the page and see that it still shows the banner". Put them in the jobs object: `"manual_checks": {"build": ["Open /login and see the banner"]}`. Each step can have 1 to 20 one-line checks of up to 500 characters. Relay never runs these checks and never marks them as passed. The dry run, each step's record and row, and the summary list them with `"run_by_relay": false`. Do them yourself before you integrate the work. A check that a command can do belongs in `verify`, because only `verify` gates the next step.
- **Step approval:** `"approve_before": ["deploy"]` makes the runner wait before `deploy` starts, until you approve the results of its prerequisites. The step must have `depends_on`. The step shows the status **Waits for step approval**, and the runner prints the two commands on stderr: `approve-step <job ID>` lets the step start, and `reject-step <job ID> --reason TEXT` skips it with `approval_rejected` and your reason. You can also use the **Approve step** and **Reject step** buttons in the live dashboard or the VS Code extension. The first decision wins. Without a decision, the step is skipped with `approval_timeout` after `approval_timeout_minutes` (default 60, from 1 to 1440). **Cancel** also ends the wait. The live dashboard shows the result of each prerequisite next to these buttons (runner 1.19.0 or newer). For this, Relay saves the result in the local job text when the step starts to wait. With `--no-record-job-text`, it does not save the result, and the dashboard says so. The manual checks of the prerequisites show as the checklist of the approval. A waiting step uses one worker slot of `--max-workers`, but it does not hold the workspace.
- **Retries:** a step does not retry by default. `"max_attempts": {"build": 3}` in the jobs object gives `build` up to three attempts. The step must have `verify`. A step whose result other steps read (`results_from`) can also retry. Its consumers get only the passing attempt’s valid result. A check exit code 1 from the step's own check (`verification_failed`) or an earlier step's check (`upstream_check_failed` with `recheck_upstream`) can start another attempt. A setup error stops the step. The note for a failed earlier check names its step and identifies the failed tests or diagnostic codes when available. By default the attempt uses the same model, and every attempt uses the same tree. Set `"retry_escalation": true` in the jobs object to use the dispatch escalation sequence for steps with `task_type` and no model pin or explicit `resume`. A different provider or model starts a fresh session. If no unused eligible route remains, the retry keeps its current route. Provider-specific options restrict escalation to the original provider and a Claude budget cap requires native cost-cap support. The runner resumes the session when it can. Then the worker gets the check note, a redacted part of the check output (unless `"failure_output"` is `false` in the jobs object) and "Correct the failure. Preserve valid edits." Else it gets the original prompt and the same failure information. For a result producer, each attempt also gets the result schema and the instruction to give a complete result. The runner stops before another attempt on cancel, on a provider stop (`provider_stopped`), on the same output from the same check as before (`repeated_failure`), or at the step's `max_budget_usd`. Between attempts the step shows **Retry pending**. The row and the record keep all attempts in `attempts`. A `base_from` consumer starts from the snapshot of the attempt that passed. Each attempt costs like a new run. `"diagnose_failures": true` adds a review before attempt 3. See [ADR-0026](../../docs/adr/0026-workflow-step-retries.md).
- **Path rules:** set `"protected_paths": {"build": ["tests/**"]}` to prevent changes to the test files and `"allowed_paths": {"build": ["src/**", "README.md"]}` to permit changes only in those paths. Each map must name existing steps and each step must have 1 to 100 patterns of up to 500 characters. Patterns are case-sensitive and use `/` from the repository root. `*`, `?` and character classes match within one component. `**` as a complete component matches zero or more components. A protected match always fails. Omit the allowed map for a step to permit other paths. Relay measures the Git-visible changes on each worker attempt, including edits, additions, deletions, both ends of a rename and commits. Existing edits that the worker leaves unchanged do not count. For a `base_from` source, Relay also checks the actual snapshot against its input commit. The check runs before verification. A violation fails the step with `path_rule_failed`; a measurement error gives `path_rule_error`. A violation does not start a retry. The rules and result appear in `path_guard` in the dry run, step record and row, and `path_guards` in the summary. Ignored untracked files and changes outside the repository are outside the scope of this check. These fields need runner 1.12.0 or newer. Earlier runners reject them. See [ADR-0036](../../docs/adr/0036-workflow-path-guards.md).
- **Step time limits:** `timeout` in a step takes precedence over the `parallel --timeout` flag. The limit in seconds applies separately to the worker and its check on each attempt. If neither source sets a value, the worker has no time limit and each check has a limit of 7200 seconds. Earlier checks use the timeout of their own step. The runner has no total step deadline. For example, a step with `timeout: 1800` and `max_attempts: 3` can take about three hours for its workers and own checks alone. Approval waits, setup and earlier checks can add time. Set a timeout if you need a strict limit for the worker and check.
- **Workflow budget:** set `"workflow_budget_usd": 5` in the jobs object. Give each step a positive `max_budget_usd`, for example `1.5`. The scheduler reserves this amount before it starts a step. It waits for active steps to settle if their reservations use the remaining budget. If the step still cannot reserve, it is skipped with `workflow_budget_reached`. Failed attempts also count. The runner uses reported costs or catalog estimates. If costs are unknown, it charges at least the reservation. This includes an attempted launch that gives an error before the runner can confirm that the worker started. A step skipped before an attempt costs zero. This budget controls which steps start. Actual provider spend can exceed a reservation. The summary and step details show the budget charges. This field needs runner 1.11.0 or newer. Older runners reject it. See [ADR-0031](../../docs/adr/0031-workflow-budget.md).
- **Version gate for checks and approvals:** `manual_checks`, `approve_before` and `approval_timeout_minutes` need runner 1.9.0 or newer. `max_attempts` needs runner 1.10.0 or newer. Runners 1.10–1.12 only retry the step’s own check on non-producers. Retries of result producers, retries after an earlier check and `retry_escalation` need runner 1.13.0 or newer. Older runners reject unknown jobs-object fields.

### Restart a workflow

Use the workflow ID from the previous summary and supply the same jobs file and effective settings.

```bash
python3 "$RUNNER" parallel --resume-from <workflow_id> --jobs-file jobs.json --dry-run
python3 "$RUNNER" parallel --resume-from <workflow_id> --jobs-file jobs.json
```

Every step must use a Git worktree. Every reused step needs a verified snapshot that Git can still read. Relay rejects explicit session continuation, a changed specification, an incomplete source workflow, and a successful step without a verified snapshot. If a step that needs to run again requires a private upstream result from a reused step, the restart stops. Relay keeps those results in memory only.

A restart creates a new workflow ID and job records that link to the previous run. Reused steps make no worker calls and consume no new budget. Failed and skipped steps start from the original base or their prerequisite's verified snapshot. They run their checks and wait for any configured approval again. The new run has its own workflow budget. Keep the original jobs file. A workflow from a runner without restart manifests requires a complete new run. Worktree cleanup can eventually make a snapshot unavailable. See [ADR-0042](../../docs/adr/0042-workflow-restart.md).

### What the next step gets

A step with `results_from` gets the result of each earlier step as data. A result has the fields `decisions`, `interfaces`, `open_questions` and `warnings`. From runner 1.8.0, it can also have `rejected` (approaches that the step tried and dropped, with the reason) and `commands_run` (exact commands that already ran, with their result). These lists are what the earlier worker reports. The runner does not check them.

From runner 1.8.0, a step with `base_from` also gets a block of **runner-checked facts** before the results. The runner reads them from Git and from the check, not from a worker:

- the base commit, the commit where the earlier step started, and its checked snapshot commit,
- the changed files from `git diff --name-status` between those two commits,
- the check command of the earlier step and its result,
- a warning for each changed file that the earlier step's report does not name, by path or by file name.

The results block then has a heading that says that the reports are not checked. The facts block has at most 3,000 characters. With more changed files, the runner shows as many as fit and says how many it left out. The dry run shows `facts_limit_chars`. The step record shows `facts_chars` and `unmentioned_files`. The warnings come from a text match, so treat them as hints: a file name that two files share can hide one of them, and a report that describes a file in other words gives a warning.

### Remove finished worktrees

Use `python3 "$RUNNER" worktrees list` to list registered Relay cache worktrees. Each row gives the path, associated job, status, age in seconds and other associated jobs if present. A tree with no known job has a null job ID and status.

Use `python3 "$RUNNER" worktrees remove <path-or-basename>` to select one or more trees. Relay uses Git to remove only registered detached trees with finished foreground jobs from its cache. It refuses active jobs, locked trees and jobs awaiting acceptance. It also refuses trees with no proven owner or unreadable job records. The `--force-dirty` flag confirms removal of tracked, untracked and ignored local changes. Git index flags such as assume-unchanged and skip-worktree can hide edits. Relay also requires confirmation when these flags are set.

Stop all old runner installations and any detached sessions that use the selected trees before cleanup. Older runners do not record all tree allocations or take the workspace lock for all read-only workers. Relay lists trees of unknown ownership for inspection. It leaves background-managed trees for their provider, even after the session stops.

Relay preserves job records and does not remove other trees automatically. A snapshot commit can become unreachable after removal. Keep the worktrees you need for integration or workflow restart.

## Where Relay keeps data

### The cache

All Relay data is in one folder on your computer. The default is `~/.cache/agy-orchestrator`. Set `AGY_ORCHESTRATOR_CACHE_DIR` to use another folder.

| Path in the cache | Contents |
| --- | --- |
| `jobs/` | One record for each job. |
| `settings.json` | The saved dashboard settings. |
| `sessions/` | The folder, model, and effort of each session, for `resume`. |
| `cooldowns.json` | The providers on cooldown. |
| `handoffs/` | Handoff packets. They can contain prompts and diffs. Read them before you share them. |
| `worktrees/` | The Git worktrees that Relay made. Keep the active worktrees when you clean the cache. |
| `background-worktrees/` | Markers for detached background sessions that use a cache worktree. |
| `metrics/` | The usage records. |
| `quota/` | The quota readings of Claude, Codex and Gemini, for the chart in the **Usage** tab. Each file keeps at most 6000 readings. `checked.json` has the time of the last check. |
| `benchmarks/` | The model comparison reports. |
| `format.json` | The cache format. An older runner stops if the format is newer than it supports. |

A provider stays on cooldown until its reset time. If the reset time is not known, the cooldown is 15 minutes. Use `cooldowns list` and `cooldowns clear` to see or remove cooldowns.

### Environment variables

| Variable | What it does |
| --- | --- |
| `AGY_ORCHESTRATOR_CACHE_DIR` | The cache folder. The default is `~/.cache/agy-orchestrator`. |
| `AGY_ORCHESTRATOR_HOST_PROVIDER` | The host provider when the command gives none. It takes precedence over the saved dashboard setting. |
| `AGY_ORCHESTRATOR_SKILL_ROOTS` | The folders that `--skill` and `skills search` use. Separate them with `:`. |
| `AGY_ORCHESTRATOR_WORKER` | Relay sets it to `1` for each worker. Then the worker cannot start Relay again. Do not set it yourself. |
| `CLAUDE_BIN`, `CODEX_BIN`, `AGY_BIN` | The path of an agent CLI, if it is not on your `PATH`. |

## Command reference

Run `python3 "$RUNNER" COMMAND --help` to see all options of a command.

| Command | What it does |
| --- | --- |
| `--version` | Prints the runner version and the cache format. |
| `preflight` | Checks the agent CLIs, the sign-ins, and the cooldowns. It makes no model requests. |
| `route` | Shows the model that Relay selects, and the fallback order. |
| `plan` | Previews a dispatch. It makes no model requests. |
| `dispatch` | Runs a job with a check and optional retries. |
| `run` | Runs one worker without a check. |
| `resume` | Continues a saved session. |
| `review` | Runs a read-only review with Claude or Codex. |
| `handoff` | Continues a stopped job from a handoff packet with another provider. |
| `parallel` | Runs many jobs, with optional dependencies. |
| `jobs`, `status`, `watch`, `explain` | Show jobs. |
| `worktrees list`, `worktrees remove` | List cache worktrees or remove explicitly selected finished worktrees. |
| `cancel`, `accept`, `reject` | Change the state of a job. |
| `approve-step`, `reject-step` | Start or skip a workflow step that waits for approval. |
| `worktree-file`, `apply-worktree` | Show a file of a worktree job, or copy its changes to the original repository. The extension uses them. |
| `recover`, `retry` | Start a new linked dispatch from a stopped job. |
| `dashboard` | Shows the dashboard. |
| `usage` | Shows costs, tokens, models, quota, and advice for a time range. It makes no model requests. |
| `quota` | Reads the current Claude, Codex and Gemini quota, and saves the reading. `--if-due` reads it only when the check interval passed. `--save-interval MINUTES` changes the interval. |
| `trace` | Shows the messages and the tool calls of the last attempt of a job. |
| `metrics`, `performance` | Show the usage and performance reports. |
| `benchmark` | Compares models on a set of tasks. It runs only with `--execute`. |
| `capabilities` | Shows the models, the efforts, and the features that the runner supports. |
| `skills list`, `skills search` | List or find shared skills for `--skill`. |
| `cooldowns list`, `cooldowns clear` | Show or remove provider cooldowns. |
| `bg`, `list`, `logs`, `wait`, `stop`, `unblock`, `rm` | Manage detached Claude background sessions. |

## Exit codes

| Command | Exit codes |
| --- | --- |
| All commands | `2`: an error. The runner writes the message to standard error. |
| `dispatch`, `plan`, `recover`, `retry` | `0`: the check passed (or a dry run). `1`: the check did not pass. `124`: timed out. `130`: cancelled. |
| `run`, `resume`, `unblock`, `handoff`, `review`, `bg` | `0`: the worker succeeded. Another code: the worker failed, or hit a rate limit or a sign-in problem. |
| `route`, `preflight`, `parallel`, `stop` | `0`: success. `1`: no route, not ready, or one job failed. |
| `wait` | `0`: done. `1`: failed. `3`: blocked. `4`: quota. `5`: sign-in. `6`: session not found. `124`: timed out. |

## Troubleshooting

| Problem | What to do |
| --- | --- |
| "Could not start Python" | Install Python 3.10 or later, or set **Relay: Python Path** to its absolute path. |
| "Open a trusted local workspace in VS Code on macOS or Linux." | Trust the folder. Use a local folder, not a remote window. |
| The **Relay Jobs** view is empty | Relay shows only the jobs for the open folders. Open the dashboard to see all jobs. |
| A provider is not ready, or the plan fails | Install the CLI of that agent and sign in to it in a terminal. Run `preflight`. |
| "The runner does not know the model …" | Change **Relay: Preferred Model**, or leave it empty. |
| "… cannot start: … is not on PATH. No worker started." | Install the program of your check, or correct its name. For a script in your project, use its path, for example `./check.sh`. |
| "Usage needs Relay runner 1.18.0 or later." | Clear **Relay: Runner Path**, or set it to a newer runner. |
| The plan shows no usual cost | Relay needs at least 3 earlier jobs with the same model and effort. |
| A cost in **Usage** changed after an update | Runner 1.18.0 uses the lower price for cached input. Earlier estimates for Codex and Gemini were too high. |
| The job used a model that you did not expect | Look at **Routing decisions** in the dashboard, or run `explain JOB_ID`. Look for a **Pinned dispatch model** in the dashboard settings. |
| The job used no host reserve | Set a host provider in VS Code, in the dashboard, or in `AGY_ORCHESTRATOR_HOST_PROVIDER`. |
| Relay does not use Claude | **Host Provider** is `claude`, and the Claude quota is in the reserve or unknown. Run `quota` to see it. Wait for the reset, lower **Host Reserve Percent**, or permit another provider. For an unknown quota, you can select **Allow Unknown Host Quota**. |
| The quota shows "The last check got no reading." | Sign in to the CLI of that provider in a terminal. Then run `quota` and read `problems` in its result. |
| The quota does not update | Look at **Check automatically** in the **Usage** tab. Automatic checks run only while the dashboard or VS Code is open. |
| The job is quota blocked | Wait for the reset, or permit another provider. Run `cooldowns list`. |
| The job is failed after all attempts | Read the logs and the diffs. Run a new job with a clearer task or more attempts. |
| The job stops after one attempt with a setup error | Your check command exited with a code other than 0 or 1, or it printed a setup error. Fix the command. |
| The job is budget blocked | Raise the cost or token limit, or run a smaller task. |
| The job is timed out | Make the task smaller. Make sure that the check ends on its own. |
| The job is interrupted | Make sure that the old worker stopped. Check the folder. Then recover or retry the job. |
| "Local settings are invalid." | Save new settings in the dashboard, or use `--ignore-settings`. |
| "Update the orchestrator" | A newer runner changed the cache format. Update the extension, or run `install.sh` again. |
| A warning says that a skill install is older | Run `install.sh` again in your Relay checkout. |
| The dashboard says "Updates unavailable" | The dashboard process stopped. Start it again. |

Report other problems on [GitHub Issues](https://github.com/kogolar/agent-relay/issues).
