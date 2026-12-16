# Contributing to Relay

Contributions are welcome! This project stays intentionally small, readable, and dependency-free.

## Design Principles

1. **Python stdlib only**: `orchestrator_job.py` must run with zero external `pip` packages on Python 3.10+.
2. **No `low` reasoning**: Keep the reasoning floor at `medium` across all providers.
3. **Token lean by default**: Never preload global MCP servers, plugins, or skills into worker runs without an explicit opt-in (`--full-context` or `--skill <name>`).
4. **Native Gemini in Antigravity**: Keep Gemini routed natively inside Antigravity rather than spawning a separate `gemini` CLI subprocess.
5. **Exact model identifiers**: Name explicit model versions (for example `claude-sonnet-5-5`, `gpt-6.2-sol`, `gemini-4-neon`) instead of ambiguous family aliases.

## Local Setup

```bash
git clone https://github.com/kogolar/agent-relay.git
cd agent-relay

# Optional: symlink into Antigravity so edits take effect immediately
./install.sh --symlink
```

## Running Tests

```bash
python3 -m unittest discover -s skills/agent-relay/scripts -p 'test_*.py' -v
```

Also verify CLI smoke checks before opening a PR:

```bash
python3 skills/agent-relay/scripts/orchestrator_job.py --help
python3 skills/agent-relay/scripts/orchestrator_job.py route --task-type coding
```

## VS Code extension

The user guide for the extension is [vscode-extension/README.md](vscode-extension/README.md). The Marketplace shows that file, so keep developer notes here.

### Run it from a checkout

From the repository root, open a development window for a trusted project:

```sh
code --extensionDevelopmentPath="$PWD/vscode-extension" /path/to/project
```

The extension compares the runner that it includes with the runners in the standard Codex, Claude Code, and Antigravity install paths. It uses the newest one. If an installed runner has the same version, the extension uses the installed runner, so that the terminal and the extension run the same files. The **Relay** output channel shows the runner that the extension uses. See [ADR-0015](docs/adr/0015-bundle-runner-in-extension.md).

To use the runner from this checkout, set **Relay: Runner Path** in your VS Code user settings to the absolute path of `skills/agent-relay/scripts/orchestrator_job.py`. For a custom `AGY_ORCHESTRATOR_CACHE_DIR`, start VS Code with that environment variable, so that the terminal and the extension use the same job records.

The extension watches the job folder of the cache and refreshes the view when a job record changes. It also polls: every 3 seconds when a job is active and the view is visible, every 10 seconds when a job is active, and every 30 seconds when no job is active. See [ADR-0013](docs/adr/0013-vscode-extension-job-updates.md).

### Test it

```sh
npm --prefix vscode-extension run check
npm --prefix vscode-extension test
bash vscode-extension/test/smoke.sh
```

Run these commands from the repository root. If `code` is not on your PATH, pass the path to the VS Code executable as the first argument to the smoke test. On macOS, this is `"/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code"`. The smoke test checks Restricted Mode, the registered commands, the runner option flags, and the `watch` stream. Then it opens and closes VS Code to check that an active job survives a restart. It uses a temporary profile, a temporary cache, and a local worker stub.

`npm test` also checks that the task types, efforts, and providers in the settings match the runner.

### Package it

Run `npm --prefix vscode-extension run package` to build a `.vsix` file. This command downloads `@vscode/vsce` with `npx`. Before it packages the extension, it copies the runner from `skills/agent-relay/scripts/` to `vscode-extension/bundled-runner/`, without the tests. Git ignores that folder. To check that the package holds only the permitted files, run `npm --prefix vscode-extension run check-package`.

### Release it

Increase `version` in `vscode-extension/package.json`, then push a tag with the same version, such as `vscode-v0.3.0`. The **Release VS Code extension** workflow runs all tests and the package check. Then it waits for approval in the `marketplace` environment, and publishes. Set these in the GitHub repository settings first:

- An environment with the name `marketplace` and a required reviewer.
- A `VSCE_PAT` secret in that environment. Use a Marketplace token with two-factor authentication on the publisher account.

## Adding or Updating Models

1. Update `skills/agent-relay/scripts/models.json`: the model catalog, default models, task routes, effort limits and the premium, small and extreme tiers. `routing.py` reads it; it holds no model names. `test_routing_data.py` checks that every named model is in the catalog under the right provider.
2. Keep `rules/AGENTS.md`, `agents/model-worker.md`, `skills/agent-relay/SKILL.md`, and `README.md` in sync.
3. Add or update unit tests in `skills/agent-relay/scripts/test_orchestrator_job.py`.
4. Never commit personal paths, local cache files, API keys, or secrets.
