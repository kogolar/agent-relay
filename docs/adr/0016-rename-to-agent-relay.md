# ADR-0016 Rename the project to Relay (agent-relay)

- **Date** 2026-12-16
- **Status** Accepted
- **Decider** User (name, slug and scope); Claude (what keeps the old name)

## Context

The project was called "Model Orchestrator", with the slug `model-orchestrator`. The name was long and generic. The VS Code extension had the ID `kogolar.model-orchestrator`, but no Marketplace listing used that ID yet.

## Decision

1. The product name is **Relay**. The slug is `agent-relay`.
2. The VS Code extension ID is `kogolar.relay-agents`. (Amended 2026-12-16: the Marketplace refused `agent-relay`, because another publisher already has an extension with that name. Extension names must be unique across the whole Marketplace. Only the extension name changed. The repo, the skill and the `agentRelay` keys keep `agent-relay`.) Its display name is "Relay: Route Coding Tasks to Claude, Codex & Gemini".
3. Commands, the view container, the view and the settings use the prefix `agentRelay`.
4. The skill folder is `skills/agent-relay`. `plugin.json` and `install.sh` use `agent-relay`, so the install paths are `~/.gemini/config/plugins/agent-relay`, `~/.claude/skills/agent-relay` and `~/.agents/skills/agent-relay`.
5. The GitHub repository becomes `kogolar/agent-relay`. The links in the repo already use that name.
6. These names do not change: the `AGY_ORCHESTRATOR_*` environment variables, the cache folder `~/.cache/agy-orchestrator`, and the runner file names (`orchestrator_job.py` and the other modules).
7. `install.sh` warns when an install at an old `model-orchestrator` path is still present. `install.sh --uninstall` also removes those old paths.

## Alternatives rejected

- **Slug `relay`**: too short. It can clash with other skills and tools on the same machine.
- **Slug `relay-agents`**: correct, but `agent-relay` reads better as a name.
- **Rename only the extension**: the skill, plugin and extension would then use two different names.
- **Rename the environment variables and the cache folder**: existing caches, job records and shell setups would stop working. That needs a migration and gives no benefit to the user.
- **Remove old installs during a normal install**: that deletes folders that the user may have changed. A warning is safer.
- **Migrate the old `modelOrchestrator.*` settings**: no published extension used them, so the migration code would serve almost no one.

## Why

A short, clear name is easier to find and to remember. One slug everywhere keeps the docs and the install paths simple. Because the old extension ID had no Marketplace listing, the change of ID costs no installed users.

## Consequences

- A user with an old install must remove the `model-orchestrator` folders, or run `./install.sh --uninstall` and install again. Otherwise the host loads two copies.
- A user who set `modelOrchestrator.*` settings in VS Code must set them again under `agentRelay.*`.
- The GitHub repository rename is a separate step on GitHub. GitHub redirects the old URLs.
- Old ADRs keep the word "orchestrator" where it names the role of the runner.
