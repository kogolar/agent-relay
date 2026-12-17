# ADR-0020 Start a workflow job from a verified snapshot of its prerequisite

- **Date** 2026-12-16
- **Status** Accepted. The snapshot tests in the plan pass (Task 10 of [the plan](../superpowers/plans/2026-12-16-workflow-upstream-results.md)).
- **Decider** The user approved this design after a review by Claude and GPT-6.3 Astra (Codex).

This ADR builds on [ADR-0019](0019-workflow-upstream-results.md). It changes one consequence of [ADR-0009](0009-local-workflows.md) and answers an open point in [ADR-0014](0014-vscode-extension-excluded-options.md).

## Context

ADR-0019 passes facts between jobs, but not code. When job B builds on the code of job A, B starts at `HEAD` and cannot see A's edits. A text description of the code can be wrong.

Facts from the code:

- `prepare_tree` can start a worktree at any commit, but only benchmarks use this today.
- Workers leave their edits uncommitted in a detached worktree.
- In `parallel`, `ok` only means that the worker process ended without an error. Only `dispatch` runs a verifier.
- `git stash create` leaves out untracked files.
- The extension hides every job whose `cwd` is outside the open workspace. Worktrees are in the cache folder.

## Decision

1. **Spec fields.** A job can name one `base_from` job. That ID must also be in its `depends_on`. A job can have a `verify` argument array. It uses the same rules as `--verify-json`.
2. **Conditions.** The producer and the consumer must each have their own `worktree` label. Both must be in the same Git repository: the absolute path of `git rev-parse --git-common-dir` must be the same. The producer must have `verify`. A job can name only one `base_from`. The runner never merges two snapshots. Jobs without a worktree and jobs outside Git work as before.
3. **Base commit.** At the start of the run, the runner reads `HEAD` once for each repository that the run uses. Every worktree of the run that does not inherit code starts from the `base_commit` of its repository, not from a later `HEAD`. An inheriting worktree starts from its `input_commit` (point 4).
4. **Three commits per step.** Each worktree step stores `base_commit` (the commit pinned at the start), `input_commit` (the commit that its worktree starts from: the inherited snapshot, or `base_commit`) and, after a snapshot, `snapshot_commit`. A chain A → B → C works: B's `input_commit` is A's snapshot, and C's `input_commit` is B's snapshot.
5. **Snapshot.** When the producer ends, the runner builds a commit from the producer's worktree. First it checks the real index for unresolved conflicts and checks that `HEAD` equals the step's `input_commit`. Then it uses a temporary Git index (`GIT_INDEX_FILE`, `read-tree input_commit`, `add`, `write-tree`, `commit-tree -p input_commit`). The real index and `HEAD` of the worktree do not change. The snapshot keeps new files, deletions and executable modes. Git's ignore rules apply. Before it adds anything, the runner rejects the snapshot if a tracked or untracked path matches the secret patterns of `SECURITY.md` (`.env*` except `.env.example`, `.env.ai` and `.env.local`; private keys; keystores; service-account JSON). It also rejects a submodule change. After `write-tree`, it checks every symbolic link in the snapshot tree, not only the changed ones, and rejects the snapshot when a link (or a chain of links) resolves outside the worktree. It reads Git output with NUL separators. The commit uses the fixed author `Relay workflow <relay@localhost>`.
6. **Verification.** Every step with `verify` runs its check. For a producer, the runner creates a clean worktree at the snapshot commit and runs the check there. The check runs with the local user's permissions, as in `dispatch`. The step's record gets the check result (`verification_expected`, `verified`). The runner saves the step's metrics once, after the check. A failed check, a timeout or a cancellation marks the step as not successful before the runner looks at its dependents. The consumer starts only when the check passes. Otherwise the runner skips it with `stop_reason` `base_unverified` or `snapshot_rejected`. The runner keeps the failed worktrees for inspection.
7. **Consumer.** The runner creates the consumer's worktree with `prepare_tree(commit=input_commit)`. The consumer's record stores `base_from`, `base_commit`, `input_commit` and `origin_cwd`.
8. **Retention.** The runner keeps each snapshot under `refs/relay/workflows/<workflow_id>/<job_id>`. It uses the step's `job_id` (32 hexadecimal characters) and not the step ID, because some valid step IDs (`a..b`, `a.lock`) are not valid Git ref names. A worktree's `HEAD` keeps the commit after the ref is gone. At the end of the run, also after an error, the runner deletes only the refs under its own `workflow_id`.
9. **Integration.** The last consumer's worktree contains the whole chain of edits. The user integrates only that worktree. The runner does not merge anything into a branch.
10. **Extension.** The extension uses `origin_cwd` to show a worktree job in the workspace that started it. For a file in a worktree, it offers **Open Worktree** (a new window), and the user must select it. Before it opens a folder, the extension reads the job again by its ID and resolves real paths. It opens the folder only when `origin_cwd` is in an open workspace folder, and the target is exactly the root of a worktree that `git worktree list --porcelain` of the same repository lists, under the configured cache (`<cache>/worktrees/`). A subfolder of a worktree does not pass. It rejects any other path, including a symbolic link that leads out. It does not open a diff outside the workspace, so the path checks of ADR-0014 stay.
11. **Versions.** The runner goes to 1.4.0. A jobs file with `base_from` needs runner 1.4.0. Runner 1.3.0 rejects `base_from` and `verify` with an error. Runners older than 1.3.0 ignore both fields. The extension shows the new fields without a version gate.

## Alternatives rejected

- **`git stash create`**: It leaves out untracked files.
- **A commit on the producer's own `HEAD`**: This changes the producer's worktree while the user may still inspect it.
- **Bases from two prerequisites**: This needs a merge. ADR-0009 rejects automatic merges of changes that nobody reviewed.
- **Release the consumer on the worker's exit status**: The exit status does not show that the code works.
- **Show the diff of a worktree file in the current window**: The extension would open files outside the workspace. ADR-0014 rejects this.

## Why

The code is a more exact handoff than a description of the code. A verified snapshot keeps the safety rule of ADR-0009: the consumer never builds on code that failed its check. A fixed `base_commit` makes every step of a run start from the same code.

## Consequences

- ADR-0009 said: "A dependency does not merge worktrees." That stays true. A consumer with `base_from` starts from its producer's verified edits, but no merge happens.
- The producer's verifier can run code that the producer wrote, for example tests that it changed. Users must use a verifier they trust. The README and `SECURITY.md` say this, and they explain how long snapshots stay.
- Snapshots use disk space in the repository's object store until Git removes unreachable objects.
- Real run on 2026-12-17 with runner 1.4.0: a three-step chain in worktrees (A on Codex `gpt-6.2-sol`, B on agy `gemini-4-neon`, C on Codex). A and B passed `python3 -m unittest` in clean check worktrees. B started from A's snapshot, and C started from B's snapshot. C's worktree had the changes of all three steps. No ref stayed under `refs/relay/workflows/`. The extension listed all three steps under the origin workspace and opened only the real worktrees.
- The `parallel` output rows do not show `base_commit` and `input_commit`. The job records have them.
- **Rollback**: Remove `base_from` and `verify` from the jobs files and go back to runner 1.3.0. Delete any refs that interrupted runs left under `refs/relay/workflows/`.
