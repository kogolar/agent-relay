# ADR-0046 Report tools that headless agy denied

- **Date** 2026-12-24
- **Status** Accepted
- **Decider** Claude
- **Related** [Issue #65](https://github.com/kogolar/agent-relay/issues/65)

## Context

Headless `agy` cannot ask for a permission. It denies a tool that has no allow rule and continues. It then exits with code 0 and lists the tool in `denied_actions`. The runner did not read this field. A run without an answer became `invalid_response`, so the user saw a model error and started a retry that could fail in the same way.

## Decision

1. The runner copies the action and the display name of each valid `denied_actions` entry to `permission_denials`. It ignores entries of a different shape.
2. A denial without an answer gives the reason `blocked`. A usage limit, a sign-in error or a budget stop keeps its own reason, because a permission does not correct it.
3. A denial with a valid answer does not fail the job. The runner adds a warning to `stderr`.
4. The attempt in the job record holds the tool names in `denied_tools`. The dashboard shows them.
5. The runner removes the advice of `agy` to use `--dangerously-skip-permissions` from the `stderr` text in its result.
6. For a workflow step that produces a result, the tool names stay out of the public output, as in the rule for all denials.

## Alternatives rejected

- Fail each job that has a denial, as for Claude. `agy` can find the answer in a different way, and the check of the job still decides if the work is correct.
- Read the denial from `stderr`. The text can change, and the JSON field has the same data.
- Add the rule to the `agy` settings automatically. Only the user can decide on a permission.

## Consequences

A Gemini job can now have the status `waiting_for_approval`, but no session waits. `unblock` supports only Claude, so the user adds a rule or changes the prompt, and starts the job again. Claude and Codex keep their rules. To roll back, stop the copy of `denied_actions`. Old records stay readable.
