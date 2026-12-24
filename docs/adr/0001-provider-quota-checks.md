# ADR-0001 Check provider quota before launch

- **Date** 2026-12-14
- **Status** Accepted
- **Decider** Codex

## Context

The router can select an exhausted provider before its first failure records a cooldown. Each provider controls its own quota windows. A task may also use quota from another session on the same account.

## Decision

Use the Codex app-server account quota request and the Antigravity CLI quota command. Skip a provider when a supported read reports exhausted included quota. Keep the existing route order when quota is unknown. Use the routing snapshot for the first dispatch launch. Read again before a retry. Keep the existing response to limits hit during a task.

## Alternatives considered

- Estimate remaining quota from local worker metrics. Local metrics miss usage from other sessions and cannot represent provider quota windows reliably.
- Require known quota for all providers. (Amended 2026-12-24: [ADR-0050](0050-claude-quota-reads.md) adds a Claude quota read.) Claude Code exposes its status line quota after the first model response, so this policy would prevent Claude routing without a live task.
- Use undocumented service endpoints. These endpoints require separate credential handling and can change without notice.

## Consequences

- The CLI reports live quota where the provider supports it. A quota read sends no task prompt.
- Quota reads time out after five seconds for Codex or 15 seconds for Antigravity. Route planning reuses a read across candidate lists in the same dispatch.
- Quota is a snapshot. Concurrent tasks can use the same remaining quota before the next check.
- The change adds no persistent state. Reverting the code restores cooldown-only routing.
