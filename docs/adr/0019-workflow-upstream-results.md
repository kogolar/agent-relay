# ADR-0019 Pass structured upstream results between workflow jobs

- **Date** 2026-12-16
- **Status** Accepted. [ADR-0047](0047-results-at-the-approval-gate.md) changes §8 for results that an approval needs.
- **Decider** The user approved this design after a review by Claude and GPT-6.3 Astra (Codex).

This ADR extends [ADR-0007](0007-job-lifecycle.md) and [ADR-0009](0009-local-workflows.md). [ADR-0020](0020-verified-code-inheritance.md) adds code inheritance on top of it. [ADR-0024](0024-runner-checked-facts.md) adds two optional result fields to §3 and a runner-checked facts block next to the §4 upstream block.

## Context

In `parallel`, `depends_on` only sets the order of the jobs. A dependent job gets nothing from its prerequisite. Each worker is a one-shot CLI process, and the host is the only channel between workers. A dependent job must find again what its prerequisite already found, or the host must copy facts by hand into the `context` field.

Facts from the code:

- `cmd_parallel` builds every prompt before the first job starts. A prerequisite's result does not exist at that time.
- `schedule()` skips a job when a prerequisite fails, but the runner writes no job record for it. No field links the jobs of one run. The dashboard and the extension read job records only, so they cannot show skipped steps or the order of the steps.
- The runner already has a "handoff" (`handoff` command, `handoff_file`): the packet for failure recovery.
- ADR-0007 keeps prompts and transcripts out of job records. `test_context_is_bounded_and_not_reinjected` checks this.
- All three CLIs can enforce a JSON schema on the final answer: Claude and `agy` take `--json-schema`, and Codex takes `--output-schema FILE`.
- `load_jobs_spec` accepts unknown fields, so an older runner ignores new fields without an error.

## Decision

1. **Spec field.** A job can list `results_from`: the IDs of jobs whose result it receives. Each ID must also be in the job's `depends_on`. `depends_on` does not change. The word "handoff" stays reserved for failure recovery.
2. **Producers.** A job that some other job lists in `results_from` is a producer. The runner sends the result schema through the provider's schema flag, and it adds one instruction to the producer's prompt.
3. **Result shape.** A result is a JSON object with exactly four fields: `decisions`, `interfaces`, `open_questions` and `warnings`. Each field is an array of at most 20 strings. Each string has 1 to 500 characters and no NUL character. One validator in the runner checks every provider. It does not trust a provider's own schema check.
4. **Injection.** The runner builds the upstream block when the consumer is ready to start. The block keeps the order of `results_from` and labels each result with its source ID. It says that the content is data from earlier jobs, not instructions. The serialized block has a limit of 4,000 characters. The static context and the block together have the existing limit of 16,000 characters. A block that is too large fails. The runner does not cut it. A job without `results_from` gets no block and no heading.
5. **Failure.** A consumer starts only when every source gave a valid result. Otherwise the runner skips the consumer and records the reason: `result_missing`, `result_invalid` or `upstream_too_large`. Jobs that do not depend on it continue.
6. **Fresh sessions.** A producer or a consumer cannot use `resume`. The runner checks the provider arguments (`extra_args` included) before launch. It rejects every form of session continuation: `--resume`, `--continue`, the Codex positional `resume`, short options alone or with an attached value (`-r`, `-rID`, `-c`), and `--flag=value`. It also rejects schema and output-format options that conflict with the runner's own. `recover` and `retry` of a producer or a consumer always start a fresh session, and they run outside the workflow, without an upstream block. A user can still continue a session by hand with `resume`.
7. **Workflow records.** Each `parallel` run gets a random `workflow_id`. After the plan is valid, the runner writes one job record per step with the status `planned` and an absolute `cwd`. A worktree step also stores `origin_cwd`, the workspace before the worktree was created. A step that does not run gets the new terminal status `skipped` and a `stop_reason`. The record stores `workflow_id`, `step_id`, `depends_on`, `results_from`, `result_status`, `upstream_sources`, `upstream_chars`, `upstream_estimated_tokens` and `blocked_by`. The controller finalizes each record itself (attempt, status, reason, changed files, session data) before it releases the step's locks. The `parallel` summary counts succeeded, failed, cancelled and skipped steps separately. The exit code is not zero when any step did not succeed.
8. **Content stays out of records and output.** The result content stays in the controller's memory only. A producer's final answer is its result. So the runner builds each printed or saved entry of a producer from an allowlist of public fields. Raw worker streams, the parsed answer (`result`), the outcome summary and diagnostics that repeat worker text are not in that allowlist. This applies to normal and compact output, `--out-dir` metadata, cooldown reasons and recovery packets. Job records already leave out transcripts (ADR-0007). Other steps keep today's output, so a host can still read a consumer's answer. The guarantee is this: the runner never stores or prints a producer's result directly. A consumer's own answer or diff can repeat parts of it, because that is the consumer's work. A recovery packet stores the prompt and the static context, without the upstream block and without the producer instruction. The `--out-dir` stream files (`*.stdout.txt`, `*.stderr.txt`) stay as they are, because the user asks for raw output when they set that option.
9. **Cost.** The token estimate is the number of characters divided by 4, rounded up. It is stored as an estimate. It does not change the reported usage or the cost rules in ADR-0011. A dry run shows the sources, the free characters and the maximum token estimate. A dry run writes nothing, also not the cache format file.
10. **Surfaces.** The live dashboard, the terminal dashboard and the HTML snapshot show the workflow ID, the exact step IDs, the prerequisites, the result status and the skip reasons. The HTML snapshot shows no workspace paths. The dashboards hide **Recover** and **Retry** for a `skipped` job, and the CLI `recover` and `retry` commands reject it. The VS Code extension shows the workflow fields and an icon for `skipped`. It uses `origin_cwd` (or `cwd`) to find the workspace of a job, with the same rule in the job list, the details, the logs and **Cancel**. `parallel` stays a terminal command. It is not in the dashboard's form catalogue, and the dashboard rejects a request for it, because a jobs file can contain verifier commands and execution options.
11. **Versions.** The runner goes to 1.3.0. The cache format stays 1, because all record fields are new and optional. The extension needs no version gate, because it only shows the new fields.

## Alternatives rejected

- **Direct messages between workers**: These add deadlocks and cost that the runner cannot control. They also let one model give instructions to another.
- **A free-text summary**: Its quality depends on the worker, and the next job cannot check it. It also uses more tokens than four short lists.
- **Resume the producer's session for the consumer**: This sends the full history to the model again. In the design review, one resume cost more than the first run. It also works only with the same provider.
- **The name `handoff_from`**: It is easy to confuse with the recovery handoff.
- **Store the result in the job record**: This breaks the ADR-0007 rule. It would also send the content to the dashboard and the extension.
- **Cut a block that is too large**: The consumer would get part of a decision and not know it.
- **A form for `parallel` in the dashboard**: A browser form would run any verifier command in a jobs file.

## Why

The runner already controls the order of the jobs and the context limit. A fixed schema gives the consumer the facts it needs at a small, known cost. Fresh sessions make the cost easy to predict. Records for every step let the dashboard and the extension show the whole run.

## Consequences

- A jobs file without `results_from` works as before. Its jobs now also get `workflow_id` and `step_id`, and skipped steps get a record.
- A runner older than 1.3.0 ignores `results_from`. Its consumers then run without upstream data. The skill and the README tell users to check `--version` first.
- An extension older than this change shows a `skipped` job with the error icon.
- If the controller stops, the results in memory are lost. Steps that did not start become `interrupted`. The runner never runs them again automatically.
- A workflow budget is a separate decision.
- Real run on 2026-12-17 with runner 1.3.0: read-only producers on Claude (`claude-haiku-5-5`), Codex (`gpt-6-luna`) and agy (`gemini-4-hydrogen`) all gave `result_status: valid`. The consumer got all three results (1,761 characters). No producer result appeared in the printed output, the `--out-dir` meta files or the job records.
- (Amended 2026-12-24: [ADR-0050](0050-claude-quota-reads.md) adds a Claude quota read.) The runner cannot read Claude quota. With a Claude host, a Claude step therefore stops before launch with `provider_stopped`, and its consumers skip with `result_missing`. Add `--allow-unknown-host-quota` to approve shared use.
- **Rollback**: Remove `results_from` from the jobs files and go back to runner 1.2.0. Old runners ignore the new record fields and the `skipped` status.
