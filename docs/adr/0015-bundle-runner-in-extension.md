# ADR-0015 VS Code extension: bundle the runner, and keep the cache compatible

- **Date** 2026-12-16
- **Status** Accepted
- **Decider** User

This ADR extends [ADR-0012](0012-vscode-cli-integration.md). The extension still runs the Python CLI.

## Context

Before this decision, the extension had no runner of its own. A user had to install the runner with `install.sh` as a separate step. An extension update did not update the runner. A copied skill install stayed at its old version until the user ran `install.sh` again.

If the extension holds its own runner, two runner versions can run on one machine: the skill install for the terminal and the bundled runner for the extension. Both use one cache, `~/.cache/agy-orchestrator`. The job records, the lock files, `cooldowns.json`, and `handoffs/` are in this cache. If two versions used different lock paths, two workers could change one workspace at the same time.

## Decision

1. The extension package holds a copy of the runner in `bundled-runner/`. `scripts/bundle-runner.js` makes the copy at build time (`vscode:prepublish`). Git ignores the copy. The copy leaves out `test_*.py` and `__pycache__`.
2. The runner reports its version: `orchestrator_job.py --version` prints `{"runner": ..., "cache_format": ...}`. `RUNNER_VERSION` in `runtime_state.py` must match `plugin.json`. A test checks this.
3. The extension selects the runner in this order:
   - The **Runner Path** setting, if it is set. It always wins.
   - Otherwise, the newest of the skill installs and the bundled runner. On a tie, the installed runner wins, so the terminal and the extension use the same files. A runner without `--version` (before 1.1.0) counts as older than all others.
   The extension writes the selected runner to the output channel. It shows a warning once for each skill install that is older.
4. Each new job record holds `runner_version` and `runner_path`. The record format stays `"version": 1`, because the fields are optional.
5. The cache has a format number, `CACHE_FORMAT` in `runtime_state.py`, which is stored in `<cache>/format.json`. A runner stops with an "Update the orchestrator" error if the cache format is newer than the format that it supports. `test_cache_contract.py` freezes every cache path and lock path. A change to one of them must also increase `CACHE_FORMAT`.
6. CI builds the extension package from a `vscode-v<version>` tag. `scripts/check-package.js` fails the release if the package holds other files than the permitted list. (Amended 2026-12-16: CI builds the package for manual upload. Amended 2026-12-18: CI publishes the package with Marketplace Trusted Publishing. The package job uses OIDC to get a temporary publishing credential. The `marketplace` environment and the `VSCE_PAT` secret are not needed.)

## Alternatives rejected

- **Commit a copy of the runner into `vscode-extension/`**: The two copies drift apart.
- **Always use the bundled runner first**: A user who updates the skill with `git pull` gets a newer terminal runner than the extension runner. Then the user sees different behavior in the two places.
- **Use the bundled runner only when no skill is installed**: An old skill install hides the new bundled runner. This was the problem that we had to solve.
- **Copy the bundled runner to global storage, one folder for each version**: This was planned to protect a running dashboard when VS Code deletes the old extension folder after an update. It is not necessary. The extension stops the dashboard that it started when the extension deactivates, before the old folder is deleted. A dispatched job imports all of its modules when it starts. Only the dashboard imports a module later (`dashboard_commands`) or starts `orchestrator_job.py` by its path. So a running job does not need its files after it starts.
- **Let the extension update the skill installs**: The extension would then write outside its own folder. This can be added later as a command that runs only with user consent.

## Why

One extension install gives a working runner. An update gives a new runner. An old skill install cannot hide a new bundled runner. The cache format and the frozen path test stop two runner versions from silently using different locks.

## Consequences

- Runners before 1.1.0 do not read `format.json`. They stay safe only if no cache path or lock path changes. The contract test makes such a change visible. Do not increase `CACHE_FORMAT` until most installs have version 1.1.0 or later.
- To change the cache layout, increase `CACHE_FORMAT`, update `test_cache_contract.py`, and write a migration for the older format, if one is necessary.
- A release publishes the `.vsix` artifact automatically after verification. The Marketplace must have a Trusted Publishing policy for the release workflow.
- Python 3.10 or later is still necessary. The extension does not bundle Python.
