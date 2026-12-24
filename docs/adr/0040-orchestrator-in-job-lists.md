# ADR-0040 Show the orchestrator chat with its jobs

- **Date** 2026-12-24
- **Status** Accepted
- **Decider** User
- **Changes** ADR-0022: Gemini sessions are now readable.

## Context

The orchestrator is the chat in Claude Code, Codex or Antigravity that starts Relay jobs. It is not a Relay job, so the dashboard and the extension did not show it. The user could not see which jobs belong together or what the chat did between them.

Facts found on 2026-12-24:

- Each host gives its session ID to the shell commands of its agent: `CLAUDE_CODE_SESSION_ID`, `CODEX_THREAD_ID` and `ANTIGRAVITY_CONVERSATION_ID`. A live test with Claude Code, codex-cli 0.177.4 and agy 1.6.3 confirmed each one.
- Antigravity also gives `ANTIGRAVITY_ROOT_CONVERSATION_ID`. A subagent has its own conversation, and the root is the chat of the user.
- Antigravity writes a readable `transcript.jsonl`. Its tool results have no call ID. In 676 of 676 turns, the results followed the calls in the same order and number.

## Decision

1. **Link.** A new job stores `host_session_id`. The runner reads only the variables of the job's `host_provider`, because a nested CLI inherits the variables of the outer one. The value must be a UUID.
2. **Group.** The dashboard and the extension show the jobs of one chat under an "Orchestrator" row. Jobs without a link stay single.
3. **Activity on request.** The dashboard loads the latest 400 steps of the chat only when the user opens the section (`part=host-trace`). It shows the model's messages and its tool calls. It does not show the user's messages or reasoning text. Relay stores no copy.
4. **No session ID in the browser.** The page gets a hash that groups the jobs. The server finds the transcript through the job record, so the browser cannot ask for another chat.
5. **User-started jobs have no orchestrator.** The dashboard command panel and the extension remove the session variables before they start the runner. If a chat opened the dashboard, that chat did not start the job.
6. **Gemini reader.** `job_trace.py` reads Antigravity transcripts for jobs and chats. It counts the readable `thinking` text and never returns it (ADR-0022, point 4).

## Alternatives rejected

- *A job record for each chat.* A chat has no start, end, check or result that the runner controls. It would change the counts, the metrics and the cost totals.
- *Find the chat by time and folder.* Two chats can work in one folder at the same time.
- *Show every chat on the computer.* Chats without Relay jobs are not Relay activity.
- *Copy the transcript to the cache.* It makes more copies of tool output, which can contain file content.

## Consequences

- Anyone who can open the local dashboard URL on this computer can read the activity of a linked chat.
- Jobs from before this change have no link. A chat without jobs does not show. A job without a host provider has no link.
- Relay does not know if a chat is still open, so the row shows the number of active jobs and not a chat status.
- The variable names and transcript formats belong to each host and can change. Then new jobs have no group, or the section shows a reason.
- **Rollback:** remove `host_session.py`, the `host-trace` part and the group rows. Old records keep an unused optional field.
