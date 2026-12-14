# Model Orchestrator for Antigravity

[![Tests](https://github.com/Kogolar/model-orchestrator/actions/workflows/test.yml/badge.svg)](https://github.com/Kogolar/model-orchestrator/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

A zero-dependency Antigravity plugin that orchestrates **native Gemini 4** (`Gemini 4 Neon`, `Gemini 4 Carbon`, `Gemini 4 Hydrogen`), **Claude CLI** (`claude-haiku-5-5`, `claude-sonnet-5-5`, `claude-opus-5-5`, `claude-fable-5-2`), and **Codex CLI** (`gpt-6-luna`, `gpt-6.1-terra`, `gpt-6.2-sol`, `gpt-6.3-astra`) under one smart routing and safety layer.

## Why Model Orchestrator?

- **Right model for each task**: Routes planning, UI/CSS, browser/MCP, security audits, and 1M-context synthesis to native Antigravity **Gemini 4**; everyday multi-file coding and clean refactors to **Claude 5.5**; fast unit tests, heavy terminal automation, and large code migrations to **GPT-6**; and adversarial second-opinion reviews to an **opposite model family**.
- **Never uses `low` reasoning**: Strictly rejects `low` reasoning in code and explicitly passes `-c model_reasoning_effort="medium"` (or higher) to Codex—overriding Codex's hidden `low` default on `gpt-6.3-astra`, `gpt-6.2-sol`, and `gpt-6.1-terra`. Reserves `xhigh` and `max` for extreme problems only.
- **Leaner than IDE extensions**: Runs both `claude` and `codex` in lean mode by default (skipping global MCP server, plugin, and app bloat), reuses warm sessions (`resume`) to keep prompt caches hot, and reports normalized token telemetry.
- **Shared skills on demand (`--skill`)**: Lets Gemini, Claude, and Codex share your existing local `SKILL.md` files (`~/.agents/skills`, `~/.claude/skills`, `~/.gemini/config/skills`, and Claude marketplaces) **without** preloading hundreds of skills into every prompt. Automatically tags `all` vs `claude-only` skills.
- **Zero wasted work on usage limits**: Detects quota/rate limits for both Claude and Codex, parses reset times, saves local provider cooldowns, preserves uncommitted edits and `session_id`, and creates a compact **Handoff Packet** (`goal + git status + git diff + log tail`).
  - `before_start` limit: fails over immediately to the next equal-tier model.
  - `mid_task` limit: lets you choose on the spot in Antigravity chat—recommending **wait and auto-resume** when reset is `< 30 min` (to preserve warm cache and code continuity), or **Handoff Packet fallback** when reset is `>= 30 min` or unknown.
- **Mixed-provider parallel worktrees**: Fan out Claude and Codex jobs concurrently across isolated git worktrees with **per-provider circuit breakers** (a Claude rate limit skips only remaining Claude jobs while Codex jobs finish normally).

---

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
- Python 3.10+ (standard library only; zero `pip` dependencies)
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
| `extreme_debug` | `claude-fable-5-2` / `gpt-6.3-astra` | `xhigh` / `max` | `claude-opus-5-5` -> **Gemini 4 Carbon** |

---

## CLI Quickstart

```bash
RUNNER=~/.gemini/config/plugins/model-orchestrator/skills/model-orchestrator/scripts/orchestrator_job.py

# 1. Zero-token health, auth, Codex model cache, and cooldown check
python3 "$RUNNER" preflight

# 2. Ask the offline router for the optimal model + fallback chain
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
3. Reaching **Gemini 4** from outside Antigravity (`--provider gemini --gemini-backend auto`):
   - Uses **`agy -p`** (Antigravity CLI) when Antigravity quota is available, reaching `gemini-4-neon`, `gemini-4-carbon`, and `gemini-4-hydrogen`.
   - Falls back to **`gemini -p`** automatically if you configure an independent `GEMINI_API_KEY` (Google AI Studio) or Vertex AI env vars (works even at 0 Antigravity quota; personal Google OAuth on `gemini-cli` is unsupported for individuals).
   - If Antigravity is at 0 quota and `GEMINI_API_KEY` is unset, `route --outside-antigravity` automatically skips Gemini and routes all tasks between **Claude 5.5 / Fable 5.2** and **GPT-6**.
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
