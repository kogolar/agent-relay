# ADR-0048 Count only the run in the cost of a resumed session

- **Date** 2026-12-24
- **Status** Accepted
- **Decider** Claude
- **Related** [ADR-0011](0011-token-cost-estimates.md), [ADR-0043](0043-cached-input-estimates.md), [ADR-0044](0044-usage-report.md)

## Context

The CLIs count from the start of a session. When Relay resumes a session, the CLI reports the earlier runs again. The runner saved this total as the usage of the new run, so each resume added the earlier runs one more time. In the records that we checked, about 15% of the runs were resumed, and the reported total was 39% too high. We compared the records with the session logs of Claude Code and Codex, and made three short requests with agy.

| CLI | Counts for the whole session | Counts for the run |
|---|---|---|
| Claude Code | cost | tokens |
| Codex | tokens | none |
| agy | tokens | none |

## Decision

1. The runner saves the totals of a session in its session file as `usage_totals`. A resumed run saves only the difference, and its record gets `usage_scope: "run"`.
2. A total that is lower than the saved total means that the CLI started a new count. The runner then uses the reported value.
3. `recent_jobs` corrects the older records of resumed runs when it reads them. It subtracts the earlier runs of the same session. The files do not change.
4. If the records of the earlier runs are not available, the cost of the resumed run is unknown. The report counts it as unknown.

## Alternatives rejected

- Calculate the difference only when a report is made. A deleted record would then change the cost of a later run, and the budget of a retry would still count the earlier run two times.
- Change the old records. A rule at read time gives the same result and has no migration risk.

## Consequences

The cost of a day is the sum of its runs. A cost limit for retries counts each run one time. The files in `metrics/` have no session, so the tables that read them (`metrics`, and **Usage** and **Measurements** in the dashboard) keep the high values for old resumed runs. Records from runners before 1.18.0 do not have the uncached input of some Gemini runs, so those estimates are a little too low. To roll back, remove `session_usage.py` and its calls.
