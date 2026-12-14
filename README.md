# Model Orchestrator for Antigravity

[![Tests](https://github.com/Kogolar/model-orchestrator/actions/workflows/test.yml/badge.svg)](https://github.com/Kogolar/model-orchestrator/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

A zero-dependency Antigravity plugin that orchestrates **native Gemini 4** (`Gemini 4 Neon`, `Gemini 4 Carbon`, `Gemini 4 Hydrogen`), **Claude CLI** (`claude-haiku-5-5`, `claude-sonnet-5-5`, `claude-opus-5-5`, `claude-fable-5-2`), and **Codex CLI** (`gpt-6-luna`, `gpt-6.1-terra`, `gpt-6.2-sol`, `gpt-6.3-astra`) under one smart routing and safety layer.

## Execution policy

The router checks local CLI availability, the Codex model cache, model effort limits and provider cooldowns. Run `preflight` to check login status. The route table gives preferences. Remote access, prices and comparative quality require separate checks.

- Use `run` for one explicit job. Use `dispatch` for a verified job with bounded retries.
- Use `--author-provider` for independent reviews. The router excludes that provider even when all other providers are unavailable.
- Use `resume` with a session ID. The runner restores the saved directory, model and effort. For older sessions, supply the original directory, model and effort.
- Use `--worktree` for parallel editing. The runner creates a detached Git worktree from HEAD under the local cache. Uncommitted changes stay in the original directory. Keep the reported path until you integrate your changes.
- A rate limit stops the worker. Follow the reported recommendation. Wait only for a resumable session with a known reset under 30 minutes. Review the handoff packet before sharing it with another provider.

## Verified execution

Preview the plan first. Use only providers that you have permission to use.

```bash
RUNNER=skills/model-orchestrator/scripts/orchestrator_job.py
python3 "$RUNNER" dispatch --task-type coding \
  --allow-provider claude --allow-provider codex \
  --verify-json '["python3","-m","unittest","discover","-s","skills/model-orchestrator/scripts"]' \
  --prompt "Fix the failing tests and preserve existing behavior." \
  --record-metrics --dry-run
python3 "$RUNNER" metrics
```

Remove `--dry-run` to execute. The verifier runs locally in the worker directory with your permissions. Supply trusted arguments only. The runner starts the command directly without a shell. Use exit code 0 for success, 1 for a quality failure and another code for a setup failure. If your test tool uses 1 for setup errors, wrap it or set `--max-attempts 1`.

The runner stops on worker errors and verifier setup failures. Only a verifier exit code of 1 permits another attempt. The limit is three attempts. A typical coding job uses Sonnet medium, Sonnet high and Astra high. The same worktree carries the edits between attempts. A check proves only what it tests.

### Compare models

Use `--model` and `--effort` with `dispatch` to pin one attempt. Compare candidates on the same 30 to 50 tasks in fresh worktrees at the same commit. Use identical checks and include regression tests. Use a separate `AGY_ORCHESTRATOR_CACHE_DIR` per benchmark to keep results separate from normal jobs.

The optional metrics files contain the task type, model, effort, check result, duration, token counts and reported cost. The summary groups attempts by task, model and effort. Missing costs and token counts stay null. Compare first-pass rates separately from retries. Include all attempts when calculating total cost per completed task. Provider quota usage requires separate measurement.

The runner stores sessions, cooldowns, handoffs, worktrees and optional metrics under `~/.cache/agy-orchestrator/`. Keep active worktrees when you clean the cache. Local records can contain file paths and task information.

## Architecture

```mermaid
flowchart TD
    U["User in Antigravity"] --> G["Gemini 4 Neon / Carbon / Hydrogen (Native Orchestrator)"]
    G -- "Plan, UI/CSS, Browser, MCP, Security, Git/PR" --> G
    G -- "Delegated coding, migrations, reviews, parallel batches" --> W["model-worker Subagent"]
    W --> R["orchestrator_job.py (Python stdlib)"]

    R --> S["On-Demand Skill Resolver (--skill)"]
    R --> C["Cooldown & Model Cache Checker"]

    R -- "Claude tasks (lean mode)" --> CL["claude CLI"]
    R -- "Codex tasks (lean mode)" --> CX["codex exec"]

    S -. "Injects only requested SKILL.md" .-> SK["Local Skill Roots"]
    CL --> H{"Limit or Block?"}
    CX --> H
    H -- "OK" --> V["Verify git diff & tests -> Report to Gemini"]
    H -- "Limit hit" --> P["Save Handoff Packet + cooldowns.json -> Live Choice / Fallback"]
```

---

## Requirements

- [Google Antigravity](https://antigravity.google) (runs Gemini 4 natively—no `gemini` CLI required)
- Python 3.10+ on macOS or Linux (standard library only)
- [Claude Code CLI](https://docs.anthropic.com/en/docs/claude-code) (`claude`, logged in via `claude auth login`)
- [OpenAI Codex CLI](https://github.com/openai/codex) (`codex`, logged in via `codex login`)

*(The orchestrator still works if only one of `claude` or `codex` is installed; `preflight` reports which providers are ready.)*

---

## Installation

### Option 1: Install script (recommended)

```bash
git clone https://github.com/Kogolar/model-orchestrator.git
cd model-orchestrator

# Copy plugin into ~/.gemini/config/plugins/model-orchestrator
./install.sh

# Or symlink it so `git pull` updates Antigravity live
./install.sh --symlink

# Optional: also install into Claude Code (~/.claude/skills) and Codex CLI (~/.agents/skills)
# so Claude or Codex can act as backup orchestrator in terminal when outside Antigravity
./install.sh --symlink --all-clis
```

### Option 2: Clone directly into Antigravity's plugins folder

```bash
git clone https://github.com/Kogolar/model-orchestrator.git \
  ~/.gemini/config/plugins/model-orchestrator
```

After installing, open **Customizations / Plugins** in Antigravity and verify **Model Orchestrator** is enabled. If you also have another single-provider orchestrator plugin (such as `claude-orchestrator`), toggle it off so routing rules do not conflict.

To uninstall:

```bash
./install.sh --uninstall
```

---

## Model Routing Matrix

| Task Type (`route --task-type`) | Primary Model | Effort | Fallback Chain |
| --- | --- | --- | --- |
| `orchestration` | **Gemini 4 Neon** (native) | `medium` / `high` | `claude-sonnet-5-5` -> `gpt-6.2-sol` |
| `ui_prototype` | **Gemini 4 Neon** (native) | `medium` | `claude-sonnet-5-5` -> `gpt-6.1-terra` |
| `coding` | `claude-sonnet-5-5` | `medium` | `gpt-6.2-sol` -> **Gemini 4 Neon** |
| `tests_fast` | `gpt-6.2-sol` | `medium` | `claude-sonnet-5-5` -> **Gemini 4 Hydrogen** |
| `scan_triage` | `claude-haiku-5-5` | `medium` | `gpt-6-luna` -> **Gemini 4 Hydrogen** |
| `visual_budget` | `gpt-6.1-terra` | `medium` | **Gemini 4 Neon** -> `claude-sonnet-5-5` |
| `migration_terminal` | `gpt-6.3-astra` | `high` | `claude-opus-5-5` -> **Gemini 4 Carbon** |
| `architecture_refactor` | `claude-opus-5-5` | `high` | `gpt-6.3-astra` -> **Gemini 4 Carbon** |
| `security_long_context` | **Gemini 4 Carbon** (native) | `high` | `gpt-6.3-astra` -> `claude-opus-5-5` |
| `review` | Opposite family from author | `high` | Third unused family |
| `extreme_debug` | `claude-fable-5-2` / `gpt-6.3-astra` | `xhigh` / `max` | `claude-opus-5-5` |

---

## CLI Quickstart

```bash
RUNNER=~/.gemini/config/plugins/model-orchestrator/skills/model-orchestrator/scripts/orchestrator_job.py

# 1. Zero-token health, auth, Codex model cache, and cooldown check
python3 "$RUNNER" preflight

# 2. Check the local model preference and fallback order
python3 "$RUNNER" route --task-type migration_terminal
python3 "$RUNNER" route --task-type review --author-provider claude

# 3. Run a single lean job with an on-demand shared skill
python3 "$RUNNER" run \
  --provider codex --model gpt-6.2-sol --effort medium \
  --cwd /path/to/repo \
  --skill investigate \
  --wrap-json \
  --prompt "Find and fix the race condition in worker.py (lines 40-120) and run pytest."

# 4. Run mixed Claude + Codex jobs in parallel git worktrees
python3 "$RUNNER" parallel --jobs-json '[
  {"name": "auth-refactor", "provider": "claude", "model": "claude-sonnet-5-5", "effort": "medium", "cwd": "/path/to/repo", "worktree": "orch-auth", "prompt": "Refactor auth token refresh and run tests."},
  {"name": "billing-tests", "provider": "codex", "model": "gpt-6.2-sol", "effort": "medium", "cwd": "/path/to/repo", "worktree": "orch-billing", "prompt": "Add edge-case tests for billing proration."}
]'

# 5. Continue a mid-task stopped job on a fallback model using its Handoff Packet
python3 "$RUNNER" handoff ~/.cache/agy-orchestrator/handoffs/<id>.json \
  --provider codex --model gpt-6.3-astra --effort high

# 6. Search local shared skills
python3 "$RUNNER" skills search review
```

---

## Working Outside Antigravity (Backup Orchestrator Mode)

`orchestrator_job.py` is a standalone Python CLI and works from **Claude Code**, **Codex CLI**, or any terminal even when you are outside Antigravity or when Antigravity quota reaches 0:

1. Install with `./install.sh --all-clis` (or `./install.sh --symlink --all-clis`) so Claude Code and Codex CLI also see the `model-orchestrator` skill.
2. Run `python3 "$RUNNER" route --outside-antigravity --task-type <type>` to route across available CLI backends.
3. Use `--provider gemini --gemini-backend agy` outside Antigravity. The runner skips the standalone Gemini CLI because it cannot enforce the requested effort. Use another eligible provider during an Antigravity cooldown.
4. **Recursion protection**: Every spawned worker receives `AGY_ORCHESTRATOR_WORKER=1`, blocking accidental nested orchestrator loops.

---

## Development & Tests

Run the unit test suite (requires only Python 3.10+):

```bash
python3 -m unittest discover -s skills/model-orchestrator/scripts -p 'test_*.py' -v
```

See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md) for guidelines.

## License

[MIT](LICENSE)
