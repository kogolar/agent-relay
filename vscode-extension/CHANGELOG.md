# Changelog

## 1.21.1

- The extension includes runner 1.23.1.
- The usage report now shows "≥" before a cost when some attempts have no known cost. Before, it showed "+?" after the cost. Point to the cost to see how many attempts have no known cost.

## 1.21.0

- The extension includes runner 1.23.0.
- The new setting **Relay: Daily Spend Alert Includes Chats** also counts your Claude Code and Codex chats outside Relay for the daily spend alert. The warning shows both amounts. The setting is off by default.
- If the cost of the chats is not available, the alert counts only Relay jobs and says so.

## 1.20.0

- The extension includes runner 1.23.0.
- The usage report and the **Overview** view now also show your Claude Code and Codex chats outside Relay. Relay reads the times, models, token counts, session IDs and folders from the local logs of these CLIs. It does not save prompts or answers, and it sends nothing to a server.
- To turn this off, set **Count chats outside Relay** to off in the dashboard settings.
- Each view now says which jobs or chats an amount includes, and that it is a value at API prices.
- The Codex quota windows now have the names "5-hour window" and "weekly window", the same as Claude and Gemini.

## 1.19.0

- The extension includes runner 1.22.0.
- Relay now reads the quota of each provider every 3 minutes while VS Code or the dashboard is open. A check costs no tokens.
- **Check automatically** in the usage report changes the interval or turns the checks off. **Check quota now** always works. The dashboard settings and the new **Relay: Quota Check Minutes** setting have the interval too.
- The quota now shows the used part of each window, not the part that is left. The line on the bar shows how much of the time is gone.

## 1.18.0

- The extension includes runner 1.21.0.
- Relay now reads the Claude quota from Claude Code. The read costs no tokens. It adds 1 to 2 seconds before a Claude launch.
- Relay skips Claude before a launch when the 5-hour or weekly quota is used up.
- With **Host Provider** set to `claude`, Relay uses Claude while more than the reserve is left. You need **Allow Unknown Host Quota** only when Relay cannot read the quota.
- The **Usage** tab shows the Claude quota and its history.

## 1.17.1

- The extension includes runner 1.20.1.
- The cost of a job that resumes a session no longer includes the earlier jobs of that session. The usage report also corrects older jobs, so your totals can become lower.

## 1.17.0

- The extension includes runner 1.20.0.
- **Relay: Failure Output** controls if a retry gets a redacted part of the failed check output. Set it to `false` if your check prints private data.
- **Relay: Diagnose Failures** asks a different provider for the cause after two failed tries. This adds one paid run. It needs three tries and two providers.
- You can change both for one job in **Change Options**. The plan shows if they are on. The dashboard settings have them too.
- The job details show the verdict of the failure review.

## 1.16.0

- The extension includes runner 1.19.0.
- When a workflow step waits for your approval, the dashboard shows the results of the steps before it, next to **Approve step** and **Reject step**.
- Relay saves such a result only when an approval needs it, and only if "Save prompts and answers" is on. If a result is not available, the dashboard gives the reason.

## 1.15.2

- The extension includes runner 1.18.2.
- A Gemini job that stops because of a missing permission now has the status **Waiting for approval**, not **Failed**. The output and the dashboard name the denied tool.
- If Gemini gives an answer although a tool was denied, the job succeeds and the output has a warning.

## 1.15.1

- The extension includes runner 1.18.1.
- A retry gets a part of the failed check output. Relay now removes passwords and keys from more formats in that text, such as XML elements, URL parameters, `curl -u` logins, and YAML blocks.
- File paths and the messages after test names now stay in that text, because the worker needs them to correct the failure.

## 1.15.0

- The extension includes runner 1.18.0. The new views need this version.
- The new **Overview** view shows the cost of today and of the last 30 days, a chart, the last known quota, and one piece of advice.
- **Relay: Show Usage Insights** opens the full usage report: cost, tokens, and results by model, task, project, host, and hour. You can filter it, open the jobs behind each number, and export a table as CSV. The dashboard has the same report in its **Usage** tab.
- The new **Needs Action** view lists the jobs that need your decision, with the most urgent job first. The Activity Bar icon shows their number.
- **Relay: Review Waiting Jobs** accepts or rejects several finished jobs together.
- **Show Worker Activity** opens the messages and tool calls of a worker. The text updates while the job runs.
- Job rows, the status bar, and notifications show the cost. The plan shows the usual cost and time of your earlier jobs.
- Files that a job changed get an **R** mark in the Explorer until you review the result.
- **Relay: Daily Spend Alert Usd** shows one warning each day at the amount that you set.
- Cost estimates for Codex and Gemini now use the lower price for cached input. Earlier estimates were much too high.
- Relay checks that the program of your check exists before a worker starts, so a wrong command costs nothing.
- An error message now shows the reason that the runner gives.

## 1.14.0

- The extension includes runner 1.17.0.
- A damaged job record no longer stops the job list or the dashboard. The dashboard shows the file name of each record that it skips.
- In the terminal, `worktrees list` and `worktrees remove` clean up the worktrees of finished jobs.
- In the terminal, `parallel --resume-from <workflow_id>` runs only the failed and skipped steps of a workflow again. This works for workflows that you start with runner 1.17.0 or later.
- Two jobs can no longer use the same Relay worktree at the same time, even if one only reads.

## 1.13.0

- The extension includes runner 1.16.0.
- The **Relay Jobs** view puts the jobs of one chat under an **Orchestrator** row. The orchestrator is your chat in Claude Code, Codex or Antigravity. Only new jobs have this link.
- A button on the **Orchestrator** row opens the latest activity of the chat in the dashboard. The dashboard reads it from the session file of the host and does not save a copy.
- Planner jobs now have the name "planner" in place of "run". `run` and `resume` accept `--role planner`.
- The dashboard now shows the work trace of Gemini (Antigravity) jobs.

## 1.12.0

- The extension includes runner 1.15.0.
- Claude Opus 5.6 and Claude Sonnet 5.6 are available. They replace the 5.5 models in all default routes. You can still select Opus 5.5 and Sonnet 5.5 by name.
- The cost estimate for Claude Opus 5.5 now uses the correct price. The earlier estimate was two times too high.

## 1.11.1

- The extension includes runner 1.14.1.
- The user guide in the dashboard has a new part, "Plan a critical or hard job first". It shows how to get a read-only plan and give it to the coder. The runner works as before.

## 1.11.0

- The extension includes runner 1.14.0.
- A retry gets a redacted part of the failed check output. This is on by default. To turn it off, use `--no-failure-output` on the command line, or `"failure_output": false` in the jobs object.
- On the command line, `--diagnose-failures` asks a different provider for the cause before the third attempt. In the jobs object, use `"diagnose_failures": true`. It is off by default.

## 1.10.0

- The extension includes runner 1.13.0.
- A workflow step can retry after an earlier step's check fails when `recheck_upstream` is on.
- A step whose result other steps read (`results_from` source) can retry.
- Set `retry_escalation` in the jobs object to opt in to model escalation for retries.

## 1.9.0

- The extension includes runner 1.12.0.
- Workflow steps can use `protected_paths` and `allowed_paths` to enforce the scope of Git changes before verification.
- Claude plan-mode steps qualify as read-only in workflow gates.
- Retry records preserve the final attempt's state and earlier worker metrics.
- CLI help and the guide explain worker and check timeout limits.

## 1.8.0

- The extension includes runner 1.11.0.
- Start a worktree job, inspect its changed files in read-only diffs, and apply the changes to the original repository.
- Accept or reject finished jobs from the Jobs view.
- Select **Skip check** for a single unverified attempt that waits for your review.
- See workflow admission budgets and timeout limits in job details.
- Windows can run the Python routing and preflight commands. Worker execution still requires macOS or Linux.

## 1.7.0

- The extension includes runner 1.10.0.
- A workflow step in `max_attempts` can try again after its check fails. The job details show **Retry pending** between the attempts and list each attempt.

## 1.6.0

- The extension includes runner 1.9.0.
- A workflow step that waits for approval (`approve_before`) shows a question icon. **Relay: Approve Workflow Step** and **Relay: Reject Workflow Step** record your decision. A rejection needs a one-line reason.
- The job details list the manual checks of a step (`manual_checks`). Relay never runs them.
- The job details list each earlier check of a `recheck_upstream` step, with its result, exit code and duration.
- The details ignore negative upstream sizes, and the details placeholder says when a job has no changed files.

## 1.5.0

- The extension includes runner 1.7.0.
- Runner 1.7.0 warns about workflow steps that change files, have later steps, and have no check. Strict mode stops such a workflow before it starts. The dashboard setting **Require checks between steps** turns it on.
- A jobs object with `"recheck_upstream": true` runs the checks of the earlier `base_from` steps again after each step's own check.
- A step without a worktree can have `verify`.
- The runner ignores saved settings that it does not know and prints a warning. Runner 1.6.0 and older stop with "Local settings are invalid" when the cache has the new setting.
- **Save prompts and answers** is now in the Execution group of the dashboard settings.

## 1.4.1

- Publish releases with Marketplace Trusted Publishing.
- The extension includes runner 1.6.0.

## 1.4.0

- The dashboard job details show the worker's **Answer**, the **Prompt** and the **Changed files**.
- The **Work trace** section shows the model's messages and tool calls from the Claude or Codex session. It loads when you open it. The providers hide reasoning text, so the trace shows only the number of hidden steps.
- The **Handoff packet** section shows the prompt, the diff and the suggested fallbacks of a handoff.
- The dashboard setting **Save prompts and answers** turns off saving. The prompt and answer are saved in a separate file, never in the job record.
- The extension includes runner 1.6.0.

## 1.3.1

- When a job starts, Relay asks for the task type after the providers. The **Task Type** setting is first, so Enter keeps it. Esc stops the job.
- The dashboard offers **Recover** and **Retry** for rejected jobs.
- The extension includes runner 1.5.1.

## 1.3.0

- The dashboard has a **Guide** tab with the full Relay user guide. The extension package includes the guide.
- The descriptions of **Max Attempts**, **Max Job Cost Usd** and **Preferred Model** now say that an empty value uses the dashboard settings.
- The extension includes runner 1.5.0.

## 1.2.0

- The Jobs view shows worktree steps under the workspace folder that started them.
- Job details, tooltips and logs show `Base from`, `Base commit`, `Input commit` and `Snapshot commit` for worktree workflow steps.
- Add **Open Worktree** for changed files in a Relay worktree. Relay checks that Git lists the worktree under the Relay cache for the same repository and opens the worktree root in a new window. It does not open diffs outside the current workspace.
- The extension includes runner 1.4.0.

## 1.1.0

- The Jobs view shows workflow IDs, exact step IDs, prerequisites, result status, upstream size and skip reasons.
- A skipped step has its own icon. Run the workflow again to run a skipped step.
- The extension includes runner 1.3.0.
- The extension also includes the 1.0.3 changes below.

## 1.0.3

- Add the **Attempt Timeout Minutes** setting and an **Attempt timeout** item in the job options. Empty keeps the timeout saved in the dashboard settings, or the runner default.
- The runner now gives each try 120 minutes by default, not 15 minutes. A plan of several tasks needs more time.
- This includes runner 1.2.1.

## 1.0.2

- With **Host Provider** set to `gemini`, Relay now sends work to Gemini through `agy` in VS Code. It uses Gemini only while more than **Host Reserve Percent** of each Gemini quota window is left. In the Antigravity editor, Relay still does not use `agy`.
- This needs runner 1.2.0, which the extension includes.

## 1.0.1

- Add the **Host Provider**, **Host Reserve Percent** and **Allow Unknown Host Quota** settings. Set the agent that you use at the same time as Relay, and Relay keeps part of its quota for you.
- The plan shows the host provider and the reserve that the job uses. This includes a host saved in the dashboard settings or set in `AGY_ORCHESTRATOR_HOST_PROVIDER`.
- An empty **Host Reserve Percent** keeps the reserve saved in the dashboard settings, or 20%.

## 1.0.0

- Rename the extension to **Relay** with the new ID `kogolar.relay-agents`. Commands, the view and settings now use the `agentRelay` prefix. Settings under `modelOrchestrator` do not carry over: set them again.
- Include the orchestrator runner in the extension. You do not have to install it separately, and an extension update also updates the runner.
- Use the newest runner from the skill installs and the included runner. The **Runner Path** setting still wins. The output channel shows the runner that the extension uses.
- Show a warning when a skill install for the terminal is older than the runner that the extension uses.

## 0.2.1

- Update the Marketplace name, description, keywords, and category so that the extension is easier to find. No change in behavior.

## 0.2.0

- Show job logs: state changes and attempt results in the **Relay** output channel, live for active jobs.
- Expand a job in the Jobs view to see its attempts and changed files. Each status has its own icon.
- Open a changed file as a diff against `HEAD`. Deleted and renamed files are supported.
- Remember the last check command for each folder, and suggest check commands from the project files.
- Start a job from a selection, a file, or the text of an editor.
- Show the number of active jobs in the status bar, and a notification when a job finishes.
- Add Gemini as a provider, and settings for the task type, max attempts, cost limit, and preferred model and effort. You can change them for each job before it runs.
- Refresh the view when job records change. Poll less often when no job is active.
- Cancel a new job from its progress notification.

## 0.1.1

- Put the Jobs view in the Activity Bar.

## 0.1.0

- First version: preview, run, monitor, and cancel local orchestrator jobs.
