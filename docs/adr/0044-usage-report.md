# ADR-0044 Calculate one usage report in the runner

- **Date** 2026-12-24
- **Status** Accepted. [ADR-0051](0051-regular-quota-checks.md) replaces the rule against regular quota checks.
- **Decider** Claude
- **Related** [ADR-0003](0003-dashboard-records.md), [ADR-0011](0011-token-cost-estimates.md), [ADR-0043](0043-cached-input-estimates.md)

## Context

Users want to see how much each model, task and project costs, and what they can do to pay less. The data is in the job records. The dashboard, the extension and an agent in a terminal all need the same numbers. The runner reads the live quota before a dispatch, but it did not keep the result.

## Decision

1. `usage_stats.py` makes one report from the job records. The `usage` command, the dashboard and the extension show this report. They do not calculate totals.
2. The report never replaces an unknown cost with zero. It counts the attempts with an unknown cost and shows them next to the total.
3. `usage_insights.py` gives advice with fixed rules. It makes no model request. Each tip names the jobs that caused it. A tip about a cheaper model needs enough checked jobs of the same task for both models.
4. Each quota read adds one row to `quota/<provider>.jsonl`. A file keeps at most 6000 rows. The rows contain the window name, the percentage and the times. They contain no account data. (Amended 2026-12-25: [ADR-0051](0051-regular-quota-checks.md) adds regular reads.) A live read occurs only before a dispatch, or when the user selects **Check quota now** or runs `quota`.
5. The charts are in `usage_view.js` and `usage_view.css`, next to the runner. The dashboard page includes them. The extension loads the files from the folder of its active runner, so a report and its charts have the same version. A strict content security policy applies in both places.
6. `plan` and `dispatch --dry-run` add a forecast for each planned model: the median cost, the 90% cost and the median time of earlier jobs with the same model and effort. The forecast names its basis. With fewer than 3 such jobs, there is no forecast.

## Alternatives rejected

- A database. The job records are the source of truth, and a report from a few hundred records takes less than one second.
- A chart library. It adds a dependency and a content security risk, and the page needs only bars and lines.
- Calculations in the dashboard page and in the extension. Two copies of the same rule become different with time.
- A model that writes the advice. It costs money and its result can change on each run.
- Regular quota checks in the background. They would use the sign-in of the user without a request.

## Why

One report with one set of rules keeps the three views equal. It keeps the runner as the authority and uses only the Python standard library.

## Consequences

The report reads all job records on each request. The extension reads it at most every 10 seconds. If a user deletes job records, their cost is no longer in the report. The extension needs runner 1.18.0 for these views, and shows a message with an older runner. To roll back, remove the command, the tab and the views. The `quota/` folder can remain or be deleted.
