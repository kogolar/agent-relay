# ADR-0017 VS Code extension: host provider settings

- **Date** 2026-12-16
- **Status** Accepted
- **Decider** Claude. The user asked for host provider support in the extension.

This ADR extends [ADR-0012](0012-vscode-cli-integration.md) and [ADR-0014](0014-vscode-extension-excluded-options.md).

## Context

In the terminal, the supervising CLI passes `--host-provider`, and the runner keeps a part of the host's quota (default 20%). Before this decision, the extension sent no host flags. A user who runs Claude Code or Codex in VS Code next to Relay could lose the quota of that session to a Relay job.

The runner already has the flags `--host-provider`, `--host-reserve-percent` and `--allow-unknown-host-quota`. It also reads a host and a reserve from the settings that the dashboard saves (`settings.json` in the cache), and from `AGY_ORCHESTRATOR_HOST_PROVIDER`. A flag takes precedence over a saved setting.

## Decision

1. The extension has three settings: **Host Provider** (empty, `claude`, `codex`, `gemini`), **Host Reserve Percent** (empty or 0 to 100) and **Allow Unknown Host Quota** (off by default). The extension passes them to the existing runner flags. The runner does not change.
2. All three settings have `application` scope. Only the user settings can set them, so a workspace cannot remove or lower the reserve. This is the same rule as **Max Job Cost Usd**.
3. The extension sends a flag only for a value that the user set. An empty **Host Provider** sends no host flags. An empty **Host Reserve Percent** sends no reserve flag. Then the runner applies the saved dashboard settings, the environment variable, or its default.
4. The plan dialog shows the host and the reserve from the runner's plan result (`host_provider`, `host_reserve_percent`), not from the extension settings. The plan result does not report the unknown-quota override, so the extension adds it only when its own setting is on.
5. The extension does not detect the host.

## Alternatives rejected

- **Detect the host from the installed extensions or from `vscode.env.appName`**: An installed Claude Code or Codex extension does not prove that the user works with it on the same account. A wrong guess removes a provider from all jobs (for Claude, with an unknown quota, completely). An explicit setting has no wrong guess.
- **Always send a reserve of 20%**: This replaced a reserve that the user saved in the dashboard. The first version of this change did this, and 1.0.1 removed it.
- **Show the host in the plan from the extension settings**: The plan then said "none" while a host saved in the dashboard was active.
- **Workspace scope for the settings**: A cloned repository could then turn off the user's quota protection.

## Why

The runner already has the protection and its tests. The extension only gives it a user setting, so the terminal and the extension keep one quota policy.

## Consequences

- (Amended 2026-12-24: [ADR-0050](0050-claude-quota-reads.md) adds a Claude quota read.) With **Host Provider** set to `claude`, Relay does not use Claude, because Claude Code does not report its quota. The user must turn on **Allow Unknown Host Quota** to share it.
- The plan does not read quotas. The plan can show the host's model, and the job then skips that model when it starts.
- Host detection needs its own design, if it is wanted later.
