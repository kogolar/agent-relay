# ADR-0038 Diagnose a repeated check failure before the last attempt

- **Date** 2026-12-23
- **Status** Accepted
- **Decider** The user proposed a review of the failed job before the next attempt. Claude chose the design, and the user approved the plan.
- **Plan** [2026-12-23-failure-output-and-diagnosis](../superpowers/plans/2026-12-23-failure-output-and-diagnosis.md)

## Context

- A retry gets the check output ([ADR-0037](0037-failure-output-in-retries.md)). This is sufficient for a simple error, but not for a worker that has a wrong idea and repeats it.
- A worker that sees only a failed check can change a correct test to make the check pass.

## Decision

1. **Opt-in.** `dispatch --diagnose-failures`, or `"diagnose_failures": true` in the jobs object. It needs three attempts. In a workflow it applies only to steps with `max_attempts` 3. `dispatch` needs two allowed providers.
2. **Time.** One review, after attempt 2 fails and before attempt 3. It applies to `verification_failed`, `repeated_failure` and `upstream_check_failed`.
3. **Reviewer.** A read-only run on the `review` route, from a provider different from that of the failed attempt. It gets the redacted task, the check note, the redacted check output (unless `failure_output` is off), the names of the files that the attempts changed, and a limited, redacted diff without secret paths. The diff does not show new files that Git does not track. The reviewer can read them in the tree.
4. **Verdict.** `code` starts attempt 3 with the diagnosis. The others stop the job: `test` gives `diagnosis_test_wrong`, `task` gives `diagnosis_task_unclear`, and `environment` gives `diagnosis_environment`.
5. **No usable answer.** If no reviewer is available, or it fails, or its answer is not valid, the job continues as if the option were off. A rate limit of the reviewer does not start a cooldown, because that could block attempt 3.
6. **Proof.** Only the check command can verify the work. A verdict cannot.
7. **Limits.** The reviewer is a child job. A cancel or a time limit of the parent stops it. It has at most 900 seconds. Its cost and tokens count against the limits of the job, the step and the workflow. It is not an attempt, and it is not in the metrics of the parent. If the provider reports no cost, the runner uses the estimated cost. Unknown usage counts as 0 for the job and step limits, and the result shows it as unknown. The workflow budget charges the reservation of the step for unknown usage, as it does for attempts.
8. **Storage.** The result of the command has the full diagnosis. The job record has only the status, the verdict, the child job, the model and the usage. The child job does not save its prompt, its answer, a session, a cooldown or a handoff packet.

## Alternatives rejected

- *A review after every failure.* It adds a paid run to failures that the error output alone can correct.
- *A reviewer from the same provider.* It is less independent, and the runner already refuses it for reviews.
- *A reviewer that edits the code.* Then no independent model checks the edit, and two workers change the same tree.
- *With a dollar limit, only a reviewer that supports cost caps.* Only Claude supports them, and a dollar limit also needs Claude workers. Then no independent reviewer could exist.

## Why

The first retry stays cheap. The review runs only when a worker is stuck, and it can stop the job when more code changes cannot help.

## Consequences

- A job can cost three attempts and one review.
- The verdict can be wrong. A wrong `test`, `task` or `environment` verdict stops a job that attempt 3 could correct. The user can use `retry` or `recover`.
- The runner checks the limits after the review, so one review can go past a dollar or token limit. A limit still stops attempt 3.
- The options need a runner newer than 1.13.0. Older runners reject them.
