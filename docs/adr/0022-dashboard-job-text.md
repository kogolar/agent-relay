# ADR-0022 Show prompts, answers, work traces and handoffs in the dashboard

- **Date** 2026-12-18
- **Status** Accepted
- **Decider** User
- **Changed by** ADR-0040: Gemini sessions are now readable. [ADR-0047](0047-results-at-the-approval-gate.md): Relay saves a producer result that an approval needs.
- **Changes** ADR-0007 (prompts out of job history) and ADR-0003 (handoff content out of the dashboard). ADR-0019 point 8 stays as it is.

## Context

The job details in the live dashboard showed status, routing, usage and checks. They did not show what the job was asked to do or what it answered. The user asked for the prompt, the outcome, the reasoning chain and the other available data.

Facts found in the data:

- Job records hold no prompt, answer or transcript (ADR-0007). The runner has the prompt and the final answer (`outcome.summary`) in memory, but it does not save them.
- `jobs` output goes to the VS Code extension and to the supervising AI. Text in job records adds tokens to the host's context.
- The Claude and Codex session transcripts are on disk and can be found through `session_id`. They hold the tool calls and the model's messages. 102 of the 102 Claude and Codex jobs on the user's computer had a readable transcript.
- No provider stores readable reasoning. Claude thinking blocks are empty with a signature. Codex reasoning is encrypted, and its summary is empty. Gemini (Antigravity) stores sessions as binary blobs in SQLite.

## Decision

1. **Saved text, apart from the record.** The runner saves the prompt and the final answer in `job-text/<job_id>.json` in the cache. The job record and `jobs` output never contain them. Only the dashboard reads the file, for the selected job. Each text is cut at 20 000 characters, and the file says when this happened. The saved prompt is the task as the user gave it, without guardrails, skills, retry notes or upstream blocks. The answer comes from the last attempt that gave one, and the file records that attempt number.
2. **A switch.** `--record-job-text` and `--no-record-job-text` control saving for `run`, `resume`, `unblock`, `handoff`, `parallel`, `review` and `dispatch`. The dashboard setting "Save prompts and answers" sets the default. The default is on. Benchmark trials follow the saved setting. `recover` and `retry` follow the original job. The job record stores `record_job_text`, so the dashboard can say why a job has no text.
3. **Producer results stay private.** A workflow producer gets its prompt saved, but not its answer. Its answer is its result, and ADR-0019 point 8 keeps that out of every record. The file says `answer_withheld: workflow_result`.
4. **Work trace on request.** The dashboard reads the work trace from the provider's transcript only when the user opens the section (`GET /api/job-extra?job=<id>&part=trace`). It shows the model's messages and each tool call with its input and output, cut to short lengths, up to 400 steps. It shows the number of hidden reasoning steps. It never shows or stores reasoning text. It reads only `CLAUDE_CONFIG_DIR/projects/*/<id>.jsonl` and `CODEX_HOME/sessions/*/*/*/rollout-*-<id>.jsonl`, for a session ID that is a UUID. Gemini jobs show a reason instead.
5. **Handoff packet on request.** The dashboard shows the original prompt, the changed files, the diff (cut at 50 000 characters) and the suggested fallbacks of a handoff packet (`part=handoff`). It reads the packet only if it is a plain file in the cache's `handoffs` folder.
6. **Changed files and output files.** The dashboard shows `changed_files` as a list. For `parallel --out-dir`, the job record stores the paths of the stdout and stderr files. The dashboard shows the paths and does not read the files.
7. The new route has the same Host, Origin and `Sec-Fetch-Site` checks as `/api/dashboard`. The server still listens only on 127.0.0.1.

## Alternatives rejected

- **Text in the job record**: `jobs` output, the extension and the host's context would carry every prompt and answer.
- **No new storage, read everything from transcripts**: Gemini jobs and jobs without a transcript would show nothing. Workflow steps would still need their own rule.
- **Show reasoning**: The providers do not store readable reasoning.
- **Copy transcripts into the cache**: It makes more copies of tool output, which can contain file content.

## Consequences

- The cache holds one more file per job. Cache format stays 1, because all fields and files are new and optional. Earlier runners ignore the `job-text` folder.
- Old jobs show "This job ran before Relay saved prompts and answers". Their work trace still works when the transcript exists.
- The trace reader depends on private transcript formats. A CLI update can change them. The reader skips lines it cannot read, and it reports a reason when it finds no transcript.
- Prompts, answers, tool output and diffs are visible to anyone who can open the local dashboard URL on this computer. Turn off "Save prompts and answers" to stop saving. The trace and the handoff read files that already exist.
- To roll back, remove the `job-text` writes, the `/api/job-extra` route and the new dashboard sections. Delete the `job-text` folder in the cache.
