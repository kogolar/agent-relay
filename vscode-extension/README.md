# Model Orchestrator for VS Code

Select **Model Orchestrator** in the Activity Bar to see jobs in the open workspace. Select a job to see its test result and open a changed file. Use **Cancel Active Job** to request cancellation. Check the job status to confirm that the runner stopped it.

## Run locally

Use desktop VS Code on macOS or Linux, Python 3.10 or later, and a local install of the orchestrator. To run jobs, install and sign in to Claude Code, Codex, or both.

From the repository root, open a development window for a trusted project:

```sh
code --extensionDevelopmentPath="$PWD/vscode-extension" /path/to/project
```

The extension searches the standard Codex, Claude Code, and Antigravity install paths in that order. To use the runner from a checkout or another location, set **Model Orchestrator: Runner Path** in your VS Code user settings to the absolute path of `skills/model-orchestrator/scripts/orchestrator_job.py`. If VS Code cannot find Python, set **Model Orchestrator: Python Path**. For a custom `AGY_ORCHESTRATOR_CACHE_DIR`, start VS Code with that environment variable so the terminal and the extension use the same job records.

## Run a job

1. Select the play button in the **Orchestrator Jobs** view, or select **Model Orchestrator: Preview and Run Job** from the Command Palette.
2. Select a workspace folder and the providers you permit to receive the task.
3. Enter a coding task and a local check as a JSON array, such as `["npm", "test"]`.
4. Read the plan and select **Run Job**. Live quota checks can change the selected model within the permitted providers.
5. Check the **Orchestrator Jobs** view for progress. A job can continue after you close the editor. Reopen the same workspace to see its current state.

Use **Model Orchestrator: Open Dashboard** to view the existing local dashboard in your browser. The dashboard can show jobs from other workspaces that use the same cache.

## Verify the extension

```sh
npm --prefix vscode-extension run check
npm --prefix vscode-extension test
bash vscode-extension/test/smoke.sh
```

Run these commands from the repository root. Pass the path to the VS Code executable as the first argument to the smoke test if `code` is unavailable. The smoke test checks Restricted Mode, then opens and closes VS Code to check that an active job survives a restart. It uses a temporary profile, a temporary cache, and a local worker stub.
