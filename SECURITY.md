# Security Policy

## Security Boundaries

`agent-relay` executes local developer CLIs (`claude` and `codex`) on your machine. It enforces the following guardrails by default:

- **Secrets protection**: Default guardrails instruct workers never to read, print, log, or commit secret files (`.env*` except `.env.example`, `.env.ai`, `.env.local`; private keys; service-account JSON; API tokens).
- **Least-privilege defaults**:
  - Claude runs with `--permission-mode auto` (or scoped `acceptEdits` / `--restricted`), never `bypassPermissions` by default.
  - Codex runs inside `--sandbox workspace-write` with `--approve-for-me` (or `--sandbox read-only`), never `--dangerously-bypass-approvals-and-sandbox` by default.
- **No silent destructive git or deploy actions**: Default guardrails block force-push, hard reset, branch deletion, and outward deploys unless explicitly authorized in the prompt.
- **Verifier permissions**: Verification commands (`--verify-json` and `verify` in `parallel`) run directly without a shell and with your local user permissions. In a workflow, a producer can edit files that its verifier runs, such as tests. Use a verifier you trust.
- **Workflow snapshots and secret paths**. In `parallel`, the runner uses a temporary Git index for each `base_from` snapshot. It leaves out ignored files. Before `git add`, it checks tracked and untracked paths. It ignores case for all patterns and exceptions. If a path matches a secret file pattern, the runner rejects the whole snapshot. It skips each consumer of that snapshot with the reason `snapshot_rejected`.
  - The patterns are `.env*`, `*.pem`, `*.p12`, `*.keystore`, `id_rsa*`, `id_ed25519*`, and `serviceAccount*.json`.
  - The runner allows `.env.example`, `.env.ai`, and `.env.local`.
  - The runner also rejects snapshots with unresolved index conflicts, a moved `HEAD`, or submodule changes. It rejects symbolic links that lead outside the worktree.
- **Snapshot refs and object retention**: During a `parallel` run with `base_from`, the runner points temporary refs under `refs/relay/workflows/<workflow_id>/<job_id>` at the snapshot commits. It deletes the refs under its `workflow_id` at the end of the run, even after an error. A worktree's detached `HEAD` keeps its commit reachable while the worktree exists. Snapshot objects stay in the repository's Git object store until Git removes unreachable objects. If an interrupted process leaves refs under `refs/relay/workflows/`, delete those refs before you prune Git objects.
- **Local runtime state only**: Cooldown timestamps and mid-task Handoff Packets are stored under `~/.cache/agy-orchestrator/` (outside project git repositories). Note that Handoff Packets include bounded `git diff` snippets from your working tree, so delete old handoff files in `~/.cache/agy-orchestrator/handoffs/` if you work on sensitive repos.

## Reporting a Vulnerability

If you discover a security issue (such as command injection, unintended privilege escalation, or credential leakage in logs/handoff packets), please open a private security advisory on GitHub rather than a public issue, and include reproduction steps.
