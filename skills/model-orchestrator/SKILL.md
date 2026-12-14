---
name: model-orchestrator
description: >-
  Orchestrate multi-model coding and engineering tasks across native Antigravity
  Gemini 4 (Neon, Carbon, Hydrogen), Claude CLI (Haiku 5.5, Sonnet 5.5, Opus 5.5,
  Fable 5.2), and Codex CLI (GPT-6 Luna, GPT-6.1 Terra, GPT-6.2 Sol, GPT-6.3
  Astra). Use for model routing, single or parallel worktree jobs, warm session
  resumes, on-demand shared skill injection, provider cooldowns, and mid-task
  rate-limit handoff packets.
---

# Model Orchestrator

Coordinate **Gemini 4** (native inside Antigravity, or via `agy` when orchestrating outside Antigravity), **Claude CLI**, and **Codex CLI** with one runner, strict reasoning rules (no `low`), lean token defaults, on-demand shared skill injection, and mid-task limit recovery.

Runner script (Python stdlib only — works inside Antigravity, Claude Code, Codex CLI, or any terminal):

```bash
RUNNER=~/.gemini/config/plugins/model-orchestrator/skills/model-orchestrator/scripts/orchestrator_job.py
```

## Inside Antigravity vs. Backup Orchestrator Mode (Outside Antigravity)

- **Inside Antigravity**: Gemini 4 (`Gemini 4 Neon`, `Gemini 4 Carbon`, `Gemini 4 Hydrogen`) runs natively. Never spawn `agy` or `gemini` CLI from inside Antigravity.
- **Outside Antigravity (Claude Code, Codex CLI, or terminal)**:
  - Check available backends with `python3 "$RUNNER" preflight` and route with `python3 "$RUNNER" route --outside-antigravity --task-type <type>`.
  - Use `--provider gemini --gemini-backend agy`. The standalone Gemini CLI cannot enforce reasoning effort. Skip Gemini when agy is unavailable or on cooldown.
  - **No nested recursion**: `orchestrator_job.py` sets `AGY_ORCHESTRATOR_WORKER=1` on child runs. If you are executing as a delegated worker, finish the task directly and do not invoke `orchestrator_job.py` recursively.

## Verified execution

Use `dispatch` outside Antigravity with a trusted local verification command. Include only authorized providers. Inside Antigravity, allow only Claude and Codex for CLI jobs. Use native Gemini for local orchestration.

```bash
python3 "$RUNNER" dispatch --task-type coding --allow-provider claude --allow-provider codex \
  --verify-json '["python3","-m","unittest","discover"]' --prompt "Fix the failing tests" --dry-run
```

Remove `--dry-run` only after checking the plan. The verifier runs with local user permissions. Exit code 1 permits another attempt. All other failures stop execution. Cap retries with `--max-attempts` (1 to 3). Pin one model with `--model` and `--effort` for comparisons. Use `--record-metrics` and `metrics` for optional local measurements.

Supply the author provider for a review. A review must use a different provider. A complex scan uses the coding tier. Extreme tasks use the extreme debugging chain. Use this tier only for an extreme problem or after an unsuccessful high-effort attempt.

Worktrees start at HEAD. Use the returned directory for verification and integration. Resume restores saved settings. For older sessions, supply the original directory, model and effort.

## Subcommands Overview

| Goal | Command |
| --- | --- |
| Zero-token health, auth, Codex models, and cooldown check | `python3 "$RUNNER" preflight [--cwd <dir>]` |
| Recommend best model, effort, and fallback chain | `python3 "$RUNNER" route --task-type <type> [--complexity standard\|complex\|extreme]` |
| Run one foreground job (Claude or Codex) | `python3 "$RUNNER" run --provider <claude\|codex> --model <id> --effort <medium\|high\|xhigh\|max> --cwd <dir> --wrap-json --prompt "..."` |
| Reuse a saved session | `python3 "$RUNNER" resume --provider <claude\|codex> <session_id> --cwd <dir> --wrap-json --prompt "..."` |
| Continue partial mid-task edits on a fallback provider | `python3 "$RUNNER" handoff <handoff_file> --provider <claude\|codex> --model <id> --effort <level> --wrap-json` |
| Run mixed Claude + Codex jobs in parallel worktrees | `python3 "$RUNNER" parallel --jobs-json '[...]'` |
| Discover or inspect shared skills across Claude/Agents/Gemini | `python3 "$RUNNER" skills list` or `skills search <query>` |
| Inspect or clear provider rate-limit cooldowns | `python3 "$RUNNER" cooldowns list` or `cooldowns clear [--provider claude\|codex]` |
| Claude detached background lifecycle & unblocking | `bg`, `list`, `logs`, `wait`, `unblock`, `stop`, `rm`, `review` |

## Exact Model Catalog & Reasoning Rules

**Never use `low` reasoning.** `orchestrator_job.py` rejects `low` before running any command.

| Provider | Exact Models | Default Effort | Hard / Complex | Extreme (Strictly Reserved) |
| --- | --- | --- | --- | --- |
| **Gemini (Native Antigravity)** | `Gemini 4 Hydrogen` (`flash`), `Gemini 4 Neon` (`inherit`), `Gemini 4 Carbon` (`pro`) | Medium | High | `xhigh` (Neon only) |
| **Claude CLI** | `claude-haiku-5-5`, `claude-sonnet-5-5`, `claude-opus-5-5`, `claude-fable-5-2` | `medium` | `high` | `xhigh` / `max` (check model limits) |
| **Codex CLI** | `gpt-6-luna`, `gpt-6.1-terra`, `gpt-6.2-sol`, `gpt-6.3-astra` | `medium` | `high` | `xhigh` / `max` (check model limits) |

### Supported `--task-type` Values for `route`

- `orchestration` -> Gemini 4 Neon (native)
- `ui_prototype` -> Gemini 4 Neon (native) -> `claude-sonnet-5-5` -> `gpt-6.1-terra`
- `coding` -> `claude-sonnet-5-5` (`medium`) -> `gpt-6.2-sol` -> Gemini 4 Neon
- `tests_fast` -> `gpt-6.2-sol` (`medium`) -> `claude-sonnet-5-5` -> Gemini 4 Hydrogen
- `scan_triage` -> `claude-haiku-5-5` (`medium`) -> `gpt-6-luna` -> Gemini 4 Hydrogen
- `visual_budget` -> `gpt-6.1-terra` (`medium`) -> Gemini 4 Neon -> `claude-sonnet-5-5`
- `migration_terminal` -> `gpt-6.3-astra` (`high`) -> `claude-opus-5-5` -> Gemini 4 Carbon
- `architecture_refactor` -> `claude-opus-5-5` (`high`) -> `gpt-6.3-astra` -> Gemini 4 Carbon
- `security_long_context` -> Gemini 4 Carbon (native `pro`) -> `gpt-6.3-astra` -> `claude-opus-5-5`
- `review` -> Opposite family from `--author-provider` (`claude` <-> `codex` <-> `gemini`) at `high`
- `extreme_debug` -> `claude-fable-5-2` or `gpt-6.3-astra` (`xhigh` / `max`)

## Lean Mode & Token Efficiency

- **Claude lean mode (default)**: `--strict-mcp-config`, `--disable-slash-commands`, `--setting-sources project,local`, `--exclude-dynamic-system-prompt-sections`, and `--effort medium` (or higher).
- **Codex lean mode (default)**: `--ignore-user-config` (keeps ChatGPT login in `CODEX_HOME`, skips global MCP servers), `--disable plugins`, `--disable apps`, and `-c model_reasoning_effort="medium"` (or higher, overriding Codex's hidden `low` default).
- Pass `--full-context` only when a job needs global MCP servers or plugins.
- **Permissions**:
  - Claude: prefer `--permission-mode acceptEdits --allowed-tools "Bash(pytest *)"` when test/build commands are known (zero `auto` classifier overhead); otherwise use `--permission-mode auto`.
  - Codex: defaults to `--sandbox workspace-write` with `--approve-for-me` (automatic approval review in workspace-write sandbox) for editing tasks, or `--sandbox read-only` with `-c approval_policy="never"` when `--restricted` / `--sandbox read-only` is set.

## On-Demand Shared Skill Injection (`--skill`)

Workers do not preload global skills. Pass `--skill <name>` (repeatable) to inject only the needed `SKILL.md` body into Claude or Codex prompts:

```bash
# Search available skills across ~/.agents/skills, ~/.claude/skills, ~/.gemini/config/skills, and marketplaces
python3 "$RUNNER" skills search review

# Run Codex with a specific shared skill injected on demand
python3 "$RUNNER" run \
  --provider codex --model gpt-6.2-sol --effort medium \
  --cwd /path/to/repo \
  --skill investigate \
  --wrap-json \
  --prompt "Find the root cause of the race condition in worker.py lines 40-120."
```

Each skill is tagged automatically:
- `all`: portable across Gemini, Claude, and Codex.
- `claude-only`: references Claude-specific hooks, settings, or Chrome MCP tools (Codex warns unless `--allow-claude-only-skill` is set).

## Mid-Task Limit Recovery & Handoff Packets

When a worker hits a usage or rate limit:
1. `orchestrator_job.py` parses reset times (e.g., "resets in 18m", "resets 2:30pm", "try again in 15 minutes") and writes provider cooldown state to `~/.cache/agy-orchestrator/cooldowns.json`.
2. On `mid_task` (`partial_work: true`), it captures `git status --short`, a bounded `git diff`, original prompt, `session_id`, and `cwd` into `~/.cache/agy-orchestrator/handoffs/<id>.json`.
3. It sets `recommended_action`:
   - `before_start`: `"fallback_now"`
   - `mid_task` with a resumable session and `reset_in_minutes < 30`: `"wait_and_resume"`
   - `mid_task` with no resumable session or a reset of 30 minutes or more or unknown: `"handoff_fallback"`
4. In interactive chat, Antigravity asks you on the spot (highlighting the recommended option). To hand off immediately to another provider on the same folder/worktree:

```bash
python3 "$RUNNER" handoff ~/.cache/agy-orchestrator/handoffs/<id>.json \
  --provider codex --model gpt-6.3-astra --effort high \
  --wrap-json
```

Or to resume the original warm session after renewal:

```bash
python3 "$RUNNER" resume --provider claude <session_id> \
  --cwd /path/to/repo --wrap-json \
  --prompt "Quota renewed. Continue from where you stopped without redoing completed edits."
```

## Recipes

### Mixed-Provider Parallel Batch in Git Worktrees

```bash
python3 "$RUNNER" parallel \
  --max-workers 4 \
  --out-dir /tmp/orchestrator-batch \
  --jobs-json '[
    {
      "name": "auth-refactor",
      "provider": "claude",
      "model": "claude-sonnet-5-5",
      "effort": "medium",
      "cwd": "/path/to/my-app",
      "worktree": "orch-auth-refactor",
      "permission_mode": "acceptEdits",
      "allowed_tools": ["Bash(npm test *)"],
      "prompt": "Refactor session refresh in src/auth.ts (lines 20-110) and run tests."
    },
    {
      "name": "billing-tests",
      "provider": "codex",
      "model": "gpt-6.2-sol",
      "effort": "medium",
      "cwd": "/path/to/my-app",
      "worktree": "orch-billing-tests",
      "prompt": "Add unit tests for proration edge cases in src/billing.test.ts and run tests."
    }
  ]'
```

If Claude hits a rate limit during this batch, the per-provider circuit breaker skips remaining queued **Claude** jobs while letting **Codex** jobs complete normally.
