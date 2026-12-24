# ADR-0047 Show producer results while a step waits for approval

- **Date** 2026-12-24
- **Status** Accepted
- **Decider** User
- **Related** [Issue #64](https://github.com/kogolar/agent-relay/issues/64)
- **Changes** [ADR-0019](0019-workflow-upstream-results.md) point 8 and [ADR-0022](0022-dashboard-job-text.md) point 3, only for the results that an approval needs.

## Context

A step in `approve_before` waits until the user approves the results of the steps before it. If such a step is a producer, its answer is its result, and Relay kept that result out of every file. The dashboard told the user to look at a result that it did not show. A read-only producer, such as a planner, has nothing else to review, so the approval was blind.

## Decision

1. When a step starts to wait, the runner saves the final result of each producer in its `depends_on` in the `job-text` file of that producer. A workflow that never reaches the wait saves no result.
2. The runner saves the result only if "Save prompts and answers" is on.
3. The approval record lists the step and the job ID of each prerequisite. It never holds the result. Job records, `jobs` output, `parallel` output and stderr also stay free of it.
4. The live dashboard shows the saved answers next to the approve and reject buttons, only while the step waits. If a result is not available, the dashboard gives the reason.
5. The saved result stays after the decision, like all other saved answers. The user can then see what they approved.
6. If the runner cannot save the result, it prints a warning and the step still waits. The user can decide.

## Alternatives rejected

- Print the result on stderr. The supervising AI also reads stderr, so the result uses tokens in its context.
- Delete the result after the decision. It is more private, but the user cannot check later what they approved. Other answers also stay.
- Only correct the text. The approval stays blind.
- Save the result of every producer. Most workflows have no approval, so this makes copies that nobody needs.

## Consequences

The result of a producer is now on disk in the local cache if an approval needs it. `--no-record-job-text` prevents this. The text has the limit of 20 000 characters of ADR-0022, and the dashboard says when it is cut. The VS Code extension does not show the result. It refers to the dashboard. To roll back, remove `results_for_approval` and `approval_results`. Saved files stay readable.
