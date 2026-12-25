#!/usr/bin/env bash
set -euo pipefail

extension_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
repo_dir="$(dirname "$extension_dir")"
code_cli="${1:-code}"
test_dir="$(mktemp -d)"
trap 'rm -rf "$test_dir"' EXIT
mkdir -p "$test_dir/workspace" "$test_dir/profile/User" "$test_dir/extensions"
git -C "$test_dir/workspace" init -q

python3 - "$test_dir" "$repo_dir" <<'PY'
import json
from pathlib import Path
import sys

test_dir, repo = map(Path, sys.argv[1:])
settings = {
    # A regular check would contact the real providers.
    "agentRelay.quotaCheckMinutes": 0,
    "agentRelay.dailySpendAlertUsd": 1,
    "agentRelay.dailySpendAlertIncludesChats": True,
    "agentRelay.runnerPath": str(repo / "skills/agent-relay/scripts/orchestrator_job.py"),
    "agentRelay.pythonPath": sys.executable,
    "telemetry.telemetryLevel": "off",
    "update.mode": "none",
    "extensions.autoCheckUpdates": False,
    "extensions.autoUpdate": False,
    "workbench.startupEditor": "none",
}
(test_dir / "profile/User/settings.json").write_text(json.dumps(settings))
worker = test_dir / "claude"
worker.write_text(f"#!{sys.executable}\n" + """
import json
from pathlib import Path
import sys
import time

if sys.argv[-1].strip().endswith("hold"):
    time.sleep(95)
Path("changed.txt").write_text("verified")
print(json.dumps({"session_id": "local-smoke", "num_turns": 2, "result": "done"}))
""")
worker.chmod(0o700)
PY

export AGY_ORCHESTRATOR_CACHE_DIR="$test_dir/cache"
export AGY_ORCHESTRATOR_HOST_PROVIDER=
export CLAUDE_BIN="$test_dir/claude"
export CODEX_BIN="$test_dir/codex-unavailable"
export AGY_BIN="$test_dir/agy-unavailable"
# The usage report must read the chats of the test, not the real ones.
export CLAUDE_CONFIG_DIR="$test_dir/claude-home"
export CODEX_HOME="$test_dir/codex-home"

python3 - "$test_dir" <<'PY'
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys

test_dir = Path(sys.argv[1]).resolve()
jobs = test_dir / "cache/jobs"
workspace = test_dir / "workspace"
git = ["git", "-c", "user.name=smoke", "-c", "user.email=smoke@example.com"]
subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "start"], cwd=workspace, check=True)
(test_dir / "cache/worktrees").mkdir(parents=True)
subprocess.run(
    [*git, "worktree", "add", "-q", "--detach", str(test_dir / "cache/worktrees/check_API")],
    cwd=workspace, check=True)
jobs.mkdir(parents=True)
job_id = "1" * 32
started = "2026-01-01T10:00:00+00:00"
record = {
    "version": 1,
    "job_id": job_id,
    "workflow_id": "2" * 32,
    "step_id": "check_API",
    "depends_on": ["build_API"],
    "results_from": ["build_API"],
    "cwd": str(test_dir / "cache/worktrees/check_API"),
    "origin_cwd": str(test_dir / "workspace"),
    "task": "tests_fast",
    "status": "skipped",
    "stop_reason": "result_invalid",
    "blocked_by": ["build_API"],
    "started_at": started,
    "activity": [{"status": "skipped", "at": started}],
    "attempts": [],
    "changed_files": ["?? changed.txt"],
}
(jobs / f"{job_id}.json").write_text(json.dumps(record), encoding="utf-8")
# A forged record: its folder is in the workspace repository, but not in the cache worktree folder.
forged_id = "3" * 32
forged = {**record, "job_id": forged_id, "step_id": "forged", "cwd": str(workspace / "forged")}
(jobs / f"{forged_id}.json").write_text(json.dumps(forged), encoding="utf-8")
linked_id = "4" * 32
linked = {"version": 1, "job_id": linked_id, "task": "run", "role": "planner", "status": "completed",
          "cwd": str(workspace), "started_at": started, "attempts": [], "host_provider": "claude",
          "host_session_id": "11111111-2222-4333-8444-555555555555"}
(jobs / f"{linked_id}.json").write_text(json.dumps(linked), encoding="utf-8")
chats = test_dir / "claude-home/projects/work"
chats.mkdir(parents=True)
(chats / "chat.jsonl").write_text(json.dumps({
    "type": "assistant", "sessionId": "chat", "entrypoint": "cli", "timestamp": datetime.now(timezone.utc).isoformat(),
    "message": {"id": "m1", "model": "claude-opus-5-6", "usage": {"output_tokens": 100_000}}}) + "\n", encoding="utf-8")
PY

for phase in restricted start cancel; do
    launch_args=(--proxy-server=http://127.0.0.1:9)
    # Test Restricted Mode first. Permit execution only in the isolated test profile.
    if [[ "$phase" != restricted ]]; then
        launch_args+=(--disable-workspace-trust)
    fi
    launch_failed=0
    env -u ELECTRON_RUN_AS_NODE ORCHESTRATOR_EXTENSION_TEST_PHASE="$phase" "$code_cli" \
        --user-data-dir "$test_dir/profile" --extensions-dir "$test_dir/extensions" \
        --wait --disable-extensions --skip-welcome --skip-release-notes --disable-telemetry \
        "${launch_args[@]}" \
        --extensionDevelopmentPath="$extension_dir" \
        --extensionTestsPath="$extension_dir/test/extension-host.js" "$test_dir/workspace" || launch_failed=$?
    if [[ "$launch_failed" != 0 || ! -f "$test_dir/cache/$phase-ok" ]]; then
        echo "VS Code did not complete the $phase test." >&2
        if [[ -f "$test_dir/cache/smoke-error.txt" ]]; then
            cat "$test_dir/cache/smoke-error.txt" >&2
        fi
        exit 1
    fi
done
