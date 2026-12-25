# Architecture decision records

| ADR | Title | Status | Date |
| --- | --- | --- | --- |
| [0001](0001-provider-quota-checks.md) | Check provider quota before launch | Accepted | 2026-12-14 |
| [0002](0002-dashboard-controls.md) | Operate jobs from the local dashboard | Accepted | 2026-12-14 |
| [0003](0003-dashboard-records.md) | Browse local orchestrator records | Accepted | 2026-12-14 |
| [0004](0004-dashboard-settings.md) | Dashboard settings | Accepted | 2026-12-14 |
| [0005](0005-dashboard-task-models.md) | Dashboard model preferences by task | Accepted | 2026-12-14 |
| [0006](0006-dashboard-worker-models.md) | Dashboard worker model defaults | Accepted | 2026-12-14 |
| [0007](0007-job-lifecycle.md) | Local job lifecycle | Accepted | 2026-12-14 |
| [0008](0008-live-dashboard.md) | Live job dashboard | Accepted | 2026-12-14 |
| [0009](0009-local-workflows.md) | Local workflow coordination | Accepted | 2026-12-14 |
| [0010](0010-routing-evidence.md) | Routing evidence | Accepted | 2026-12-14 |
| [0011](0011-token-cost-estimates.md) | Estimate model costs from recorded tokens | Accepted | 2026-12-14 |
| [0012](0012-vscode-cli-integration.md) | Use the Python CLI for the VS Code extension | Accepted | 2026-12-15 |
| [0013](0013-vscode-extension-job-updates.md) | VS Code extension: how it learns about job changes | Accepted | 2026-12-16 |
| [0014](0014-vscode-extension-excluded-options.md) | VS Code extension: runner options left out on purpose | Accepted | 2026-12-16 |
| [0015](0015-bundle-runner-in-extension.md) | VS Code extension: bundle the runner, and keep the cache compatible | Accepted | 2026-12-16 |
| [0016](0016-rename-to-agent-relay.md) | Rename the project to Relay (agent-relay) | Accepted | 2026-12-16 |
| [0017](0017-vscode-extension-host-provider.md) | VS Code extension: host provider settings | Accepted | 2026-12-16 |
| [0018](0018-gemini-host-outside-antigravity.md) | Gemini host outside Antigravity | Accepted | 2026-12-16 |
| [0019](0019-workflow-upstream-results.md) | Pass structured upstream results between workflow jobs | Accepted | 2026-12-16 |
| [0020](0020-verified-code-inheritance.md) | Start a workflow job from a verified snapshot of its prerequisite | Accepted | 2026-12-16 |
| [0021](0021-user-guide.md) | One user guide for GitHub and the dashboard | Accepted | 2026-12-17 |
| [0022](0022-dashboard-job-text.md) | Show prompts, answers, work traces and handoffs in the dashboard | Accepted | 2026-12-18 |
| [0023](0023-workflow-step-gates.md) | Gate workflow steps with checks, and recheck earlier checks along a base_from chain | Proposed | 2026-12-20 |
| [0024](0024-runner-checked-facts.md) | Give base_from consumers runner-checked facts, and add optional result fields | Proposed | 2026-12-20 |
| [0025](0025-manual-checks-and-step-approval.md) | Carry manual checks to the summary, and let a workflow step wait for the user's approval | Proposed | 2026-12-20 |
| [0026](0026-workflow-step-retries.md) | Retry a workflow step when its own check fails | Proposed | 2026-12-20 |
| [0027](0027-explicit-skip-check.md) | Explicitly skip a dispatch check | Accepted | 2026-12-21 |
| [0028](0028-worktree-transfer.md) | Inspect and transfer Relay worktree changes in VS Code | Accepted | 2026-12-21 |
| [0031](0031-workflow-budget.md) | Reserve a dollar budget across a workflow | Accepted | 2026-12-21 |
| [0035](0035-windows-routing.md) | Windows routing and preflight | Accepted | 2026-12-21 |
| [0036](0036-workflow-path-guards.md) | Enforce workflow step path rules | Accepted | 2026-12-21 |
| [0037](0037-failure-output-in-retries.md) | Send redacted check output to a retry | Accepted | 2026-12-23 |
| [0038](0038-failure-diagnosis.md) | Diagnose a repeated check failure before the last attempt | Accepted | 2026-12-23 |
| [0039](0039-plan-critical-and-hard-jobs.md) | Plan critical and hard jobs before the coder starts | Accepted | 2026-12-23 |
| [0040](0040-orchestrator-in-job-lists.md) | Show the orchestrator chat with its jobs | Accepted | 2026-12-24 |
| [0041](0041-worktree-cleanup.md) | Remove selected worktrees of finished jobs | Accepted | 2026-12-22 |
| [0042](0042-workflow-restart.md) | Restart a workflow from verified snapshots | Accepted | 2026-12-22 |
| [0043](0043-cached-input-estimates.md) | Use the cached input price in cost estimates | Accepted | 2026-12-24 |
| [0044](0044-usage-report.md) | Calculate one usage report in the runner | Accepted | 2026-12-24 |
| [0045](0045-open-decisions.md) | Find open decisions in the runner | Accepted | 2026-12-24 |
| [0046](0046-gemini-tool-denials.md) | Report tools that headless agy denied | Accepted | 2026-12-24 |
| [0047](0047-results-at-the-approval-gate.md) | Show producer results while a step waits for approval | Accepted | 2026-12-24 |
| [0048](0048-cost-of-resumed-runs.md) | Count only the run in the cost of a resumed session | Accepted | 2026-12-24 |
| [0049](0049-saved-failure-options.md) | Save the check output and failure review options | Accepted | 2026-12-24 |
| [0050](0050-claude-quota-reads.md) | Read Claude quota with the usage command | Accepted | 2026-12-24 |
| [0051](0051-regular-quota-checks.md) | Check the quota at a regular interval | Accepted | 2026-12-25 |
| [0052](0052-chats-outside-relay.md) | Count the chats outside Relay from the local logs | Accepted | 2026-12-25 |
