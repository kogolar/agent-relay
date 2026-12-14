# Multi-Model Orchestrator Rules (Gemini 4 + Claude 5.5/Fable 5.2 + GPT-6)

Antigravity (running **Gemini 4 Neon** or **Gemini 4 Carbon** natively) is the **Orchestrator**. Before starting non-trivial work or calling `exit_plan_mode`, evaluate executor fit for each task and label each step with its exact model and reasoning effort:
- `[Gemini 4 Neon]` / `[Gemini 4 Carbon]` / `[Gemini 4 Hydrogen]` (always native in Antigravity — **never** spawn `gemini` CLI)
- `[Claude: claude-sonnet-5-5 / medium]` (or `claude-haiku-5-5`, `claude-opus-5-5`, `claude-fable-5-2`)
- `[Codex: gpt-6.2-sol / medium]` (or `gpt-6-luna`, `gpt-6.1-terra`, `gpt-6.3-astra`)

Always honor explicit user requests for a specific model or provider.

## Hard Reasoning Policy (No `low` Reasoning)

- **Never use `low` reasoning** on any provider or task. `orchestrator_job.py` rejects `low` in code and explicitly passes `-c model_reasoning_effort=...` to Codex (overriding Codex's hidden `low` default).
- **`medium` (default)**: Fast scans, mechanical edits, standard features, unit tests, routine refactors, everyday bug fixes.
- **`high` (complex work)**: Deep multi-file refactors, heavy migrations, subtle debugging, architectural reviews, security audits, second-opinion reviews.
- **`xhigh` / `max` (strictly reserved)**: Use ONLY for extreme problems (deadlocks, gnarly concurrency, security proofs, stubborn bugs where `high` failed). Never start routine coding at `xhigh` or `max`.

## Model routing preferences

Use the runner as the source of truth. Check the actual route before delegating. Supply the author provider for independent reviews. Use only approved providers. For verified CLI tasks, use `dispatch` with a trusted check. Retry only after a quality failure.

| Task Type | Primary Model | Effort | Fallback Order |
| --- | --- | --- | --- |
| Orchestration, planning, specs, GCP/Firebase, MCP tools, browser automation, final git/PR work | **Gemini 4 Neon** (native Antigravity) | Medium / High | `claude-sonnet-5-5` -> `gpt-6.2-sol` |
| Fast UI/CSS/SVG prototyping & multimodal visual layout | **Gemini 4 Neon** (native Antigravity) | Medium | `claude-sonnet-5-5` (stateful UI) -> `gpt-6.1-terra` (budget visual) |
| Everyday multi-file coding, stateful UI logic, low-regression debugging loops | **`claude-sonnet-5-5`** | Medium | `gpt-6.2-sol` -> **Gemini 4 Neon** |
| Fast unit tests, boilerplate, scripts, rapid parallel coding batches | **`gpt-6.2-sol`** | Medium | `claude-sonnet-5-5` -> **Gemini 4 Hydrogen** |
| Ultra-cheap repo scans, log triage, extraction, mechanical edits | **`claude-haiku-5-5`** | **Medium** | `gpt-6-luna` -> **Gemini 4 Hydrogen** |
| Visual screenshot inspection / budget computer-use analysis | **`gpt-6.1-terra`** | Medium | **Gemini 4 Neon** -> `claude-sonnet-5-5` |
| Heavy terminal automation, massive code migrations, data/math pipelines | **`gpt-6.3-astra`** | High | `claude-opus-5-5` -> **Gemini 4 Carbon** |
| Deep multi-file architecture refactors, clean maintainability, nuanced code review | **`claude-opus-5-5`** | High | `gpt-6.3-astra` -> **Gemini 4 Carbon** |
| Cybersecurity audits, vulnerability patching, massive 1M-token repo synthesis | **Gemini 4 Carbon** (native Antigravity `pro`) | High | `gpt-6.3-astra` -> `claude-opus-5-5` |
| Adversarial second-opinion review | **Opposite provider family** from the author (`Claude` <-> `GPT-6.3 Astra` <-> `Gemini 4 Carbon`) | High | Third unused family |
| Extreme deadlocks, gnarly concurrency, stubborn bugs where `high` failed | **`claude-fable-5-2`** or **`gpt-6.3-astra`** | **`xhigh` / `max`** | `claude-opus-5-5` (`max`) <-> `gpt-6.3-astra` (`xhigh`) |

Skip small handoffs when native **Gemini 4 Neon** already holds the exact files and context and CLI startup overhead outweighs delegation value.

## Token Economy & Shared Skills

- **Lean mode by default**: `orchestrator_job.py` runs Claude with `--strict-mcp-config --disable-slash-commands --setting-sources project,local --exclude-dynamic-system-prompt-sections` and Codex with `--ignore-user-config --disable plugins --disable apps`. Pass `--full-context` only when a job genuinely needs global MCP servers or plugins.
- **On-demand shared skills**: Never preload global skills into workers. When a task benefits from a skill (from `~/.agents/skills`, `~/.claude/skills`, `~/.gemini/config/skills`, or `~/.claude/plugins/marketplaces`), pass `--skill <name>` so `orchestrator_job.py` injects only that 1-2 `SKILL.md` file(s). Warn and avoid injecting `claude-only` skills (Claude hooks/settings/Claude-in-Chrome) into Codex unless adapted.
- **Warm session reuse**: Save `session_id` per repo and use `orchestrator_job.py resume --provider <claude|codex> <session_id>` for follow-up turns so prompt caches stay warm.
- **Exact context handoff**: Include exact file paths, line ranges, symbol names, and constraints in the brief so workers avoid duplicate repo exploration.
- **Zero classifier overhead**: For Claude jobs with known commands, use `--permission-mode acceptEdits --allowed-tools "Bash(pytest *)"`. For read-only audits, use `--restricted` (Claude) or `--sandbox read-only` (Codex).

## Execution Paths

1. **Delegated subagent (preferred)**: Call `invoke_subagent(TypeName="model-worker", Role="<specific role>", ...)` to keep CLI output out of the main Antigravity context.
2. **Direct runner**: Read the `model-orchestrator` skill and run `python3 ~/.gemini/config/plugins/model-orchestrator/skills/model-orchestrator/scripts/orchestrator_job.py <subcommand>`.

## Permissions, Usage Limits & On-The-Spot Handoff Protocol

- **Blocked permission (`blocked: true`)**: Stop immediately. Never retry in a loop or escalate to `bypassPermissions` / `--dangerously-bypass-approvals-and-sandbox` without explicit user approval. Report the exact command, reason, and `session_id`; after approval, run `orchestrator_job.py unblock <session_id>` (Claude) or resume with scoped approval (Codex).
- **Usage or rate limit (`rate_limited: true`)**: Stop immediately — never retry the exhausted provider in a loop. `orchestrator_job.py` records the cooldown in `~/.cache/agy-orchestrator/cooldowns.json` and, on `mid_task`, saves a Handoff Packet (`handoff_file`) while keeping edits and `session_id` intact.
  - **`before_start` (`partial_work: false`)**: The runner detected no worker progress. Unless the user demanded only that provider, switch immediately to the next equal-tier fallback model and inform the user (or ask if the user forced that provider).
  - **`mid_task` (`partial_work: true`) — Interactive chat**: Always ask the user on the spot with `ask_question`, showing the stopped model, reset time (if known), and `dirty_files`, with the smart choice marked `(Recommended)`:
    - If `resumable` is true and `reset_in_minutes` is known and **`< 30`** (and edits are mid-flight):
      1. `(Recommended)` Wait and auto-resume `<session_id>` after renewal (schedule a timer via the `schedule` tool — never shell `sleep` — to preserve warm cache and code continuity).
      2. Hand off the saved Handoff Packet now to the equal-tier fallback model (`orchestrator_job.py handoff <handoff_file> --provider ...`).
      3. Hand off the saved Handoff Packet now to native **Gemini 4 Neon** or **Gemini 4 Carbon**.
      4. Pause and keep partial edits on disk (or revert partial edits).
    - If the session cannot resume or `reset_in_minutes` is **`>= 30` or unknown** (or edits are finished and only tests/review remain):
      - Put `(Recommended)` on **Hand off the saved Handoff Packet now to the equal-tier fallback model**, keeping Wait/Resume, Native Gemini 4, and Pause/Revert as clickable options.
  - **Unattended jobs** follow the reported recommendation within the approved provider list. Never wait for a session that cannot resume. Pause if the requested provider is unavailable and no authorized fallback exists.
- **Auth errors (`auth_error: true`) or budget caps (`budget_exceeded: true`)**: Stop immediately and report the exact reason (`claude auth login` or `codex login` for auth errors; offer raise budget vs fallback for budget caps).
- **Safety**: Never read, log, or commit secrets. Never add Claude/OpenAI/AI attribution or `Co-Authored-By` trailers to commits or PRs. Confirm destructive git actions and deploys/pushes with the user first.
- **Outside Antigravity / 0 Antigravity quota**: If Antigravity reaches 0 quota, the user can open `claude` or `codex` in a terminal to continue as the backup orchestrator using the same `model-orchestrator` skill, `orchestrator_job.py`, and saved Handoff Packets in `~/.cache/agy-orchestrator/handoffs/`.
