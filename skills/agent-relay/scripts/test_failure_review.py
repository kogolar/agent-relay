"""Failure reviews with real worker and reviewer processes (fake CLIs), in dispatch and in a workflow step."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import orchestrator_job as oj
import test_execution

ANSWER = {"verdict": "code", "cause": "cause-marker", "evidence": "app.py:1", "fix": "Use minus."}
WORKER = """
import json, os, sys
from pathlib import Path
base = Path(os.environ["REVIEW_TEST_DIR"])
run = len(list(base.glob("worker-*"))) + 1
(base / f"worker-{run}").write_text(sys.argv[-1])
exec((base / "worker.py").read_text())
# Claude Code reports the cost of the whole session, so a resumed run adds to the earlier runs.
total = Path(__file__).with_name("cost-" + Path.cwd().name)
cost = 0.2 + (float(total.read_text()) if "--resume" in sys.argv and total.exists() else 0)
total.write_text(str(cost))
print(json.dumps({"session_id": "local", "num_turns": 2, "total_cost_usd": cost, "result": "done",
                  "usage": {"input_tokens": 10, "output_tokens": 3}}))
"""
REVIEWER = """
import json, os, sys
from pathlib import Path
base = Path(os.environ["REVIEW_TEST_DIR"])
def answer(text):
    print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": text}}))
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 7, "output_tokens": 2}}))
if sys.argv[1] == "app-server":
    for line in sys.stdin:
        request = json.loads(line)
        if "id" in request:
            limits = {"rateLimits": {"primary": {"usedPercent": 1, "windowDurationMins": 300}}}
            print(json.dumps({"id": request["id"], "result": {} if request["method"] == "initialize" else limits}), flush=True)
elif "--output-schema" in sys.argv:
    schema = json.loads(Path(sys.argv[sys.argv.index("--output-schema") + 1]).read_text())
    (base / "review").write_text(json.dumps({"argv": sys.argv[1:], "schema": schema}))
    exec((base / "reviewer.py").read_text())
else:
    (base / f"worker-{len(list(base.glob('worker-*'))) + 1}").write_text(sys.argv[-1])
    answer("done")
"""
FAIL = "import time; print('output-marker', time.time_ns()); raise SystemExit(1)"


class FailureReviewTests(test_execution.ExecutionFixture):
    def setUp(self) -> None:
        super().setUp()
        self.base = self.repo.parent / "review-test"
        self.base.mkdir()
        for name, body in (("claude", WORKER), ("codex", REVIEWER)):
            path = self.repo.parent / name
            path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
            path.chmod(0o700)
        env = patch.dict(os.environ, {"REVIEW_TEST_DIR": str(self.base), "CODEX_BIN": str(self.repo.parent / "codex")})
        env.start()
        self.addCleanup(env.stop)
        self.worker("Path('app.py').write_text(f'edit {run}')")
        self.reviewer(f"answer({json.dumps(ANSWER)!r})")

    def worker(self, code: str) -> None:
        (self.base / "worker.py").write_text(code, encoding="utf-8")

    def reviewer(self, code: str) -> None:
        (self.base / "reviewer.py").write_text(code, encoding="utf-8")

    def run_loop(self, loop: str, *extra: str, step: dict | None = None, jobs: dict | None = None, check: str = FAIL,
                 last: str = "claude") -> dict:
        """Run three attempts and return the dispatch result or the row of the step."""
        verify = [sys.executable, "-c", check]
        models = {"claude": next(name for name, info in oj.MODEL_CATALOG.items() if info["provider"] == "claude"),
                  "codex": "gpt-6.2-sol"}

        def plan(args, *_):
            args.selection = []
            return [(name, models[name], "medium") for name in ("claude", "claude", last)]

        if loop == "dispatch":
            argv = ["dispatch", "--allow-provider", "claude", "--allow-provider", "codex", "--task-type", "coding",
                    "--prompt", "task-marker", "--cwd", str(self.repo), "--verify-json", json.dumps(verify),
                    "--max-attempts", "3", "--diagnose-failures", *extra]
        else:
            spec = {"diagnose_failures": True, "max_attempts": {"a": 3}, **(jobs or {}),
                    "jobs": [{"id": "a", "prompt": "task-marker", "verify": verify, **(step or {})}]}
            argv = ["parallel", "--provider", "claude", "--default-cwd", str(self.repo), "--jobs-json", json.dumps(spec)]
        out, err = io.StringIO(), io.StringIO()
        with patch.object(oj, "dispatch_plan", side_effect=plan), redirect_stdout(out), redirect_stderr(err):
            code = oj.main(argv)
        self.assertIn(code, (0, 1), err.getvalue())
        report = json.loads(out.getvalue())
        self.report = report
        return report if loop == "dispatch" else report["jobs"][0]

    def loops(self):
        for loop in ("dispatch", "workflow"):
            with self.subTest(loop=loop):
                self.git("checkout", "--", ".")
                for path in [*self.base.glob("worker-*"), *self.base.glob("review")]:
                    path.unlink()
                yield loop

    def review_prompt(self) -> str:
        return json.loads((self.base / "review").read_text())["argv"][-1]

    def assert_no_text_in_state(self) -> None:
        for path in self.cache.rglob("*"):
            if path.is_file():
                text = path.read_text(encoding="utf-8", errors="replace")
                for marker in ("output-marker", "cause-marker"):
                    self.assertNotIn(marker, text, path)

    def test_diagnosis_reaches_the_last_worker(self) -> None:
        for loop in self.loops():
            result = self.run_loop(loop)
            self.assertEqual((len(result["attempts"]), result["diagnosis"]["verdict"]), (3, "code"))
            self.assertIn("cause-marker", (self.base / "worker-3").read_text())
            review = json.loads((self.base / "review").read_text())
            self.assertEqual(review["schema"], oj.DIAGNOSIS_SCHEMA)
            self.assertIn("read-only", review["argv"])
            self.assertIn("output-marker", review["argv"][-1])
            self.assert_no_text_in_state()

    def test_diagnosis_runs_in_the_worktree_that_its_parent_owns(self) -> None:
        for loop in self.loops():
            extra = ("--worktree", "fixture") if loop == "dispatch" else ()
            result = self.run_loop(loop, *extra, step={"worktree": "fixture"})
            self.assertEqual(result["diagnosis"].get("verdict"), "code", result["diagnosis"])

    def test_too_few_routes_give_a_warning(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        argv = ["dispatch", "--allow-provider", "claude", "--allow-provider", "codex", "--task-type", "coding",
                "--prompt", "x", "--cwd", str(self.repo), "--verify-json", '["true"]', "--max-attempts", "3",
                "--diagnose-failures", "--dry-run"]
        for routes, warned in ((2, True), (3, False)):
            def plan(args, *_):
                args.selection = []
                return [("codex", "gpt-6.2-sol", "medium")] * routes

            with self.subTest(routes=routes), patch.object(oj, "dispatch_plan", side_effect=plan), \
                    redirect_stdout(out), redirect_stderr(err):
                err.truncate(0)
                self.assertEqual(oj.main(argv), 0)
                self.assertEqual("no failure review can run" in err.getvalue(), warned)

    def test_reviewer_sees_the_edits_of_all_attempts(self) -> None:
        self.worker("Path('app.py').write_text('first-edit') if run == 1 else None")
        for loop in self.loops():
            self.run_loop(loop)
            self.assertIn("    app.py", self.review_prompt())
            self.assertIn("+first-edit", self.review_prompt())

    def test_text_that_is_not_utf8_does_not_stop_the_job(self) -> None:
        self.worker("Path('app.py').write_bytes(b'caf\\xe9 %d' % run)")
        for loop in self.loops():
            result = self.run_loop(loop)
            self.assertEqual((len(result["attempts"]), result["diagnosis"]["status"]), (3, "completed"))

    def test_failed_reviewer_does_not_change_the_job(self) -> None:
        for body in ("sys.exit(1)", "answer('no JSON')",
                     "print('output-marker HTTP 429 Too Many Requests: rate limit exceeded'); sys.exit(1)"):
            self.reviewer(body)
            for loop in self.loops():
                with self.subTest(body=body):
                    result = self.run_loop(loop)
                    self.assertEqual((len(result["attempts"]), result["stop_reason"], result["diagnosis"]["status"]),
                                     (3, "verification_failed", "failed"))
                    self.assert_no_text_in_state()

    def test_rate_limit_of_the_reviewer_does_not_block_the_last_attempt(self) -> None:
        self.reviewer("print('HTTP 429 Too Many Requests: rate limit exceeded', file=sys.stderr); sys.exit(1)")
        result = self.run_loop("dispatch", last="codex")
        self.assertEqual([row["provider"] for row in result["attempts"]], ["claude", "claude", "codex"])

    def test_dollar_limit_uses_the_estimated_cost_of_the_reviewer(self) -> None:
        self.reviewer(f"answer({json.dumps(ANSWER)!r})")
        for loop in self.loops():
            result = self.run_loop(loop, "--max-job-cost-usd", "5", step={"max_budget_usd": 5},
                                   jobs={"workflow_budget_usd": 5})
            self.assertEqual((len(result["attempts"]), result["diagnosis"]["status"]), (3, "completed"))
            self.assertGreater(result["diagnosis"]["usage"]["estimated_cost_usd"], 0)
        self.assertGreater(self.report["workflow_budget_charge_usd"], 0.6)

    def test_estimated_cost_of_the_reviewer_can_reach_the_limit(self) -> None:
        self.reviewer("print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': "
                      f"{json.dumps(ANSWER)!r}}}}}))\n"
                      "print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 9000000, 'output_tokens': 9000000}}))")
        for loop in self.loops():
            result = self.run_loop(loop, "--max-job-cost-usd", "1", step={"max_budget_usd": 1})
            self.assertEqual((len(result["attempts"]), result["stop_reason"]), (2, "budget_exceeded"))

    def test_unknown_usage_of_a_failed_reviewer_does_not_stop_the_job(self) -> None:
        self.reviewer("sys.exit(1)")
        result = self.run_loop("dispatch", "--max-input-tokens", "100000", "--max-job-cost-usd", "5")
        self.assertEqual((len(result["attempts"]), result["stop_reason"]), (3, "verification_failed"))
        self.assertIsNone(result["diagnosis"]["usage"]["input_tokens"])


if __name__ == "__main__":
    unittest.main()
