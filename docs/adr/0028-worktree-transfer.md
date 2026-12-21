# ADR-0028 Inspect and transfer Relay worktree changes in VS Code

- **Date** 2026-12-21
- **Status** Accepted

## Context

ADR-0014 left out worktree jobs. ADR-0020 added a way to open a workflow worktree. Users need to start a worktree job, inspect its changes and transfer them to the original repository.

## Decision

The extension lets the user select **New Git worktree** in the job options. The runner records the original folder, base commit and input commit for a direct dispatch. For a finished job, it accepts a command to inspect a file. For a successful finished job, it also accepts the apply command.

The extension reads the current job record before each command. It validates the Relay cache worktree, the repository and the open workspace. The runner checks the job status, the Git worktree membership and the recorded commits. It takes the existing workspace locks on both trees. It uses the same temporary-index snapshot checks as a workflow to reject secret paths, moved HEAD, unmerged entries, submodule changes and unsafe links. It deletes the temporary snapshot ref when the command ends.

The extension displays UTF-8 files of at most 1 MiB in read-only virtual documents. It has no editor write access to the Relay worktree. The Git patch contains all changes from the recorded base, including binary files and new files. A conflict makes Git apply reject the patch. The command does not create branch commits or modify the real index. Users still review and commit the transferred files with their usual Git tools.

## Consequences

Open the original repository root in VS Code for these actions. Jobs that lack recorded commits must use **Open Worktree**. Review the current worktree before applying it. In a chain, transfer only the last worktree to obtain all inherited changes. Do not apply a workflow worktree while a worker still uses it. The patch can contain subsequent worktree edits, so a transfer does not certify verification. The file-diff command cannot show a binary file as text. It can still transfer it.
