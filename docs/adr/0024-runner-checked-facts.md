# ADR-0024 Give base_from consumers runner-checked facts, and add optional result fields

- **Date** 2026-12-20
- **Status** Proposed (Accepted when the user reviews the details below)
- **Decider** User (asked to implement the issues). Claude chose the limits and the matching rule.
- **Issues** #33, #35, #36
- **Changes** ADR-0019 §3 (result shape) and §4 (prompt blocks), ADR-0020 (the consumer prompt)

## Context

- A `base_from` consumer starts from the producer's checked code. But its prompt describes that code only with the producer's own report (`results_from`). The runner did not tell the consumer which files changed or which check passed.
- Public feedback on Relay: "a summary is the first agent grading its own homework". Keep checked facts apart from claims, and look for changed files that the summary never mentions.
- ADR-0019 §3 allowed exactly four result fields. The feedback also asked for the approaches that were dropped and the commands that already ran.
- Codex sends `--output-schema` in strict mode. Strict mode requires every property in `required`, so a schema cannot have optional properties.

## Decision

1. **Facts block.** For each `base_from` consumer, the runner writes a block with the heading "Runner-checked facts". It has `base_commit`, the source's `input_commit` and `snapshot_commit`, the output of `git diff --name-status <input_commit> <snapshot_commit>`, and the source's check command with its result and exit code. The values come from Git and the source's job record, never from a worker's answer. Paths are JSON strings, so a path cannot add lines to the prompt.
2. **Order and labels.** The prompt order is: prompt, task context, facts block, upstream block. When a facts block is present, the upstream heading says "reported by earlier jobs, not checked by the runner". A consumer without `base_from` gets the same prompt as before.
3. **Limits.** The facts block has a limit of 3,000 characters (`FACTS_LIMIT`). Unlike the upstream block, the runner shortens it: it shows as many entries as fit and adds a line with the count of the entries left out. The full list stays available from the `git diff` that the block names. The context, the facts block and the upstream block share the limit of 16,000 characters. If they do not fit, the step is skipped with `upstream_too_large`. The dry run shows `facts_limit_chars` and `facts_max_estimated_tokens`, and `upstream_free_chars` subtracts the facts limit.
4. **Unmentioned files.** When the source gave a report, the runner compares each changed path with the text of all report fields. A path counts as mentioned when the report names its full path or its file name, and for a rename the old or the new name. A name inside a longer name does not count (`a.py` is not in `data.py` or `lib/a.py`). Each unmentioned path becomes a warning line in the facts block. Warnings get their part of the limit before the changed-file list. The consumer's record stores `unmentioned_files` (a list, or `null` when the source gave no report) and `facts_chars`.
5. **Failure.** If the runner cannot list the changes, it skips the consumer with `snapshot_rejected` and a fixed `runner_error`, without Git details.
6. **Optional result fields.** A result can also have `rejected` and `commands_run`, with the same limits as the other fields (at most 20 strings, 1 to 500 characters). A result with only the four fields stays valid. Any other field is still rejected. The validator leaves out an empty optional field, so it uses none of the upstream limit. The schema sent to providers lists all six fields as required, because of Codex strict mode, and the producer instruction asks for all six.
7. **Version gate.** Runner 1.8.0. One `parallel` run uses one runner for every step, so producers and consumers always agree on the shape. Runner 1.7.0 and older mark a six-field result `invalid`.

## Alternatives rejected

- **Put the facts inside the upstream block.** Rejected: the feedback asks to keep checked facts apart from claims, and the upstream block has a hard 4,000-character limit for reports.
- **Fail when the facts block is too large.** Rejected: a large refactor would stop every consumer. The facts are the runner's own, so shortening them loses nothing that Git cannot show again.
- **Label the upstream block "not checked" for every consumer.** Rejected: issue #33 requires the same prompt for consumers without `base_from`, and without facts there is nothing to compare the label with.
- **Optional fields in the provider schema.** Rejected: Codex strict mode rejects the schema.
- **Match paths by any substring.** Rejected: `a.py` would match `data.py`, and real omissions would not show.

## Why

The next agent can now trust what Git and the check say about the inherited code, and it sees which claims are only the producer's report. Unmentioned files point at silent changes, the errors that a summary hides most often.

## Consequences

- Each `base_from` consumer prompt is longer, by at most 3,000 characters. The upstream budget of a consumer with a large static context is 3,000 characters smaller in the dry run.
- The matching rule is text matching. It can miss a file (two files share a name and the report names one) and over-report a file (the report describes it in other words). The warnings are hints, not failures.
- Producer prompts and the result schema change for every provider. A test checks that the schema requires all six fields.
- Comparing needs the report. A source that is not a producer for any step gives no report, and the block says that the runner compared nothing.
