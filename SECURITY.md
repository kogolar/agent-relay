# Security Policy

## Security Boundaries

`model-orchestrator` executes local developer CLIs (`claude` and `codex`) on your machine. It enforces the following guardrails by default:

- **Secrets protection**: Default guardrails instruct workers never to read, print, log, or commit secret files (`.env*` except `.env.example`, `.env.ai`, `.env.local`; private keys; service-account JSON; API tokens).
- **Least-privilege defaults**:
  - Claude runs with `--permission-mode auto` (or scoped `acceptEdits` / `--restricted`), never `bypassPermissions` by default.
  - Codex runs inside `--sandbox workspace-write` with `--approve-for-me` (or `--sandbox read-only`), never `--dangerously-bypass-approvals-and-sandbox` by default.
- **No silent destructive git or deploy actions**: Default guardrails block force-push, hard reset, branch deletion, and outward deploys unless explicitly authorized in the prompt.
- **Local runtime state only**: Cooldown timestamps and mid-task Handoff Packets are stored under `~/.cache/agy-orchestrator/` (outside project git repositories). Note that Handoff Packets include bounded `git diff` snippets from your working tree, so delete old handoff files in `~/.cache/agy-orchestrator/handoffs/` if you work on sensitive repos.

## Reporting a Vulnerability

If you discover a security issue (such as command injection, unintended privilege escalation, or credential leakage in logs/handoff packets), please open a private security advisory on GitHub rather than a public issue, and include reproduction steps.
