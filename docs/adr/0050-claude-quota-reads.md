# ADR-0050 Read Claude quota with the usage command

- **Date** 2026-12-24
- **Status** Accepted
- **Decider** The user asked for Claude quota reads. Claude chose the design.
- **Related** [ADR-0001](0001-provider-quota-checks.md), [ADR-0017](0017-vscode-extension-host-provider.md), [ADR-0044](0044-usage-report.md)

## Context

Relay had no Claude quota read, so the Claude quota was always unknown. A worker could start with no quota left. With a Claude host, Relay did not use Claude unless the user approved an unknown quota.

`claude -p "/usage" --output-format stream-json --verbose` answers without a model run. In Claude Code 2.1.357 it reported 0 turns and a cost of $0, and it took 1 to 2 seconds. One event has a `usage_report` field with the percentage and the reset time of each limit.

## Decision

1. `read_provider_quota` runs this command for Claude, with a timeout of 15 seconds.
2. Relay uses only the account limits: `session` (5 hours) and `weekly_all`. It ignores a limit with a scope, because that limit applies to one model.
3. The command turns off hooks, MCP servers, tools and the saved session. Without `disableAllHooks`, each read started the hooks of the user.
4. A lean read uses the same setting sources as a lean worker, so both use the same login.
5. A `--bare` run skips the read. It does not use the subscription login.
6. A failed read, a timeout or a different format gives unknown quota. The rules for unknown quota do not change.

## Alternatives rejected

- Call the usage endpoint with the OAuth token from the Keychain. Relay would handle credentials, and the endpoint is not documented.
- Read `rate_limits` from the status line. It is available only after the first model response of a session.
- Parse the text of `/usage`. The structured field has exact reset times and no local time zone.

## Consequences

- Relay skips Claude before a launch when an account window is used up, also if the user has extra usage. This is the same rule as for the other providers: only included quota counts.
- With a Claude host, Relay uses Claude while more than the reserve is left. The user needs `--allow-unknown-host-quota` only when the read fails.
- Each Claude launch takes 1 to 2 seconds longer. A dispatch uses its routing read for the first launch, unless Claude is the host. Then it reads again.
- `usage_report` is not documented. If it changes, Claude quota becomes unknown again, as before this decision.
- To roll back, remove the Claude branch in `read_provider_quota`.
