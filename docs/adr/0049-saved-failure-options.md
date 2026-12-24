# ADR-0049 Save the check output and failure review options

- **Date** 2026-12-24
- **Status** Accepted
- **Decider** The user asked for the controls in issue #61. Claude chose the design.
- **Related** [Issue #61](https://github.com/kogolar/agent-relay/issues/61), [ADR-0037](0037-failure-output-in-retries.md), [ADR-0038](0038-failure-diagnosis.md)

## Context

The runner had both options, but only as flags and jobs object fields. VS Code users could not turn off check output in retries, and nobody could save a choice. `--diagnose-failures` gives an error for a job with fewer than three attempts or two providers, so a plain saved default would stop most jobs.

## Decision

1. The dashboard settings save both options for `plan` and `dispatch`. A flag comes before the saved value.
2. A saved failure review applies only to a job that can have one: three attempts, two allowed providers, no pinned model and no skipped check. Other jobs run without it. An explicit flag still gives the error.
3. The saved check output setting also applies to `parallel`, because it protects private data. `failure_output` in the jobs file comes first. The saved review does not apply to `parallel`, because it could add a paid run to each step.
4. `--no-diagnose-failures` is new, so a command can turn a saved review off. The dry run shows both values.
5. In VS Code, both settings have three values: on, off, and empty for the runner default. They are user settings only. Then a cloned repository cannot send check output or start a paid run.
6. The extension sends the options only to runner 1.14.0 or newer, and `--no-diagnose-failures` only to 1.20.0 or newer. The plan shows the values that the runner uses.
7. The dashboard and VS Code show the verdict from the job record. They do not show the text of the reviewer, because the record does not have it.

## Alternatives rejected

- Give an error when a saved review cannot run. Each job with one attempt would then stop.
- Let the extension raise the attempts to three when the review is on. That spends money that the user did not approve.

## Consequences

A user can save a review and get none, because a job has too few attempts. The plan in VS Code gives the reason if the extension setting is on. To roll back, remove the two settings fields. An older runner ignores saved fields that it does not know.
