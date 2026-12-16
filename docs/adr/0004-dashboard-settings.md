# ADR-0004 Dashboard settings

- **Date** 2026-12-14
- **Status** Accepted
- **Decider** Codex

## Context

The dashboard prepares runner commands. Users can select options for each command. The runner also reads the host provider and cache path from the environment.

## Decision

Store validated defaults in `settings.json` in the active cache. Apply them to new commands. Explicit flags take precedence, followed by the host environment variable, saved settings, and built-in defaults. Keep the active cache path visible in the dashboard. Use the existing dashboard request checks for writes.

## Alternatives rejected

Browser storage would limit the defaults to one browser. A global settings file would share defaults between caches that users create for separate projects or benchmarks.

## Why

The dashboard and CLI can use the same local defaults. Each cache can have its own budget and routing choices.

## Consequences

Users can reset the saved fields in Settings or use `--ignore-settings` on a command. Existing jobs and recovery records keep their saved options. To roll back this feature, revert the code change. Older runners ignore the additional cache file.
