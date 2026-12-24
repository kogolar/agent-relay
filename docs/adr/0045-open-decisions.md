# ADR-0045 Find open decisions in the runner

- **Date** 2026-12-24
- **Status** Accepted
- **Decider** Claude
- **Related** [ADR-0002](0002-dashboard-controls.md), [ADR-0044](0044-usage-report.md)

## Context

A job can wait for its user in three ways: a workflow step waits for approval, a finished job waits for a review, or a stopped job can be recovered. The dashboard showed only reviews in its own group. A workflow step has a time limit, so a user who does not see it loses the steps that depend on it. The extension had no list for this.

## Decision

1. `attention.py` in the runner classifies each job as `approve_step`, `review`, `recover`, or nothing.
2. The order is: steps that wait for approval, with the earliest limit first. Then stopped jobs, with the newest first. Then reviews, with the newest first.
3. A stopped job is in the list for 3 days. A stopped job that already has a newer recovery job is not in the list.
4. The `jobs` command gives the result with each job. The dashboard (**Needs action**) and the extension (**Needs Action**) use the order of the runner.
5. The extension can accept or reject several reviewed jobs together. It sends one runner command for each job, so the runner checks each job again.

## Alternatives rejected

- Rules in each user interface. The dashboard and the extension would show different lists.
- Automatic acceptance of a job with a passed check. A check does not replace the review of the user.
- A new saved field in the job record. The state is known from the existing fields, and a saved copy can become old.

## Why

The runner knows the workflow, the time limit and the recovery links. The user sees one list with the most urgent item first.

## Consequences

An old stopped job leaves the list without an action. It stays in the job list. To change the 3 days, edit `RECOVER_DAYS`. To roll back, remove the module and the two views.
