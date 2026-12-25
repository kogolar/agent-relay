# Relay for VS Code

Relay sends one coding task to an AI coding agent on your computer: **Claude Code**, **Codex**, or **Gemini** (through Antigravity). It selects the model for the task, checks your quota, runs your test command on the result, and shows every changed file as a diff in VS Code.

You decide which agents can receive the task. You see the plan before anything runs. Relay never commits to your branches, merges, or pushes your code. Terminal workflows can pass verified code between worktrees. Relay makes snapshot commits only under `refs/relay/workflows/`. Relay deletes the refs at the end of the run.

![The Overview, Needs Action and Relay Jobs views, and the diff of a changed file. The data is a demo.](https://raw.githubusercontent.com/kogolar/agent-relay/main/docs/assets/vscode/jobs-and-diff.png)

For the full documentation, read the [Relay user guide](https://github.com/kogolar/agent-relay/blob/main/skills/agent-relay/GUIDE.md). The dashboard also shows it in its **Guide** tab.

## What you can do

- **Start a job from where you work**: from the Relay view, from selected code, from a file, or from a long task that you wrote in an editor.
- **Preview the route**: see the folder, the agents, the models, the check command, and the task before you approve the job.
- **See where the money goes**: the **Overview** view and **Relay: Show Usage Insights** show the cost, tokens, and results of each model, task, and project, with advice to pay less.
- **Decide in one place**: the **Needs Action** view lists the jobs that need your decision, with the most urgent job first. **Relay: Review Waiting Jobs** records your decision for several jobs together.
- **Read what the worker does**: **Show Worker Activity** opens its messages and tool calls while the job runs.
- **Know the usual cost first**: the plan shows the usual cost and time of your earlier jobs with each model.
- **Watch jobs live**: the **Relay Jobs** view, the status bar, and a notification when a job finishes. Jobs that you start in a terminal show too.
- **Review each change**: select a changed file to open its diff. Select **Open Worktree** to open a Relay worktree in a new window.
- **Control the cost**: set a cost limit for each job, the number of attempts, and a preferred model.
- **Stop a job** at any time.
- **Open the dashboard** in your browser for history, costs, and to record your review decision.

## Before you start

| You need | Details |
|---|---|
| Desktop VS Code on macOS or Linux | VS Code for the web and Windows are not supported. |
| Python 3.10 or later | Relay runs a small Python program. If VS Code cannot find `python3`, set **Relay: Python Path**. |
| At least one agent CLI, installed and signed in | `claude` (Claude Code), `codex` (Codex CLI), or `agy` (Antigravity, for Gemini). Relay uses your own sign-in and your own plan. |
| A trusted workspace | Relay runs programs that can change files. It stays off in Restricted Mode. |
| A local check command | For example `npm test` or `pytest`. Relay runs it after each attempt. Select a command that checks your change. For example, use the test command from your project. You can also skip the check. |

You do not have to install the Relay runner. The extension includes it.

## Install

Search for **Relay** in the Extensions view, or run this command:

```sh
code --install-extension kogolar.relay-agents
```

Then select the **Relay** icon in the Activity Bar.

## Quick start

1. Open a project folder and trust it.
2. In the **Relay Jobs** view, select the **play** button (**Preview and Run Job**).
3. Select the agents that can receive the task. The agents in **Relay: Providers** are selected first.
4. Select the task type. The router uses it to select the model. The type in **Relay: Task Type** is first, so press Enter to keep it.
5. Type the task, for example `Add input validation to the signup form and add tests`.
6. Select the check command. Relay shows the last command that you used in this folder, and the commands that it finds in your project. To type another command, select **Enter a command…**. If you have no useful command, select **Skip check (review the result yourself)**. Relay makes one attempt and shows that you skipped verification. Inspect the diff before you accept the job.
7. Read the plan. To change the task type, attempts, cost limit, model, or effort for this job only, select **Change Options**.
8. Select **Run Job**.
9. When the job finishes, expand it in the **Relay Jobs** view and select each changed file to review its diff.
9. Keep or undo the changes with your usual Git tools. Relay does not commit to your branches. In terminal workflows with `base_from`, Relay makes snapshot commits only under `refs/relay/workflows/`. Relay deletes the refs at the end of the run.

## Four ways to start a job

| Start from | Command | Relay sends to the agent |
|---|---|---|
| The **play** button in the **Relay Jobs** view | **Relay: Preview and Run Job** | The task that you type |
| Selected code (right-click in the editor) | **Relay: Run Job with Selection** | Your instruction, the file path, the line numbers, and the selected code |
| A file (right-click in the Explorer or on an editor tab) | **Relay: Run Job for This File** | Your instruction and the file path |
| An editor that holds the task, for example a new untitled file | **Relay: Run Job from Editor Text** | All the text in that editor |

Use **Run Job from Editor Text** for a long task with steps, file names, and acceptance checks.

## The plan

Before a job runs, Relay shows a plan:

- The folder that the agent works in.
- The agents that you permitted.
- Each planned attempt: agent, model, and reasoning effort. After at least 3 earlier jobs with the same model and effort, it also shows the usual cost and time.
- The check command.
- The start of the task text.

![The plan dialog with the folder, providers, options, model, check command and task](https://raw.githubusercontent.com/kogolar/agent-relay/main/docs/assets/vscode/plan.png)

Live quota checks can change the model when the job starts. Relay always stays inside the agents that you permitted.

## Follow a job

Each job in the **Relay Jobs** view has an icon:

| Icon | Status | Meaning |
|---|---|---|
| Spinning | planned, running, verifying, retry pending | The job is active. |
| Eye | awaiting acceptance | The job is done and the check passed. Review the changes. |
| Check mark | completed | You approved the result in the dashboard. |
| Cross | rejected | You rejected the result in the dashboard. |
| Slash | cancelled | The job was stopped. |
| Warning | quota blocked, rate limited | The agent reached a usage limit. Try again later or permit another agent. |
| Skip | skipped | The workflow step did not start. Check the skip reason. |
| Error | failed, authentication required, budget blocked, timed out | The job stopped with a problem. Open the logs. See [Troubleshooting](#troubleshooting). |

Expand a job to see its attempts and the changed files.

For a step from `parallel`, the job details show the short workflow ID, the exact step ID, the prerequisites, the result sources and the result status. For worktree steps, the details also show `Base from`, `Base commit`, `Input commit` and `Snapshot commit`. The upstream size shows the character count and an estimate of the token count. A step with `recheck_upstream` shows each earlier check, its result, its exit code and its duration. A step that waits for approval (`approve_before`) shows a question icon. Use **Relay: Approve Workflow Step** or **Relay: Reject Workflow Step** in its menu. A rejection needs a one-line reason. The details list the manual checks of the step and of its prerequisites. Relay never runs these checks. A skipped step shows the skip reason and any steps that blocked it. You cannot recover or retry a skipped step. Run the workflow again.

The buttons on a job:

- **Show Job Logs** (output icon): opens the **Relay** output channel with the state changes and the result of each attempt. Lines appear live for an active job. The log does not show the model's own output.
- **Show Job Details**: shows the status, the check result, the model, and the changed files.
- **Cancel Active Job** (stop icon): asks the agent to stop. Check the status to confirm that it stopped.
- **Approve Workflow Step** (check icon) and **Reject Workflow Step**: for a step that waits for approval (question icon). Approve lets the step start. Reject skips it and needs a one-line reason.

![The Relay output channel that follows a running job](https://raw.githubusercontent.com/kogolar/agent-relay/main/docs/assets/vscode/logs.png)

The status bar shows the active jobs, the jobs that need your decision, and the cost of today for the Relay jobs of all projects. Point at it to see your other Claude Code and Codex chats too. A notification shows the result and the cost when a job finishes. To turn it off, clear **Relay: Notify On Finish**.

A file with an **R** mark in the Explorer was changed by a job in the last 24 hours, and the result waits for your review.

## See your usage

![The usage report with the cost, tokens, and results, and advice to pay less. The data is a demo.](https://raw.githubusercontent.com/kogolar/agent-relay/main/docs/assets/vscode/usage.png)

The **Overview** view shows the cost of today and of the last 30 days for Relay jobs and your other Claude Code and Codex chats, a chart, the used quota, and one piece of advice. Relay reads the quota every 3 minutes. This costs no tokens. To change the interval, use **Check automatically** in the full report or the **Quota Check Minutes** setting. Select **Open usage insights** for the full report. There you can filter by time, provider, task, project, and host, open the jobs behind each tip, and export a table as CSV.

The report uses the job records on your computer. It makes no model requests. "≥" before a cost means that the real cost is at least this amount, because some attempts have no known cost. Costs are not the same as your subscription charges.

To get one warning each day when your jobs cost more than an amount, set **Relay: Daily Spend Alert Usd**. To count your Claude Code and Codex chats outside Relay too, turn on **Relay: Daily Spend Alert Includes Chats**.

A job continues when you close VS Code. Open the same folder again to see its current state.

## Review the changes

For a job in your open folder, the agent changes the files directly and commits nothing.

- Select a changed file in the job to open a diff against `HEAD`.
- Select **Open Source Control** on the changes to use the normal Git view.
- To keep a change, commit it. To undo it, discard it in Source Control.

A worktree job appears in the workspace folder that started the run. To start one, select **Change Options**, then **Workspace**, then **New Git worktree**. The worker changes the new folder instead of the original one.

Select a changed file to see a read-only diff against the recorded base. Relay checks that Git lists the folder as a worktree of the same repository. The folder must be under `~/.cache/agy-orchestrator/worktrees/` (or `AGY_ORCHESTRATOR_CACHE_DIR/worktrees/`). Open the original repository root for this action. Select **Open Worktree** to open its folder in a new window. Use it for older records without a base commit, or to inspect binary files.

Select **Apply Worktree Changes** on a successful worktree job to copy the changes into the original repository. Relay asks you to confirm first. Git stops the transfer if there is a conflict. Relay keeps your branch and Git index unchanged. Review the changes in Source Control before you commit them. For `base_from` workflows, transfer only the last worktree in the chain. Relay makes temporary snapshot commits under `refs/relay/workflows/` and deletes the refs after these operations.

Start a job on a clean working tree when you can. Then the diff shows only the agent's changes.

To record your decision, select **Accept Job** or **Reject Job** on a job that needs review. You can also record the decision in the dashboard. These actions save the decision in the job history. They do not change files.

## The dashboard

Run **Relay: Open Dashboard**, or select the dashboard button in the **Relay Jobs** view. The dashboard opens in your browser on your own computer. It shows the job history, attempts, routing decisions, costs, and quota cooldowns. Its **Usage** tab has the same report as **Relay: Show Usage Insights**. It can also show jobs from other folders.

## Settings

Open the settings with **Preferences: Open Settings (UI)** and search for **Relay**. You can change most of them for one job with **Change Options** in the plan.

| Setting | Default | What it does |
|---|---|---|
| **Providers** | Claude, Codex | The agents that are selected first for a new job. |
| **Task Type** | `coding` | The kind of work. The router uses it to select the model. |
| **Max Attempts** | empty | The number of tries: 1, 2, or 3. A failed check starts the next try. Empty uses **Dispatch attempts** from the dashboard settings, or 1. |
| **Failure Output** | empty | Sends a redacted part of the failed check output to the next try. Redaction can miss a secret, so set it to `false` if your check prints private data. Empty uses **Send check output to retries** from the dashboard settings, or on. |
| **Diagnose Failures** | empty | After two failed tries, a different provider looks for the cause. This adds one paid run. It needs **Max Attempts** 3 and two providers. Empty uses **Review repeated failures** from the dashboard settings, or off. |
| **Max Job Cost Usd** | empty | The cost limit for each job, in US dollars. Empty uses **Job cost limit (USD)** from the dashboard settings, or no limit. Only your user settings can set it, so a project cannot remove your limit. |
| **Attempt Timeout Minutes** | runner default | The time limit for each try, in minutes. Empty uses the timeout saved in the dashboard settings, or 120 minutes. |
| **Preferred Model** | empty | The model that the router tries first, for example `claude-sonnet-5-6`. Empty uses the dashboard **Task roles**, or the router choice. A **Pinned dispatch model** in the dashboard settings takes precedence. |
| **Preferred Effort** | empty | The reasoning effort for the preferred model. It applies only when **Preferred Model** is set. |
| **Host Provider** | none | The agent that you use at the same time as Relay, for example Claude Code in VS Code. Relay keeps part of its quota for you. See [Protect the quota of your own agent](#protect-the-quota-of-your-own-agent). Only your user settings can set it. |
| **Host Reserve Percent** | empty | The part of each host quota window that Relay does not use. Empty uses the reserve saved in the dashboard settings, or 20%. Only your user settings can set it. |
| **Allow Unknown Host Quota** | off | Let Relay use the host provider when it cannot read the host's quota. Only your user settings can set it. |
| **Quota Check Minutes** | empty | How often VS Code reads the quota of each provider. `0` checks only when you select **Check quota now**. Empty uses the interval saved in the dashboard, or 3 minutes. Only your user settings can set it. |
| **Notify On Finish** | on | Show a notification when a job finishes. |
| **Show Status Bar** | on | Show the active jobs, the jobs that need your decision, and the cost of today. |
| **Mark Changed Files** | on | Mark files in the Explorer when a job changed them and the result waits for your review. |
| **Daily Spend Alert Usd** | empty | Show one warning each day at this cost. It does not stop jobs. |
| **Daily Spend Alert Includes Chats** | off | Also count your Claude Code and Codex chats outside Relay for the alert. |
| **Python Path** | `python3` | The Python 3.10+ program that runs Relay. |
| **Runner Path** | empty | Leave it empty. Set it only to use a runner from a source checkout. |

## Protect the quota of your own agent

You can use an agent yourself while Relay runs jobs, for example Claude Code in the VS Code side bar. If both use the same account, a Relay job can use the quota that you need. Set **Relay: Host Provider** to that agent to prevent this.

| Host Provider | What Relay does |
|---|---|
| none | The extension sets no host. Relay uses the host saved in the dashboard **Settings**, or the host in the `AGY_ORCHESTRATOR_HOST_PROVIDER` environment variable, if there is one. Without either, Relay uses all permitted agents and keeps no reserve. |
| `codex` | Relay prefers the other agents. It uses Codex only while more than **Host Reserve Percent** of each Codex quota window is left. |
| `claude` | Relay prefers the other agents. Relay uses Claude only while more than **Host Reserve Percent** of each Claude quota window is left. If the Claude quota is unknown, select **Allow Unknown Host Quota**. Then Relay cannot keep the reserve. |
| `gemini` | You also use Gemini in Antigravity. Relay prefers the other agents. In VS Code, Relay sends work to Gemini through `agy` only while more than **Host Reserve Percent** of each Gemini quota window is left. If the Gemini quota is unknown, select **Allow Unknown Host Quota**. When the extension runs in the Antigravity editor, Relay does not use `agy`, because Antigravity runs Gemini itself. |

The extension settings take precedence over the dashboard settings and the environment variable. An empty extension setting sends nothing, so the dashboard setting or the built-in default applies. For every setting, see [Which setting wins](https://github.com/kogolar/agent-relay/blob/main/skills/agent-relay/GUIDE.md#which-setting-wins) in the user guide. The plan shows the host provider and the reserve that the job uses, from all three sources. Relay checks the quota when the job starts, so the plan can show a model that the job then skips.

## Privacy and safety

- Relay sends the task text, and for some commands file paths and selected code, only to the agents that you select. Each agent CLI uses its own sign-in and its own terms.
- The agents work in the open folder and can change any file in it. Use a trusted folder, and review every change before you commit.
- Relay stays off in Restricted Mode and in virtual workspaces.
- Relay keeps job records on your computer in `~/.cache/agy-orchestrator`. The dashboard reads these records locally.

## Troubleshooting

| Message or problem | What to do |
|---|---|
| "Could not start Python" | Install Python 3.10 or later, or set **Relay: Python Path** to its absolute path. |
| A provider is not ready, or the plan fails | Install the CLI for that agent (`claude`, `codex`, or `agy`), and sign in to it in a terminal. |
| "The runner does not know the model …" | Change **Relay: Preferred Model**, or leave it empty. |
| "Usage needs Relay runner 1.18.0 or later." | Clear **Relay: Runner Path**, or set it to a newer runner. |
| "… is not on PATH. No worker started." | Install the program of your check command, or correct its name. The job cost nothing. |
| The quota does not update | Look at **Check automatically** in the usage report. If the report says "The last check got no reading.", sign in to that agent's CLI in a terminal. |
| The job stops with "quota blocked" or "rate limited" | Wait for the limit to reset, or permit another agent for the next job. |
| The job is "failed" after all its attempts | The check command failed on each try. Open the logs and the diffs. Then fix the change, or run a new job with a clearer task or more attempts. |
| The job is "authentication required" | Sign in to that agent's CLI in a terminal, then run the job again. |
| The job is "budget blocked" | The job reached **Relay: Max Job Cost Usd**. Raise the limit, or run a smaller task. |
| The job is "timed out" | The agent or the check command ran too long. Make the task smaller, or check that the check command ends on its own. |
| The Relay view is empty | Trust the workspace. Relay shows only jobs for the open folders. |
| A warning says that a skill install is older | Run `install.sh` again in your Relay checkout. This updates the copy that your terminal uses. |

Errors from the extension also go to the **Relay** output channel.

## Use Relay from the terminal too

The extension and the terminal share the same job records. Jobs that you start in Claude Code, Codex, or Antigravity with the Relay skill show in the **Relay Jobs** view. To install the skill for those tools, see the [Relay repository](https://github.com/kogolar/agent-relay#readme).

## Feedback

Report problems and ideas on [GitHub Issues](https://github.com/kogolar/agent-relay/issues). For how to build and test the extension, see [CONTRIBUTING.md](https://github.com/kogolar/agent-relay/blob/main/CONTRIBUTING.md#vs-code-extension).
