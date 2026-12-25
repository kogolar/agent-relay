# ADR-0052 Count the chats outside Relay from the local logs

- **Date** 2026-12-25
- **Status** Accepted
- **Decider** User
- **Related** [Issue #69](https://github.com/kogolar/agent-relay/issues/69), [ADR-0043](0043-cached-input-estimates.md), [ADR-0044](0044-usage-report.md), [ADR-0048](0048-cost-of-resumed-runs.md)

## Context

The usage report showed only Relay jobs, but the views did not say so. A user who follows the daily spending saw only a part of it. Claude Code and Codex write the token counts of each request to local logs. These logs also hold prompts and answers.

## Decision

1. Each view names what an amount covers, and says that it is a value at API prices.
2. `chat_usage.py` reads the logs of Claude Code and Codex. It keeps only times, models, token counts, session IDs and folders. The report holds only totals for each day and model.
3. An index, `chat-usage.json` in the cache, saves the counts and the position in each log. A later report reads only new lines. The counts stay when a CLI deletes a log.
4. Each request gets its own price, because a long or fast request costs more. The base prices come from `models.json`. The factors for the cache and for long requests are in `chat_usage.py`, with links to the price pages.
5. Chats are a separate section. They never change the totals or the advice of Relay jobs. The daily spend alert of the extension includes them only if the user turns this on ([Issue #70](https://github.com/kogolar/agent-relay/issues/70)).
6. A session is a Relay worker if a job record, a session file or its parent session names it. A headless session also counts as a worker if it ran in a Relay worktree, or in the folder of a job during that job.
7. The setting **Count chats outside Relay** is on by default. With off, Relay does not open the logs.

## Alternatives rejected

- Only name the scope. The user still does not know the daily spending.
- Read all logs for each report. The logs can have a size of 1 GB, and the extension asks every 10 seconds.
- Add the chats to the job totals. A chat has no task, check or result, so the advice and the cost of a job would be wrong.
- Read the agy conversations. Their format is not documented.

## Consequences

The logs have no stable format. If a CLI changes it, the chats can be too low until the reader changes. The day of a request uses the time zone of the computer when Relay read the log. A worker that stopped without a result has an unknown cost, and it is in neither part. If a job record is deleted, the cost of its session is in neither part. If the user continues a Relay session by hand, that use is also not counted. To roll back, remove `chat_usage.py` and its calls, and delete `chat-usage.json`.
