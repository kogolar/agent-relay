"""Routing, controlled comparisons and local workflow integration tests."""
from contextlib import redirect_stdout
from http.client import HTTPConnection
import io
import json
from pathlib import Path
import sys
from threading import Thread
from unittest.mock import patch

import dashboard
import orchestrator_job as oj
from job_state import Job
from performance import benchmark_path, evidence
from routing import capabilities
import test_execution


class WorkflowTests(test_execution.ExecutionFixture):
    def manifest(self, data: object) -> str:
        path = self.repo.parent / "fixture.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return str(path)

    def dispatch(self, code: str = "pass") -> list[str]:
        return ["--task-type", "coding", "--allow-provider", "claude", "--prompt", "fixture",
                "--cwd", str(self.repo), "--verify-json", json.dumps([sys.executable, "-c", code])]

    def test_policies_risk_and_capabilities(self) -> None:
        self.install_codex_fixture(10)
        common = ("route", "--task-type", "coding", "--allow-provider", "claude", "--allow-provider", "codex")
        self.assertEqual(self.cli(*common)["selected"]["model"], "claude-sonnet-5-5")
        self.assertEqual(self.cli(*common, "--routing-policy", "economy")["selected"]["model"], "claude-haiku-5-5")
        self.assertEqual(self.cli(*common, "--routing-policy", "quality")["selected"]["model"], "claude-opus-5-5")
        self.assertEqual(self.cli(*common, "--risk", "high")["selected"]["effort"], "high")
        self.assertEqual(self.cli(*common, "--require-capability", "images")["selected"]["provider"], "codex")
        self.cli("plan", *self.dispatch(), "--model", "claude-sonnet-5-5", "--require-capability", "images",
                 expected=2)
        self.assertIn("cost_cap", self.cli("capabilities")["claude-sonnet-5-5"]["features"])
        details = capabilities("gpt-6.2-sol", {"models": {"gpt-6.2-sol": {"supported_efforts": ["low", "high"]}}})
        self.assertEqual(details["supported_efforts"], ["high"])
        self.assertEqual(details["effort_source"], "local_cache")

    def test_extreme_preserves_specialty_and_supported_retry(self) -> None:
        route = self.cli("route", "--task-type", "ui_prototype", "--complexity", "extreme",
                         "--allow-provider", "gemini")
        self.assertEqual(route["selected"]["model"], "gemini-4-carbon")
        with patch.object(oj, "select_gemini_backend", return_value=("agy", sys.executable)):
            plan = self.cli("plan", *self.dispatch(), "--allow-provider", "gemini", "--complexity", "extreme",
                            "--max-attempts", "3")
        self.assertEqual(plan["plan"][-1], ["gemini", "gemini-4-carbon", "high"])
        self.assertEqual(oj.infer_task("gemini-4-carbon"), "security_long_context")
        self.cli("route", "--task-type", "security_review", expected=2)
        review = self.cli("route", "--task-type", "security_review", "--author-provider", "claude")
        self.assertNotIn("claude", [c["provider"] for c in review["fallback_chain"]])

    def test_benchmark_previews_and_runs_at_one_commit(self) -> None:
        self.install_codex_fixture(10)
        cases = [{"prompt": f"case {i}", "verify": ["test", "-f", "codex-started"]} for i in range(5)]
        args = ["benchmark", "--task-type", "coding", "--allow-provider", "claude", "--allow-provider", "codex",
                "--models", "claude-sonnet-5-5,gpt-6.2-sol", "--efforts", "medium",
                "--suite", self.manifest(cases), "--cwd", str(self.repo)]
        self.assertEqual(self.cli(*args)["runs"], 10)
        self.assertFalse(self.cache.exists())
        report = self.cli(*args, "--execute")
        self.assertEqual(report["status"], "complete")
        self.assertEqual(len({trial["cwd"] for trial in report["trials"]}), 10)
        self.assertEqual((self.repo / "app.py").read_text(), "initial")
        self.assertEqual(self.cli("metrics"), [])
        self.assertEqual(self.cli("performance"), [])
        key = report["benchmark_id"]
        self.assertNotIn("case 0", benchmark_path(key).read_text())
        self.assertEqual(self.cli("plan", *self.dispatch(), "--allow-provider", "codex",
                                  "--benchmark-id", key)["plan"][0][0], "codex")
        self.assertEqual(self.cli("plan", *self.dispatch(), "--benchmark-id", key)["plan"][0][0], "claude")
        with self.assertRaises(ValueError):
            evidence(key, "tests_fast", "standard", "standard")
        report["cases"] = 4
        for row in report["summary"]:
            row["jobs"] = 4
        benchmark_path(key).write_text(json.dumps(report))
        self.assertFalse(evidence(key, "coding", "standard", "standard"))

    def test_validate_entire_benchmark_before_launch(self) -> None:
        args = ["benchmark", "--task-type", "coding", "--allow-provider", "claude", "--execute",
                "--models", "claude-sonnet-5-5,gpt-6.2-sol", "--cwd", str(self.repo)]
        case = {"prompt": "edit", "verify": ["true"]}
        for suite in ([case], [case, case], [case, {"prompt": "ok", "verify": "false"}]):
            self.cli(*args, "--suite", self.manifest(suite), expected=2)
        self.assertFalse(self.cache.exists())

    def test_performance_includes_supervisor_decision(self) -> None:
        result = self.cli("dispatch", *self.dispatch())
        self.assertIsNone(self.cli("performance")[0]["acceptance_rate"])
        self.cli("accept", result["job_id"])
        row = self.cli("performance")[0]
        self.assertEqual(row["acceptance_rate"], 1)
        self.assertEqual(row["mean_tokens"], 18)
        self.assertEqual(row["cost_per_accepted_job_usd"], 0.2)
        self.assertGreaterEqual(row["p95_seconds"], row["median_seconds"])

    def test_parallel_task_policy_and_review(self) -> None:
        specs = [{"id": "coding", "task_type": "coding", "provider": "claude",
                  "routing_policy": "economy", "prompt": "edit"},
                 {"id": "review", "depends_on": ["coding"], "task_type": "review",
                  "provider": "codex", "author_provider": "claude", "prompt": "check"}]
        report = self.cli("parallel", "--dry-run", "--jobs-json", json.dumps(specs))
        self.assertEqual(report["jobs"][0]["model"], "claude-haiku-5-5")
        self.assertEqual(report["jobs"][1]["depends_on"], ["coding"])
        self.assertIn("read-only", report["jobs"][1]["cmd"])
        specs[1]["author_provider"] = "codex"
        self.cli("parallel", "--dry-run", "--jobs-json", json.dumps(specs), expected=2)

    def test_interrupted_benchmark_cannot_influence_routing(self) -> None:
        path = self.manifest([{"prompt": "stop", "verify": ["true"]}])
        report = self.cli("benchmark", "--execute", "--task-type", "coding", "--suite", path,
                          "--models", "claude-sonnet-5-5", "--allow-provider", "claude",
                          "--cwd", str(self.repo), expected=1)
        self.assertEqual(report["status"], "incomplete")
        self.assertEqual(len(report["trials"]), 1)
        with self.assertRaises(ValueError):
            evidence(report["benchmark_id"], "coding", "standard", "standard")

    def test_capability_is_preserved_in_handoff(self) -> None:
        result = self.cli("dispatch", *self.dispatch(), "--prompt", "partial", "--allow-provider", "codex",
                          "--risk", "high", "--require-capability", "cost_cap", expected=1)
        path = result["worker"]["handoff_file"]
        packet = json.loads(Path(path).read_text())
        self.assertEqual(packet["risk"], "high")
        self.assertEqual(packet["required"], ["cost_cap"])
        self.assertEqual(packet["suggested_fallbacks"], [])
        self.cli("handoff", path, "--provider", "codex", "--model", "gpt-6.2-sol", "--dry-run", expected=2)

    def test_graph_validation_precedes_launch(self) -> None:
        for specs in ([{"id": "a", "depends_on": ["b"]}], [{"id": "a"}, {"id": "a"}],
                      [{"id": "a", "depends_on": ["b"]}, {"id": "b", "depends_on": ["a"]}]):
            self.cli("parallel", "--jobs-json", json.dumps([dict(s, prompt="edit") for s in specs]),
                     "--default-cwd", str(self.repo), expected=2)
        self.assertFalse(self.cache.exists())

    def test_dependency_order_and_skip_propagation(self) -> None:
        specs = [{"id": "last", "depends_on": ["bad"]}, {"id": "bad", "depends_on": ["first"]},
                 {"id": "first"}, {"id": "other"}]
        launched = []

        def run(**kwargs):
            launched.append(kwargs["prompt"])
            ok = kwargs["prompt"] != "bad"
            return int(not ok), {"ok": ok, "provider": "claude"}

        with patch.object(oj, "execute_single_run", side_effect=run):
            report = self.cli("parallel", "--max-workers", "1", "--jobs-json",
                              json.dumps([dict(s, prompt=s["id"]) for s in specs]), expected=1)
        self.assertLess(launched.index("first"), launched.index("bad"))
        self.assertIn("other", launched)
        self.assertNotIn("last", launched)
        self.assertEqual(report["jobs"][0]["blocked_by"], ["bad"])

    def test_context_is_bounded_and_not_reinjected(self) -> None:
        path = self.manifest({"files": ["app.py", "app.py"], "acceptance": ["unique condition"]})
        args = self.dispatch("from pathlib import Path; assert Path('app.py').read_text() == 'high'")
        with patch.object(oj, "execute_single_run", wraps=oj.execute_single_run) as execute:
            self.cli("dispatch", *args, "--context-file", path, "--max-attempts", "2")
        prompts = [call.kwargs["prompt"] for call in execute.call_args_list]
        self.assertEqual(prompts[0].count("app.py"), 1)
        self.assertNotIn("unique condition", prompts[1])
        self.assertNotIn("unique condition", json.dumps(self.cli("jobs")))
        self.cli("plan", *args, "--context-file", self.manifest({"files": "bad"}), expected=2)

    def test_baseline_compares_actual_worktree_without_relaxing_checks(self) -> None:
        code = ("from pathlib import Path; a=Path('app.py').read_text(); "
                "print('FAIL: test_old' if a=='initial' else 'FAIL: test_new'); raise SystemExit(1)")
        result = self.cli("dispatch", *self.dispatch(code), "--worktree", "baseline", "--baseline", expected=1)
        self.assertFalse(result["verified"])
        self.assertEqual(result["baseline"]["failed_tests"], ["test_old"])
        comparison = result["attempts"][0]["comparison"]
        self.assertEqual(comparison["added"], ["test_new"])
        self.assertEqual(comparison["resolved"], ["test_old"])

    def test_baseline_setup_failure_stops_worker(self) -> None:
        result = self.cli("dispatch", *self.dispatch("raise SystemExit(2)"), "--baseline", expected=1)
        self.assertEqual(result["attempts"], [])
        self.assertEqual(result["stop_reason"], "verification_setup")
        self.assertEqual((self.repo / "app.py").read_text(), "initial")

    def test_dashboards_use_local_metadata_only(self) -> None:
        self.cli("dispatch", *self.dispatch(), "--prompt", "private-marker")
        page = self.repo.parent / "report.html"
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(oj.main(["dashboard"]), 0)
            self.assertEqual(oj.main(["dashboard", "--html", str(page)]), 0)
        self.assertIn("For review 1", out.getvalue())
        report = page.read_text()
        self.assertIn("claude-sonnet-5-5", report)
        self.assertNotIn("private-marker", report)
        self.assertNotIn(str(self.repo), report)
        self.cli("dashboard", "--html", str(page), expected=2)
        view = dashboard.snapshot(5, {"<test>": {}})
        self.assertIn("&lt;test&gt;", dashboard.html_report(view))

    def test_live_dashboard_follows_existing_jobs(self) -> None:
        legacy = Job(task="coding")
        with legacy.track():
            legacy.update("running", provider="claude", model="legacy-model")
            legacy.data.pop("activity")
            legacy.path.write_text(json.dumps(legacy.data), encoding="utf-8")
            with dashboard.live_server(1, dict) as server:
                serving = Thread(target=server.serve_forever)
                serving.start()
                try:
                    def get(path: str, **headers: str) -> tuple[int, str]:
                        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                        try:
                            connection.request("GET", path, headers=headers)
                            response = connection.getresponse()
                            return response.status, response.read().decode()
                        finally:
                            connection.close()

                    status, page = get("/")
                    self.assertEqual(status, 200)
                    self.assertIn("Activity log", page)
                    self.assertIn('<option value="">Loading jobs…</option>', page)
                    self.assertEqual(get("/api/dashboard", Host="other.example")[0], 403)
                    self.assertEqual(get("/api/dashboard", Origin="https://other.example")[0], 403)
                    self.assertEqual(get("/api/dashboard", **{"Sec-Fetch-Site": "cross-site"})[0], 403)
                    self.assertEqual(get("/api/dashboard?job=../job.json")[0], 404)
                    self.assertEqual(get("/../job.json")[0], 404)
                    before = json.loads(get("/api/dashboard")[1])
                    self.assertEqual(before["activity"][legacy.key][0]["status"], "running")

                    job = Job(task="coding", prompt="fixture-private-prompt")
                    with job.track():
                        job.update("running", phase="worker", stdout="fixture-private-output")
                        job.update("verifying", phase="verification")
                        job.update("retry_pending")
                        job.update("running", phase="worker")
                        job.update("verifying", phase="verification")
                        job.update("awaiting_acceptance")
                    during = json.loads(get("/api/dashboard")[1])
                    self.assertEqual(during["rows"][0][0], legacy.key)

                    legacy.update("cancelled")
                    status, payload = get(f"/api/dashboard?job={legacy.key}")
                    self.assertEqual(status, 200)
                    after = json.loads(payload)
                    self.assertEqual(after["rows"][0][0], job.key)
                    self.assertEqual(after["followed"][0], legacy.key)
                    self.assertEqual(after["activity"][legacy.key][-1]["status"], "cancelled")
                    self.assertEqual([event["status"] for event in after["activity"][job.key]],
                                     ["planned", "running", "verifying", "retry_pending",
                                      "running", "verifying", "awaiting_acceptance"])
                    self.assertNotIn("fixture-private", payload)
                finally:
                    server.shutdown()
                    serving.join()
