# ADR-0006 Dashboard worker model defaults

- **Date** 2026-12-14
- **Status** Accepted
- **Decider** Codex

## Context

The runner has built-in models for direct commands. The dashboard can already save a model pin for Plan and Dispatch. One model pin cannot serve workers from different providers.

## Decision

Store one optional model and effort pair per provider in the active cache settings. Use these pairs for new Run, Review, and Claude background commands. Use the existing model catalog for the dashboard choices. Resolve the saved choices into command flags when the dashboard prepares a command.

## Alternatives rejected

One shared model setting would apply a model from one provider to commands for other providers. Browser storage would give the dashboard and CLI different defaults.

## Why

Each provider can have its own defaults. The prepared command shows the saved choices that it will use. An explicit model uses the command’s default effort unless the command also specifies an effort.

## Consequences

Saved settings affect new commands. Session recovery uses session records. Plan and Dispatch use their existing routing settings. To roll back, clear the six worker model and effort fields and save the settings before reverting the code. Older versions can then read the settings file.
