# Model Orchestrator for VS Code

Select **Model Orchestrator** in the Activity Bar to see jobs in the open workspace. Expand a job to see its attempts and changed files. Select a changed file to see its diff against `HEAD`. A status bar item shows the number of active jobs. When a job finishes, a notification shows the result, also for jobs that you started outside VS Code.

## Install

Install the extension from the [VS Code Marketplace](https://marketplace.visualstudio.com/items?itemName=kogolar.model-orchestrator), or run this command:

```sh
code --install-extension kogolar.model-orchestrator
```

## Run locally

Use desktop VS Code on macOS or Linux and Python 3.10 or later. The extension includes the orchestrator runner, so you do not have to install it separately. To run jobs, install and sign in to Claude Code, Codex, Gemini, or more than one of them.

From the repository root, open a development window for a trusted project:

```sh
code --extensionDevelopmentPath="$PWD/vscode-extension" /path/to/project
```

The extension compares the runner that it includes with the runners in the standard Codex, Claude Code, and Antigravity install paths. It uses the newest one. If an installed runner has the same version, the extension uses the installed runner, so that the terminal and the extension run the same files. The **Model Orchestrator** output channel shows the runner that the extension uses. If a skill install for the terminal is older, the extension shows a warning. To update that install, run `install.sh` again. See [the decision record](../docs/adr/0015-bundle-runner-in-extension.md).

To use the runner from a checkout or another location, set **Model Orchestrator: Runner Path** in your VS Code user settings to the absolute path of `skills/model-orchestrator/scripts/orchestrator_job.py`. If VS Code cannot find Python, set **Model Orchestrator: Python Path**. For a custom `AGY_ORCHESTRATOR_CACHE_DIR`, start VS Code with that environment variable so the terminal and the extension use the same job records.

## Run a job

You can start a job in four ways:

| Start from | Command | The task contains |
|---|---|---|
| The play button in the **Orchestrator Jobs** view | **Preview and Run Job** | The text that you type |
| A selection in an editor (right-click) | **Run Job with Selection** | Your instruction, the file path, the line numbers, and the selected text |
| A file in the Explorer or an editor tab (right-click) | **Run Job for This File** | Your instruction and the file path |
| An editor with the task text, for example a new untitled file | **Run Job from Editor Text** | All text in the editor |

Then:

1. Select the providers that you permit to receive the task.
2. Select the local check command. The list shows the last command that you used in this folder, and commands detected from `package.json`, `Makefile`, `pyproject.toml`, `Cargo.toml`, `go.mod`, and `pubspec.yaml`. To enter another command, use a JSON array, such as `["npm", "test"]`.
3. Read the plan. Select **Change Options** to change the task type, the maximum attempts, the cost limit, or the preferred model and effort for this job. Then select **Run Job**. Live quota checks can change the selected model within the permitted providers.
4. To stop the job, select **Cancel** in the progress notification, or the stop button on the job in the Jobs view. Then check the job status to confirm that the runner stopped it.

A job can continue after you close the editor. Reopen the same workspace to see its current state.

## Settings

| Setting | Default | Use |
|---|---|---|
| **Providers** | Claude, Codex | Providers that are selected first for a new job |
| **Task Type** | `coding` | Task type for the router |
| **Max Attempts** | runner default | 1, 2, or 3 worker attempts |
| **Max Job Cost Usd** | no limit | Cost limit for each job. Only your user settings can set it. |
| **Preferred Model**, **Preferred Effort** | router choice | The model that the router tries first |
| **Notify On Finish** | on | A notification when a job finishes |

## Logs and the dashboard

Select the output icon on a job, or **Model Orchestrator: Show Job Logs**, to open the **Model Orchestrator** output channel. It shows the job's state changes and the result of each attempt. For an active job, new lines appear while the job runs. The runner does not stream model output, so the log does not show it. Errors from the extension also go to this channel.

Use **Model Orchestrator: Open Dashboard** to view the local dashboard in your browser. The dashboard can show jobs from other workspaces that use the same cache. It does not open inside VS Code, because the dashboard does not permit other pages to frame it.

## How the view updates

The extension watches the job folder of the cache and refreshes the view when a job record changes. It also polls: every 3 seconds when a job is active and the view is visible, every 10 seconds when a job is active, and every 30 seconds when no job is active. See [the decision record](../docs/adr/0013-vscode-extension-job-updates.md).

## Verify the extension

```sh
npm --prefix vscode-extension run check
npm --prefix vscode-extension test
bash vscode-extension/test/smoke.sh
```

Run these commands from the repository root. Pass the path to the VS Code executable as the first argument to the smoke test if `code` is unavailable. On macOS, this is `"/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code"`. The smoke test checks Restricted Mode, the registered commands, the runner option flags, and the `watch` stream. Then it opens and closes VS Code to check that an active job survives a restart. It uses a temporary profile, a temporary cache, and a local worker stub.

`npm test` also checks that the task types, efforts, and providers in the settings match the runner.

To build a `.vsix` package, run `npm --prefix vscode-extension run package`. This command downloads `@vscode/vsce` with `npx`. Before it packages the extension, it copies the runner from `skills/model-orchestrator/scripts/` to `vscode-extension/bundled-runner/`, without the tests. Git ignores that folder. To check that the package holds only the permitted files, run `npm --prefix vscode-extension run check-package`.

## Release the extension

Increase `version` in `vscode-extension/package.json`, then push a tag with the same version, such as `vscode-v0.3.0`. The **Release VS Code extension** workflow runs all tests and the package check. Then it waits for approval in the `marketplace` environment, and publishes. Set these in the GitHub repository settings first:

- An environment with the name `marketplace` and a required reviewer.
- A `VSCE_PAT` secret in that environment. Use a Marketplace token with two-factor authentication on the publisher account.
