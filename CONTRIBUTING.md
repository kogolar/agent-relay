# Contributing to Model Orchestrator

Contributions are welcome! This project stays intentionally small, readable, and dependency-free.

## Design Principles

1. **Python stdlib only**: `orchestrator_job.py` must run with zero external `pip` packages on Python 3.10+.
2. **No `low` reasoning**: Keep the reasoning floor at `medium` across all providers.
3. **Token lean by default**: Never preload global MCP servers, plugins, or skills into worker runs without an explicit opt-in (`--full-context` or `--skill <name>`).
4. **Native Gemini in Antigravity**: Keep Gemini routed natively inside Antigravity rather than spawning a separate `gemini` CLI subprocess.
5. **Exact model identifiers**: Name explicit model versions (for example `claude-sonnet-5-5`, `gpt-6.2-sol`, `gemini-4-neon`) instead of ambiguous family aliases.

## Local Setup

```bash
git clone https://github.com/Kogolar/model-orchestrator.git
cd model-orchestrator

# Optional: symlink into Antigravity so edits take effect immediately
./install.sh --symlink
```

## Running Tests

```bash
python3 -m unittest discover -s skills/model-orchestrator/scripts -p 'test_*.py' -v
```

Also verify CLI smoke checks before opening a PR:

```bash
python3 skills/model-orchestrator/scripts/orchestrator_job.py --help
python3 skills/model-orchestrator/scripts/orchestrator_job.py route --task-type coding
```

## Adding or Updating Models

1. Update `skills/model-orchestrator/scripts/models.json`: the model catalog, default models, task routes, effort limits and the premium, small and extreme tiers. `routing.py` reads it; it holds no model names. `test_routing_data.py` checks that every named model is in the catalog under the right provider.
2. Keep `rules/AGENTS.md`, `agents/model-worker.md`, `skills/model-orchestrator/SKILL.md`, and `README.md` in sync.
3. Add or update unit tests in `skills/model-orchestrator/scripts/test_orchestrator_job.py`.
4. Never commit personal paths, local cache files, API keys, or secrets.
