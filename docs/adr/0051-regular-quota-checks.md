# ADR-0051 Check the quota at a regular interval

- **Date** 2026-12-25
- **Status** Accepted
- **Decider** The user asked for regular checks with a default of 3 minutes, and for used quota on the page. Claude chose the design.
- **Related** [ADR-0044](0044-usage-report.md), [ADR-0050](0050-claude-quota-reads.md)

## Context

ADR-0044 permitted a quota read only before a launch or when the user asked for one. The usage page then showed old values. A read costs no tokens.

## Decision

1. The dashboard process and each VS Code window read the quota at an interval. The default is 3 minutes. 0 means that only the user starts a check.
2. `--quota-check-minutes` in `settings.json` holds the interval. The Settings tab, the selector next to the quota and `quota --save-interval` change it. The VS Code setting `agentRelay.quotaCheckMinutes` comes first in VS Code, as the other extension settings do.
3. `quota/checked.json` holds the start time of the last check. A lock permits one check at a time. A regular check runs only if the interval passed since the last check of any process.
4. A regular check that repeats the same balance replaces the last row in the history. The first row stays, so the chart does not change.
5. The pages show the used part of each window. The saved rows and the JSON keep `remaining_percent`, because older runners read the same files.

## Alternatives rejected

- A timer in the dashboard page. It stops when the browser suspends the tab, and each open tab has its own timer.
- A separate background service. It needs an installer and continues when no Relay view is open.
- Two separate intervals for the dashboard and VS Code without a shared time. Both would check, and the providers would get twice the requests.

## Consequences

- Relay uses the sign-in of the user without a request for each check. The user can turn this off.
- Each check starts one short process for each provider.
- An open dashboard continues to check when no browser shows it.
- To roll back, set the interval to 0, or remove the timers in `dashboard.py` and `usage.js`.
