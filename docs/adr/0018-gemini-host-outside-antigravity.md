# ADR-0018 Gemini host outside Antigravity

- **Date** 2026-12-16
- **Status** Accepted
- **Decider** The user asked that a VS Code user with a Gemini host can get Gemini work through `agy`.

This ADR extends [ADR-0001](0001-provider-quota-checks.md) and [ADR-0017](0017-vscode-extension-host-provider.md).

## Context

Before this decision, a `gemini` host always blocked `agy` workers (`require_cli_worker`). The runner supposed that a Gemini host means "the caller is inside Antigravity", where Gemini delegation is native. The runner cannot tell this from the process.

A VS Code user can also use Gemini in Antigravity on the same account. For that user, the block removed Gemini from all Relay jobs. The runner can already read the `agy` quota (`agy usage --json`, 5-hour and weekly windows), keep the host reserve, and permit one shared worker at a time.

## Decision

1. `HostReserve` gets the field `outside_antigravity` (default `False`). With a `gemini` host, `require_cli_worker` blocks `agy` only when this field is `False`.
2. `--outside-antigravity`, which `route` already had, is also on every command that takes `--host-provider`, and on `recover` and `retry`. `route --host-provider gemini --outside-antigravity` is no longer an error.
3. The job record saves `host_outside_antigravity`. On resume, retry and handoff, the stricter value wins: a job that started without the flag never starts `agy` later. A record without the field counts as `False`.
4. The extension sends `--outside-antigravity` when `vscode.env.appName` does not contain "Antigravity" and the runner is 1.2.0 or newer. It sends the flag also without **Host Provider**, because a host can come from the dashboard settings or the environment.
5. The runner version goes to 1.2.0. Older runners reject the flag, and on a version tie the installed runner wins over the bundled runner (ADR-0015).

## Alternatives rejected

- **Remove the block**: The Antigravity agent could then start `agy` in the session that it supervises. The block stays the default, and the rules in `rules/AGENTS.md` still apply.
- **A new user setting in the extension**: The editor already knows where it runs. A setting can be wrong when the user opens the same profile in Antigravity.
- **Send the flag only with a `gemini` host from the extension**: A host from the dashboard settings or the environment then still blocked Gemini.

## Why

The quota protection for the shared pool already exists and has tests. Only the signal "the caller is not inside Antigravity" was missing. ADR-0017 rejected host detection from `vscode.env.appName`. This decision detects the editor, not the host, so a wrong guess cannot remove a provider: it can only permit or block `agy` under the same reserve.

## Consequences

- If the Antigravity editor reports a name without "Antigravity", the extension can start `agy` there. The reserve still protects the quota.
- When the `agy` quota read fails, the quota is unknown. Then Relay skips Gemini unless the user selects **Allow Unknown Host Quota**.
- A caller in the terminal must pass the flag explicitly. Without it, the old block applies.
