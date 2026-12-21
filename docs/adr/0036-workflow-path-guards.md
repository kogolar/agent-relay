# ADR-0036 Enforce workflow step path rules

- **Date** 2026-12-21
- **Status** Accepted
- **Issues** #55

## Context

A worker can change a test or another file outside its task. A passing check cannot detect every such change. The runner already measures Git changes for worker diagnostics and verified snapshots.

## Decision

1. Add optional `protected_paths` and `allowed_paths` maps to the jobs object. Each map names existing step IDs and contains 1 to 100 repository-relative glob patterns per step, with at most 500 characters per pattern. These fields need runner 1.12.0 or newer. Older runners reject them.
2. Match case-sensitive paths from the repository root, with `/` separators. `*`, `?` and character classes match within a path component. A complete `**` component matches zero or more components. A protected match takes precedence over an allowed match. An absent allowed list permits all paths.
3. For each attempt, compare Git-visible changes before and after the worker. Use the existing status snapshot to measure staged, unstaged and untracked changes, and compare the starting and ending HEAD commits to detect committed changes. Also measure the working tree against a fresh temporary index to detect changes hidden by the worker’s index flags. Treat both ends of a rename as changed paths. The working directory must belong to a Git repository with a HEAD commit. For a `base_from` source, also compare the actual snapshot against its input commit. This detects a snapshot change that Git status hid. The rules apply to the worker before any verification command runs.
4. Store the rules and their result in `path_guard`. A violation gives `path_rule_failed`; a measurement error gives `path_rule_error`. A violation stops the step even when `max_attempts` is greater than one. Dependent steps follow the existing failure rules. The result is available in dry runs, job records, step rows and the summary.

## Alternatives rejected

- Use worker-reported changed files. The runner must measure the paths itself.
- Put rules on the individual step object. Older runners ignore unknown step fields.
- Retry a violation automatically. A path violation requires the user to review the edits and decide how to proceed.

## Why

Path rules let the workflow author enforce the permitted scope before a worker result becomes available to dependent steps. The Git status snapshot also detects changes in a workspace that already contains edits.

## Consequences

The rule checks the net Git-visible changes of each worker attempt. It does not monitor file writes in real time, ignored untracked files, other repositories or paths outside the checkout. It is not a filesystem sandbox. A change that the worker makes and fully restores within one attempt has no net effect. The user must still trust verification commands and review work before integration.
