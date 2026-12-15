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
    "modelOrchestrator.runnerPath": str(repo / "skills/model-orchestrator/scripts/orchestrator_job.py"),
    "modelOrchestrator.pythonPath": sys.executable,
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

for phase in restricted start cancel; do
    launch_args=(--proxy-server=http://127.0.0.1:9)
    # Test Restricted Mode first. Permit execution only in the isolated test profile.
    if [[ "$phase" != restricted ]]; then
        launch_args+=(--disable-workspace-trust)
    fi
    env -u ELECTRON_RUN_AS_NODE ORCHESTRATOR_EXTENSION_TEST_PHASE="$phase" "$code_cli" \
        --user-data-dir "$test_dir/profile" --extensions-dir "$test_dir/extensions" \
        --wait --disable-extensions --skip-welcome --skip-release-notes --disable-telemetry \
        "${launch_args[@]}" \
        --extensionDevelopmentPath="$extension_dir" \
        --extensionTestsPath="$extension_dir/test/extension-host.js" "$test_dir/workspace"
    if [[ ! -f "$test_dir/cache/$phase-ok" ]]; then
        echo "VS Code did not complete the $phase test." >&2
        exit 1
    fi
done
