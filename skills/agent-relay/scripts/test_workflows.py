"""Routing, controlled comparisons and local workflow integration tests."""
from contextlib import redirect_stderr, redirect_stdout
from http.client import HTTPConnection
import io
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
from threading import Thread
from unittest.mock import patch

import dashboard
from dashboard_commands import CommandPanel, FormParser
from job_text import load_job_text
import orchestrator_job as oj
import orchestrator_settings as settings
import runtime_state
from job_state import Job, job_path, lock as job_lock
from runtime_state import atomic_json
from performance import benchmark_path, evidence
from routing import capabilities
import test_execution
from workflow import dependencies, producers, result_sources, compose_prompt, render_context, with_context
from workflow_facts import FACTS_HEADING, FACTS_LIMIT
from workflow_results import PRODUCER_INSTRUCTION, UNCHECKED_UPSTREAM_HEADING, render_upstream


# Passes when the worker has run at least twice in the tree.
PASS_SECOND = [sys.executable, "-c", "import sys; from pathlib import Path; "
               "sys.exit(0 if len(Path('count.txt').read_text().splitlines()) >= 2 else 1)"]


class WorkflowTests(test_execution.ExecutionFixture):
    def manifest(self, data: object) -> str:
        path = self.repo.parent / "fixture.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return str(path)

    def dispatch(self, code: str = "pass") -> list[str]:
        return ["--task-type", "coding", "--allow-provider", "claude", "--prompt", "fixture",
                "--cwd", str(self.repo), "--verify-json", json.dumps([sys.executable, "-c", code])]

    def advance_head(self) -> None:
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com",
                 "commit", "--allow-empty", "-m", "advance HEAD")

    def head(self, cwd: Path) -> str:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=cwd, text=True).strip()

    def cli_with_stderr(self, *args: str, expected: int = 0) -> tuple[dict, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = oj.main(list(args))
        self.assertEqual(rc, expected, f"stderr:\n{err.getvalue()}\nstdout:\n{out.getvalue()}")
        return (json.loads(out.getvalue()) if out.getvalue().strip() else {}), err.getvalue()

    def test_unknown_saved_fields_from_a_newer_runner_are_ignored(self) -> None:
        settings._warned_unknown.clear()
        atomic_json(self.cache / "settings.json", {"--routing-policy": "economy", "--future-a": "on",
                                                   "--future-b": 3})
        args = self.dispatch()
        plan, err = self.cli_with_stderr("plan", *args)
        self.assertEqual(plan["routing_policy"], "economy")
        self.assertEqual(err.count("Warning: Local settings have fields"), 1)
        self.assertIn("--future-a, --future-b", err)
        _, err = self.cli_with_stderr("plan", *args)
        self.assertNotIn("Warning: Local settings", err)
        self.assertEqual(settings.load(), {"--routing-policy": "economy"})
        with self.assertRaisesRegex(ValueError, "unknown field"):
            settings.save({"--future-a": "on"})
        atomic_json(self.cache / "settings.json", {"--routing-policy": "fast", "--future-a": "on"})
        with self.assertRaisesRegex(ValueError, "Local settings are invalid"):
            settings.load()

    def test_saved_settings_apply_to_cli_with_explicit_overrides(self) -> None:
        settings.save({"--allow-provider": ["claude", "codex"], "--host-provider": "codex",
                       "--host-reserve-percent": 42, "--routing-policy": "economy",
                       "--max-attempts": 2, "--timeout": 30, "--max-job-seconds": 20,
                       "--max-input-tokens": 100, "--max-output-tokens": 200,
                       "--max-job-cost-usd": 1.5, "--max-workers": 4, "--record-metrics": "off"})
        args = [value for index, value in enumerate(self.dispatch()) if index not in (2, 3)]
        plan = self.cli("plan", *args)
        self.assertEqual(plan["routing_policy"], "economy")
        self.assertEqual(plan["host_reserve_percent"], 42)
        self.assertEqual(plan["allowed_providers"], ["claude", "codex"])
        self.assertEqual(plan["limits"], {"input_tokens": 100, "output_tokens": 200, "cost_usd": 1.5})
        self.assertEqual(plan["max_job_seconds"], 20)

        plan = self.cli("plan", *args, "--allow-provider", "claude",
                        "--host-reserve-percent", "5", "--routing-policy", "quality")
        self.assertEqual(plan["host_reserve_percent"], 5)
        self.assertEqual(plan["allowed_providers"], ["claude"])
        self.assertEqual(plan["routing_policy"], "quality")
        with patch.dict("os.environ", {"AGY_ORCHESTRATOR_HOST_PROVIDER": "gemini"}):
            plan = self.cli("plan", *args, "--allow-provider", "claude")
            self.assertEqual(plan["host_provider"], "gemini")

        parallel = settings.parse_args(oj.build_parser(), ["parallel", "--no-record-metrics"])
        self.assertEqual(parallel.max_workers, 4)
        self.assertFalse(parallel.record_metrics)
        self.assertTrue(settings.parse_args(oj.build_parser(), ["parallel", "--record-metrics"]).record_metrics)
        self.assertEqual(self.cli("plan", *self.dispatch(), "--ignore-settings")["limits"], {})

    def test_saved_pin_accepts_an_explicit_effort_or_model(self) -> None:
        settings.save({"--model": "claude-sonnet-5-6", "--effort": "high"})
        self.assertEqual(self.cli("plan", *self.dispatch())["plan"],
                         [["claude", "claude-sonnet-5-6", "high"]])
        self.assertEqual(self.cli("plan", *self.dispatch(), "--effort", "medium")["plan"],
                         [["claude", "claude-sonnet-5-6", "medium"]])
        self.assertEqual(self.cli("plan", *self.dispatch(), "--model", "claude-haiku-5-5")["plan"],
                         [["claude", "claude-haiku-5-5", "medium"]])

    def test_saved_worker_preferences_reach_command_preview_and_cli(self) -> None:
        settings.save({"--claude-model": "claude-haiku-5-5", "--claude-effort": "high"})
        fields = {"--provider": "claude", "--prompt": "fixture", "--cwd": str(self.repo), "--wrap-json": True}
        panel = CommandPanel(oj.build_parser(parser_class=FormParser))
        argv, _ = panel.arguments("run", fields)
        self.assertIn("--model=claude-haiku-5-5", argv)
        self.assertIn("--effort=high", argv)
        self.assertEqual(self.cli(*argv)["model"], "claude-haiku-5-5")
        self.assertEqual((self.repo / "app.py").read_text(encoding="utf-8"), "high")

        direct = ("run", "--provider", "claude", "--prompt", "fixture", "--dry-run")
        self.assertEqual(self.cli(*direct)["effort"], "high")
        self.assertEqual(self.cli(*direct, "--model", "claude-sonnet-5-6")["effort"], "medium")
        self.assertEqual(self.cli(*direct, "--ignore-settings")["model"], "claude-sonnet-5-6")

        other, _ = panel.arguments("run", {**fields, "--provider": "codex"})
        self.assertFalse(any(flag.startswith(("--model=", "--effort=")) for flag in other))
        resumed, _ = panel.arguments("run", {**fields, "--resume": "existing"})
        self.assertFalse(any(flag.startswith(("--model=", "--effort=")) for flag in resumed))

    def test_model_settings_reject_incompatible_choices(self) -> None:
        for invalid in (
            {"--claude-model": "gpt-6.2-sol"},
            {"--claude-model": "claude-haiku-5-5", "--claude-effort": "max"},
            {"--model": "claude-haiku-5-5", "--effort": "max"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                settings.save(invalid)

    def test_task_model_preferences_apply_to_route_and_dispatch(self) -> None:
        settings.save({"--coding-model": "claude-opus-5-6", "--coding-effort": "high"})
        route = ("route", "--task-type", "coding", "--allow-provider", "claude")
        self.assertEqual(self.cli(*route)["selected"]["model"], "claude-opus-5-6")
        self.assertEqual(self.cli(*route, "--ignore-settings")["selected"]["model"], "claude-sonnet-5-6")
        self.assertEqual(self.cli("plan", *self.dispatch())["plan"],
                         [["claude", "claude-opus-5-6", "high"]])
        self.assertEqual(self.cli("dispatch", *self.dispatch(), "--dry-run")["plan"],
                         [["claude", "claude-opus-5-6", "high"]])
        self.assertEqual(self.cli("plan", *self.dispatch(), "--model", "claude-haiku-5-5")["plan"],
                         [["claude", "claude-haiku-5-5", "medium"]])
        self.assertEqual(self.cli("route", "--task-type", "scan_triage", "--allow-provider", "claude")
                         ["selected"]["model"], "claude-haiku-5-5")

    def test_task_model_preference_respects_routing_constraints(self) -> None:
        self.install_codex_fixture(10)
        settings.save({"--review-model": "claude-opus-5-6", "--review-effort": "high",
                       "--coding-model": "claude-fable-5-2", "--coding-effort": "max"})
        review = self.cli("route", "--task-type", "review", "--author-provider", "claude",
                          "--allow-provider", "codex")
        self.assertEqual(review["selected"]["provider"], "codex")
        self.assertNotIn("claude", [item["provider"] for item in review["fallback_chain"]])
        self.assertEqual(self.cli("plan", *self.dispatch(), "--complexity", "extreme")["plan"],
                         [["claude", "claude-fable-5-2", "max"]])
        self.assertEqual(self.cli("plan", *self.dispatch())["plan"],
                         [["claude", "claude-sonnet-5-6", "medium"]])

    def test_settings_provide_help_for_every_field_and_task(self) -> None:
        view = settings.view()
        fields = {field["name"]: field.get("description") for field in view["fields"]}
        roles = {role["task"]: role.get("description") for role in view["roles"]}
        self.assertTrue(all(fields.values()))
        self.assertTrue(all(roles.values()))
        self.assertIn("attempt", fields["--max-attempts"])
        self.assertIn("prefers other providers", fields["--host-provider"])
        for choice in ("Allowed providers", "Task roles", "Pinned dispatch model"):
            self.assertIn(choice, fields["--host-provider"])
        self.assertIn("provider", roles["security_review"])
        self.assertIn("independent", roles["review"])

    def test_policies_risk_and_capabilities(self) -> None:
        self.install_codex_fixture(10)
        common = ("route", "--task-type", "coding", "--allow-provider", "claude", "--allow-provider", "codex")
        self.assertEqual(self.cli(*common)["selected"]["model"], "claude-sonnet-5-6")
        self.assertEqual(self.cli(*common, "--routing-policy", "economy")["selected"]["model"], "claude-haiku-5-5")
        self.assertEqual(self.cli(*common, "--routing-policy", "quality")["selected"]["model"], "claude-opus-5-6")
        self.assertEqual(self.cli(*common, "--risk", "high")["selected"]["effort"], "high")
        self.assertEqual(self.cli(*common, "--require-capability", "images")["selected"]["provider"], "codex")
        self.cli("plan", *self.dispatch(), "--model", "claude-sonnet-5-6", "--require-capability", "images",
                 expected=2)
        self.assertIn("cost_cap", self.cli("capabilities")["claude-sonnet-5-6"]["features"])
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
                "--models", "claude-sonnet-5-6,gpt-6.2-sol", "--efforts", "medium",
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
                "--models", "claude-sonnet-5-6,gpt-6.2-sol", "--cwd", str(self.repo)]
        case = {"prompt": "edit", "verify": ["true"]}
        for suite in ([case], [case, case], [case, {"prompt": "ok", "verify": "false"}]):
            self.cli(*args, "--suite", self.manifest(suite), expected=2)
        self.assertFalse(self.cache.exists())

    def test_benchmark_commit_still_applies(self) -> None:
        base = self.head(self.repo)
        run = oj.execute_subprocess

        def move_head_after_first_worker(command, cwd, **kwargs):
            result = run(command, cwd, **kwargs)
            if kwargs.get("mark_as_worker") and self.head(self.repo) == base:
                self.advance_head()
            return result

        cases = [{"prompt": f"case {i}", "verify": ["true"]} for i in range(2)]
        with patch.object(oj, "execute_subprocess", side_effect=move_head_after_first_worker):
            report = self.cli("benchmark", "--task-type", "coding", "--allow-provider", "claude",
                              "--models", "claude-sonnet-5-6", "--efforts", "medium", "--suite", self.manifest(cases),
                              "--cwd", str(self.repo), "--execute")
        self.assertNotEqual(self.head(self.repo), base)
        self.assertEqual(report["commit"], base)
        self.assertEqual(len(report["trials"]), 2)
        for trial in report["trials"]:
            self.assertTrue(trial["verified"])
            self.assertEqual(self.head(Path(trial["cwd"])), base)
            self.assertEqual(oj.load_job(trial["job_id"])["benchmark_commit"], base)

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
                          "--models", "claude-sonnet-5-6", "--allow-provider", "claude",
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

    def reject_specs(self, specs: list[dict], message: str) -> None:
        err = io.StringIO()
        argv = ["parallel", "--jobs-json", json.dumps([{"prompt": "edit", **s} for s in specs]),
                "--default-cwd", str(self.repo)]
        with redirect_stdout(io.StringIO()), redirect_stderr(err), \
                patch.object(oj, "execute_single_run") as launch:
            self.assertEqual(oj.main(argv), 2)
        self.assertIn(message, err.getvalue())
        launch.assert_not_called()
        self.assertFalse(self.cache.exists())

    def test_results_from_must_be_direct_prerequisites(self) -> None:
        for consumer, message in (
            ({"results_from": ["a"]}, "depends_on"),
            ({"depends_on": ["a"], "results_from": ["missing"]}, "depends_on"),
            ({"depends_on": ["a"], "results_from": ["b"]}, "depends_on"),
            ({"depends_on": ["a"], "results_from": "a"}, "list of job IDs"),
            ({"depends_on": ["a"], "results_from": [1]}, "list of job IDs"),
            ({"depends_on": ["a"], "results_from": None}, "list of job IDs"),
        ):
            with self.subTest(consumer=consumer):
                self.reject_specs([{"id": "a"}, {"id": "b", **consumer}], message)

    def test_base_from_rules(self) -> None:
        self.git("init", str(self.repo.parent / "other"))
        producer = {"id": "a", "worktree": "producer", "verify": ["true"]}
        consumer = {"id": "b", "worktree": "consumer", "depends_on": ["a"], "base_from": "a"}
        checks = (
            ("missing dependency", {}, {"depends_on": []}, "depends_on"),
            ("indirect dependency", {}, {"depends_on": ["c"]}, "depends_on"),
            ("multiple bases", {}, {"base_from": ["a"]}, "base_from of b must be a job ID"),
            ("null base", {}, {"base_from": None}, "base_from of b must be a job ID"),
            ("consumer worktree", {}, {"worktree": None}, "Job b needs a worktree label"),
            ("producer worktree", {"worktree": None}, {}, "Job a needs a worktree label"),
            ("different repositories", {}, {"cwd": str(self.repo.parent / "other")}, "same Git repository"),
            ("outside Git", {"cwd": str(self.repo.parent)}, {"cwd": str(self.repo.parent)}, "same Git repository"),
            ("producer resume", {"resume": "local"}, {}, "Job a cannot use resume"),
            ("consumer resume", {}, {"resume": "local"}, "Job b cannot use resume"),
            ("producer flags", {"extra_args": ["--output-format=text"]}, {}, "--output-format=text"),
            ("consumer flags", {}, {"provider": "codex", "extra_args": ["resume", "local"]}, "resume"),
        )
        for name, producer_changes, consumer_changes, message in checks:
            with self.subTest(rule=name):
                self.reject_specs([{**producer, **producer_changes}, {**consumer, **consumer_changes},
                                   {"id": "c", "depends_on": ["a"]}], message)
        with self.subTest(rule="missing check"):
            self.reject_specs([{"id": "a", "worktree": "producer"}, consumer], "Job a needs verify")
        for argv in (None, "true", [], [False], [""], ["  "], ["bad\0arg"]):
            with self.subTest(verify=argv):
                self.reject_specs([{**producer, "verify": argv}, consumer], "non-empty JSON array")
        with self.subTest(rule="standalone verify in the shared workspace"):
            report = self.parallel([{"id": "a", "verify": ["true"]}], "--dry-run")
            self.assertEqual(report["jobs"][0]["serialized_workspace"], True)
        with self.subTest(rule="read-only verify without a worktree"):
            self.reject_specs([{"id": "a", "verify": ["true"], "restricted": True}], "cannot hold the workspace")
        with self.subTest(rule="verify with a worktree and resume"):
            self.reject_specs([{"id": "a", "worktree": "w", "verify": ["true"], "resume": "local"}],
                              "Job a cannot use resume with a worktree")
        with self.subTest(rule="standalone verify flags"):
            self.reject_specs([{**producer, "extra_args": ["--continue"]}], "--continue")
        with self.subTest(rule="valid linked worktree"):
            linked = self.repo.parent / "linked"
            self.git("worktree", "add", "--detach", str(linked))
            report = self.parallel([producer, {**consumer, "cwd": str(linked)}], "--dry-run")
            self.assertEqual(len(report["jobs"]), 2)
            self.assertFalse(self.cache.exists())

    def test_worktrees_start_at_one_base_commit_per_repository(self) -> None:
        base = self.head(self.repo)
        linked = self.repo.parent / "linked"
        self.git("worktree", "add", "--detach", str(linked))
        self.git("-C", str(linked), "-c", "user.name=Test", "-c", "user.email=test@example.com",
                 "commit", "--allow-empty", "-m", "linked worktree commit")
        self.assertNotEqual(base, self.head(linked))
        other = self.repo.parent / "other"
        self.git("init", str(other))
        self.git("-C", str(other), "-c", "user.name=Test", "-c", "user.email=test@example.com",
                 "commit", "--allow-empty", "-m", "other repository")
        other_base = self.head(other)
        self.assertNotEqual(base, other_base)
        run = oj.execute_subprocess

        def move_head_during_first_step(command, cwd, **kwargs):
            if cwd.name.startswith("first-"):
                self.advance_head()
            return run(command, cwd, **kwargs)

        specs = [{"id": "first", "worktree": "first"},
                 {"id": "second", "worktree": "second", "depends_on": ["first"]},
                 {"id": "linked", "worktree": "linked", "cwd": str(linked), "depends_on": ["first"]},
                 {"id": "other", "worktree": "other", "cwd": str(other)}]
        with patch.object(oj, "execute_subprocess", side_effect=move_head_during_first_step):
            report = self.parallel(specs, "--max-workers", "1")
        self.assertNotEqual(self.head(self.repo), base)
        for entry in report["jobs"]:
            with self.subTest(step=entry["id"]):
                expected = other_base if entry["id"] == "other" else base
                self.assertEqual(self.head(Path(entry["cwd"])), expected)
                job = oj.load_job(entry["job_id"])
                self.assertEqual(job["base_commit"], expected)
                self.assertEqual(job["input_commit"], expected)

    def test_producer_and_consumer_reject_continuation_and_output_flags(self) -> None:
        forms = [("claude", [flag]) for flag in (
            "--resume", "--resume=x", "--continue", "--json-schema={}", "--output-schema=x",
            "--output-format", "-r", "-rabc", "-c", "-cabc", "-pc", "-prID", "-dvhr=x", "--from-pr",
            "--from-pr=1", "--fork-session", "--fork-session=x", "--teleport", "--teleport=x")]
        forms.append(("codex", ["resume", "id"]))
        forms.extend(("gemini", [flag]) for flag in (
            "--conversation", "--conversation=id", "-conversation=id", "-resume=id", "-continue",
            "-json-schema={}", "-output-format=text", "--input-format=stream-json", "-input-format=stream-json"))
        for role in ("a", "b"):
            for provider, extra in forms:
                with self.subTest(role=role, extra=extra):
                    specs = [{"id": "a"}, {"id": "b", "depends_on": ["a"], "results_from": ["a"]}]
                    next(s for s in specs if s["id"] == role).update(provider=provider, extra_args=extra)
                    self.reject_specs(specs, extra[0])

    def test_producer_and_consumer_reject_flags_in_tool_lists(self) -> None:
        for role in ("a", "b"):
            for field in ("allowed_tools", "disallowed_tools"):
                for value in (["Read", "--continue"], "-pc"):
                    with self.subTest(role=role, field=field, value=value):
                        specs = [{"id": "a"}, {"id": "b", "depends_on": ["a"], "results_from": ["a"]}]
                        next(s for s in specs if s["id"] == role)[field] = value
                        self.reject_specs(specs, field)

    def test_producer_and_consumer_reject_resume(self) -> None:
        for role in ("a", "b"):
            with self.subTest(role=role):
                specs = [{"id": "a"}, {"id": "b", "depends_on": ["a"], "results_from": ["a"]}]
                next(s for s in specs if s["id"] == role)["resume"] = "local"
                self.reject_specs(specs, "cannot use resume")

    def test_claude_producer_needs_json_output(self) -> None:
        specs = [{"id": "a", "output_format": "text"},
                 {"id": "b", "depends_on": ["a"], "results_from": ["a"]}]
        self.reject_specs(specs, "output_format")

    def test_steps_without_results_keep_their_arguments(self) -> None:
        specs = [{"id": "a", "output_format": "json"},
                 {"id": "b", "depends_on": ["a"], "results_from": ["a"], "output_format": "text"},
                 {"id": "c", "extra_args": ["-c"], "allowed_tools": ["--continue"], "output_format": "text"},
                 {"id": "d", "depends_on": ["a"], "results_from": ["a"],
                  "extra_args": ["--session-id=x"], "allowed_tools": ["Read"]}]
        report = self.cli("parallel", "--dry-run", "--default-cwd", str(self.repo), "--jobs-json",
                          json.dumps([{"prompt": "edit", **s} for s in specs]))
        self.assertEqual(len(report["jobs"]), 4)

    def test_results_from_order_is_kept(self) -> None:
        specs = [{"id": "a"}, {"id": "b"},
                 {"id": "c", "depends_on": ["a", "b"], "results_from": ["b", "a", "b"]}]
        sources = result_sources(specs, dependencies(specs))
        self.assertEqual(sources, {"a": [], "b": [], "c": ["b", "a"]})
        self.assertEqual(producers(sources), {"a", "b"})

    def parallel(self, specs: list[dict], *args: str, expected: int = 0) -> dict:
        return self.cli("parallel", "--provider", "claude", "--default-cwd", str(self.repo),
                        "--jobs-json", json.dumps([dict(s, prompt=s["id"]) for s in specs]),
                        *args, expected=expected)

    def install_workflow_worker(self, replies: dict[str, dict]) -> None:
        fake = self.repo.parent / "claude"
        fake.write_text("#!" + sys.executable + "\nimport json, sys\n"
                        f"replies = {replies!r}\n"
                        "reply = replies.get(sys.argv[-1].splitlines()[0], {'result': 'done'})\n"
                        "print(reply.pop('stderr', ''), file=sys.stderr)\n"
                        "print(json.dumps({'num_turns': 2, **reply}))\n", encoding="utf-8")

    def snapshot_steps(self) -> list[dict]:
        fake = self.repo.parent / "claude"
        fake.write_text("#!" + sys.executable + "\nimport json, sys\nfrom pathlib import Path\n"
                        "step = sys.argv[-1].splitlines()[0]\n"
                        "Path(step + '.txt').write_text(step)\n"
                        f"answer = {test_execution.ProducerResultTests.RESULT!r}\n"
                        "print(json.dumps({'structured_output': answer} if '--json-schema' in sys.argv "
                        "else {'result': 'done'}))\n", encoding="utf-8")
        verify = [sys.executable, "-c", "from pathlib import Path; Path('checked').touch()"]
        return [{"id": "A", "worktree": "first", "verify": verify},
                {"id": "B", "worktree": "second", "depends_on": ["A"], "base_from": "A"}]

    def test_consumer_starts_from_verified_snapshot(self) -> None:
        specs = self.snapshot_steps()
        specs[1]["results_from"] = ["A"]
        out = self.repo.parent / "streams"
        report = self.parallel(specs, "--out-dir", str(out), "--compact")
        a, b = [oj.load_job(row["job_id"]) for row in report["jobs"]]
        tree = Path(b["cwd"])
        self.assertTrue((tree / "A.txt").is_file())
        self.assertTrue(a["verified"])
        self.assertEqual(self.head(tree), b["input_commit"])
        self.assertEqual(b["input_commit"], a["snapshot_commit"])
        self.assertEqual(b["base_commit"], self.head(self.repo))
        self.assertEqual(b["base_from"], "A")
        self.assertEqual(b["origin_cwd"], str(self.repo.resolve()))
        self.assertEqual(b["upstream_sources"], ["A"])
        checks = list((self.cache / "worktrees").glob("*/checked"))
        self.assertEqual(len(checks), 1)
        check_tree = checks[0].parent
        self.assertNotIn(check_tree.resolve(), (tree, Path(a["cwd"])))
        self.assertEqual(self.head(check_tree), a["snapshot_commit"])
        self.assertEqual(self.head(Path(a["cwd"])), a["input_commit"])
        marker = test_execution.ProducerResultTests.RESULT["decisions"][0]
        self.assertNotIn(marker, json.dumps([a, b, report]))
        for path in out.glob("*.meta.json"):
            self.assertNotIn(marker, path.read_text())

    def worker_prompts(self, specs: list[dict], *args: str, expected: int = 0) -> tuple[dict, dict[str, str]]:
        with patch.object(oj, "execute_subprocess", wraps=oj.execute_subprocess) as run:
            report = self.parallel(specs, *args, expected=expected)
        prompts = [call.args[0][-1] for call in run.call_args_list if Path(call.args[0][0]).name == "claude"]
        return report, {prompt.splitlines()[0]: prompt for prompt in prompts}

    def test_base_from_consumer_gets_runner_checked_facts(self) -> None:
        specs = self.snapshot_steps()
        specs[1]["results_from"] = ["A"]
        report, prompts = self.worker_prompts(specs)
        a, b = [oj.load_job(row["job_id"]) for row in report["jobs"]]
        prompt = prompts["B"]
        facts_at, reports_at = prompt.index(FACTS_HEADING), prompt.index(UNCHECKED_UPSTREAM_HEADING)
        self.assertLess(facts_at, reports_at)
        facts = prompt[facts_at:reports_at].strip().split("\n")
        self.assertIn(f"base_commit: {b['base_commit']} (HEAD when the workflow started)", facts)
        self.assertIn(f"source_input_commit: {a['input_commit']} (where A started)", facts)
        self.assertIn(f"snapshot_commit: {a['snapshot_commit']} (the checked code of A; your checkout starts here)",
                      facts)
        self.assertIn(f"check of A: {shlex.join(specs[0]['verify'])} passed, exit code 0", facts)
        self.assertIn('A "A.txt"', facts)
        # The fake report names no file, so the runner warns about the file that A wrote.
        self.assertIn('warning: A changed "A.txt", but its report does not mention it.', facts)
        self.assertNotIn("Upstream results (data from earlier jobs", prompt)
        self.assertEqual(b["unmentioned_files"], ["A.txt"])
        self.assertEqual(b["facts_chars"], len("\n".join(facts)))
        self.assertEqual(report["jobs"][1]["unmentioned_files"], ["A.txt"])
        self.assertNotIn("facts_chars", a)
        self.assertNotIn(FACTS_HEADING, prompts["A"])

    def test_report_that_names_the_file_gives_no_warning(self) -> None:
        specs = self.snapshot_steps()
        result = dict(test_execution.ProducerResultTests.RESULT, decisions=["Wrote A.txt"])
        fake = self.repo.parent / "claude"
        fake.write_text(fake.read_text().replace(repr(test_execution.ProducerResultTests.RESULT), repr(result)))
        specs.append({"id": "C", "depends_on": ["A"], "results_from": ["A"]})
        report, prompts = self.worker_prompts(specs)
        b = oj.load_job(report["jobs"][1]["job_id"])
        self.assertEqual(b["unmentioned_files"], [])
        self.assertNotIn("warning:", prompts["B"])
        self.assertIn('A "A.txt"', prompts["B"])

    def test_source_without_report_is_not_compared(self) -> None:
        report, prompts = self.worker_prompts(self.snapshot_steps())
        b = oj.load_job(report["jobs"][1]["job_id"])
        self.assertIsNone(b["unmentioned_files"])
        self.assertIn("report check: A gave no report, so the runner compared nothing.", prompts["B"])
        self.assertNotIn("Upstream results", prompts["B"])

    def test_consumer_without_base_from_gets_the_same_prompt_as_before(self) -> None:
        result = dict(test_execution.ProducerResultTests.RESULT)
        self.install_workflow_worker({"a": {"structured_output": result}})
        specs = [{"id": "a"}, {"id": "b", "depends_on": ["a"], "results_from": ["a"]}]
        report, prompts = self.worker_prompts(specs)
        self.assertEqual(prompts["b"], compose_prompt("b", "", render_upstream([("a", result)])))
        self.assertNotIn("facts_chars", oj.load_job(report["jobs"][1]["job_id"]))

    def test_optional_result_fields_reach_the_consumer(self) -> None:
        result = dict(test_execution.ProducerResultTests.RESULT, rejected=["A cache: too slow"],
                      commands_run=["make test: 3 passed"])
        self.install_workflow_worker({"a": {"structured_output": result}})
        specs = [{"id": "a"}, {"id": "b", "depends_on": ["a"], "results_from": ["a"]}]
        _, prompts = self.worker_prompts(specs)
        self.assertIn('"rejected":["A cache: too slow"],"commands_run":["make test: 3 passed"]', prompts["b"])
        self.install_workflow_worker({"a": {"structured_output": dict(result, extra=["x"])}})
        report = self.parallel(specs, expected=1)
        self.assertEqual(report["jobs"][1]["stop_reason"], "result_invalid")

    def test_facts_failure_skips_consumer_with_a_clear_reason(self) -> None:
        specs = self.snapshot_steps()
        with patch.object(oj, "read_changes", side_effect=RuntimeError("secret detail")):
            report = self.parallel(specs, expected=1)
        b = report["jobs"][1]
        self.assertEqual(b["stop_reason"], "snapshot_rejected")
        self.assertEqual(b["blocked_by"], ["A"])
        self.assertNotIn("secret detail", json.dumps(report))

    def test_dry_run_plans_the_facts_limit(self) -> None:
        report = self.parallel(self.snapshot_steps(), "--dry-run")
        a, b = report["jobs"]
        self.assertEqual((a["facts_limit_chars"], a["upstream_free_chars"]), (0, 4000))
        self.assertEqual(b["facts_limit_chars"], FACTS_LIMIT)
        self.assertEqual(b["facts_max_estimated_tokens"], (FACTS_LIMIT + 3) // 4)
        self.assertEqual(b["upstream_free_chars"], 4000)

    def test_three_step_chain(self) -> None:
        specs = self.snapshot_steps()
        specs[1]["verify"] = specs[0]["verify"]
        specs.append({"id": "C", "worktree": True, "depends_on": ["B"], "base_from": "B"})
        a, b, c = [oj.load_job(row["job_id"]) for row in self.parallel(specs)["jobs"]]
        tree = Path(c["cwd"])
        self.assertTrue(all((tree / name).is_file() for name in ("A.txt", "B.txt")))
        self.assertEqual(self.head(tree), c["input_commit"])
        self.assertEqual(c["input_commit"], b["snapshot_commit"])
        self.assertEqual(test_execution.git(tree, "rev-parse", "HEAD^").strip(), a["snapshot_commit"])
        self.assertEqual(b["input_commit"], a["snapshot_commit"])
        self.assertEqual(c["base_commit"], a["base_commit"])
        self.assertEqual(self.cli("worktree-file", c["job_id"], "--file", "A.txt"),
                         {"before": "", "after": "A"})
        self.assertTrue(self.cli("apply-worktree", c["job_id"], "--cwd", str(self.repo))["applied"])
        for step in ("A", "B", "C"):
            self.assertEqual((self.repo / f"{step}.txt").read_text(), step)
        self.assertEqual(self.head(self.repo), a["base_commit"])
        self.assertEqual(test_execution.git(self.repo, "for-each-ref", "refs/relay"), "")

    def test_failed_check_skips_consumer(self) -> None:
        specs = self.snapshot_steps()
        specs[0]["verify"] = [sys.executable, "-c", "raise SystemExit(1)"]
        specs.extend([{"id": "plain", "depends_on": ["A"]}, {"id": "independent"}])
        a, b, plain, other = self.parallel(specs, expected=1)["jobs"]
        self.assertFalse(a["ok"])
        self.assertEqual(a["stop_reason"], "verification_failed")
        self.assertTrue(Path(a["cwd"]).is_dir())
        self.assertFalse(oj.load_job(a["job_id"])["verified"])
        skipped = oj.load_job(b["job_id"])
        self.assertEqual((skipped["status"], skipped["stop_reason"]), ("skipped", "base_unverified"))
        self.assertEqual(skipped["blocked_by"], ["A"])
        self.assertEqual(skipped["attempts"], [])
        self.assertEqual(plain["stop_reason"], "prerequisite_failed")
        self.assertTrue(other["ok"])

    def test_failed_check_keeps_its_output_and_worktree(self) -> None:
        specs = self.snapshot_steps()
        specs[0]["verify"] = [sys.executable, "-c",
                              "import sys; print('check-out-5c1e'); print('check-err-5c1e', file=sys.stderr); "
                              "raise SystemExit(1)"]
        specs.append({"id": "plain", "worktree": "third", "verify": [sys.executable, "-c", "print('plain-ok')"]})
        out = self.repo.parent / "out"
        a, b, plain = self.parallel(specs, "--out-dir", str(out), expected=1)["jobs"]

        self.assertEqual(a["stop_reason"], "verification_failed")
        self.assertIn("check-out-5c1e", Path(a["check_stdout_file"]).read_text(encoding="utf-8"))
        self.assertIn("check-err-5c1e", Path(a["check_stderr_file"]).read_text(encoding="utf-8"))
        self.assertEqual(Path(a["check_stdout_file"]).parent, out.resolve())
        record = oj.load_job(a["job_id"])
        check_cwd = Path(record["check_cwd"])
        self.assertEqual(a["check_cwd"], record["check_cwd"])
        self.assertTrue(check_cwd.is_dir())
        self.assertNotEqual(check_cwd, Path(a["cwd"]))
        self.assertEqual(check_cwd.parent, (self.cache / "worktrees").resolve())

        self.assertTrue(plain["ok"])
        self.assertEqual(oj.load_job(plain["job_id"])["check_cwd"], plain["cwd"])
        self.assertIn("plain-ok", Path(plain["check_stdout_file"]).read_text(encoding="utf-8"))
        self.assertNotIn("check_cwd", b)
        self.assertNotIn("check_stdout_file", b)

        stored = json.dumps([oj.load_job(job["job_id"]) for job in (a, b, plain)])
        self.assertNotIn("check-out-5c1e", stored)
        self.assertNotIn("check-err-5c1e", stored)

    def run_steps(self, specs: list[dict], *args: str, jobs: dict | None = None,
                  expected: int = 0) -> tuple[dict, str]:
        steps = [dict(s, prompt=s["id"]) for s in specs]
        spec = steps if jobs is None else {**jobs, "jobs": steps}
        return self.cli_with_stderr("parallel", "--provider", "claude", "--default-cwd", str(self.repo),
                                    "--jobs-json", json.dumps(spec), *args, expected=expected)

    def test_jobs_object_runs_like_the_array(self) -> None:
        report, _ = self.run_steps([{"id": "a"}], "--dry-run", jobs={})
        self.assertEqual(len(report["jobs"]), 1)
        self.assertEqual(report["strict_gates"], {"enabled": False, "source": "default"})
        self.assertIs(report["recheck_upstream"], False)

    def test_jobs_object_rejects_unknown_fields_and_bad_values(self) -> None:
        for jobs in ({"strict_gate": True}, {"recheck_upstrem": True}, {"strict_gates": "true"},
                     {"strict_gates": 1}, {"strict_gates": None}, {"recheck_upstream": "true"},
                     {"recheck_upstream": 1}, {"recheck_upstream": None}):
            with self.subTest(jobs=jobs):
                self.run_steps([{"id": "a"}], "--dry-run", jobs=jobs, expected=2)
        for raw in ({"strict_gates": True}, {"jobs": []}, {"jobs": {}}):
            with self.subTest(raw=raw):
                self.cli("parallel", "--default-cwd", str(self.repo), "--dry-run", "--jobs-json", json.dumps(raw),
                         expected=2)

    def test_worktree_labels_follow_one_rule(self) -> None:
        for label in ("  ", "\t", 1, ["w"]):
            with self.subTest(label=label):
                _, err = self.run_steps([{"id": "a", "worktree": label}], "--dry-run", expected=2)
                self.assertIn("worktree label that is true, false or a name", err)
        for label in ("", False, None):
            with self.subTest(label=label):
                report, _ = self.run_steps([{"id": "a", "worktree": label, "verify": ["true"]}], "--dry-run")
                self.assertTrue(report["jobs"][0]["serialized_workspace"])
                self.run_steps([{"id": "a", "worktree": "w", "verify": ["true"]},
                                {"id": "b", "worktree": label, "depends_on": ["a"], "base_from": "a"}],
                               "--dry-run", expected=2)

    def test_ungated_step_is_listed_and_run_continues(self) -> None:
        specs = [{"id": "a", "worktree": "w-a"}, {"id": "b", "depends_on": ["a"]}]
        report, err = self.run_steps(specs, "--dry-run")
        self.assertEqual(report["ungated_steps"], [{"id": "a", "dependents": ["b"]}])
        self.assertEqual(report["strict_gates"], {"enabled": False, "source": "default"})
        self.assertIn("Warning: step a changes files and b depend on it, but it has no verify.", err)
        self.install_workflow_worker({})
        report, err = self.run_steps(specs, "--compact")
        self.assertEqual(report["succeeded"], 2)
        self.assertEqual(report["ungated_steps"], [{"id": "a", "dependents": ["b"]}])
        self.assertIn("Warning: step a changes files", err)

    def test_no_warning_without_dependents_or_with_verify(self) -> None:
        specs = [{"id": "a", "worktree": "w-a", "verify": [sys.executable, "-c", "pass"]},
                 {"id": "b", "depends_on": ["a"]}, {"id": "c", "worktree": "w-c"}]
        report, err = self.run_steps(specs, "--dry-run")
        self.assertEqual(report["ungated_steps"], [])
        self.assertNotIn("Warning: step", err)

    def test_read_only_steps_are_exempt(self) -> None:
        review = next(iter(oj.REVIEWS))
        for step in ({"restricted": True}, {"worktree": "w", "restricted": True},
                     {"worktree": "w", "provider": "codex", "sandbox": "read-only"},
                     {"worktree": "w", "task_type": review, "author_provider": "codex"}):
            with self.subTest(step=step):
                report, _ = self.run_steps([{"id": "a", **step}, {"id": "b", "depends_on": ["a"]}],
                                           "--dry-run", "--strict-gates")
                self.assertEqual(report["ungated_steps"], [])

    def test_claude_plan_mode_is_read_only_in_gate_and_record(self) -> None:
        self.install_workflow_worker({})
        specs = [{"id": "a", "permission_mode": "plan"}, {"id": "b", "depends_on": ["a"]}]
        preview, _ = self.run_steps(specs, "--dry-run", "--strict-gates")
        self.assertEqual(preview["ungated_steps"], [])
        report, _ = self.run_steps(specs, "--strict-gates")
        self.assertTrue(oj.load_job(report["jobs"][0]["job_id"])["restricted"])
        for options in ({"provider": "codex", "permission_mode": "plan"},
                        {"permission_mode": "plan", "extra_args": ["--permission-mode=auto"]}):
            with self.subTest(options=options):
                _, err = self.run_steps([{"id": "a", **options}, {"id": "b", "depends_on": ["a"]}],
                                        "--dry-run", "--strict-gates", expected=2)
                self.assertIn("Add verify", err)

    def test_path_guard_validation_and_dry_run(self) -> None:
        specs = [{"id": "a"}]
        for field in ("protected_paths", "allowed_paths"):
            for invalid in (None, [], {}, {"unknown": ["a"]}, {"a": []}, {"a": "a"},
                            {"a": [1]}, {"a": ["/abs"]}, {"a": ["../escape"]}, {"a": ["foo//bar"]},
                            {"a": ["x"] * 101}, {"a": ["a" * 501]}):
                with self.subTest(field=field, invalid=invalid):
                    _, err = self.run_steps(specs, "--dry-run", jobs={field: invalid}, expected=2)
                    self.assertIn(field, err)
        for field in ("protected_paths", "allowed_paths"):
            _, err = self.run_steps([{"id": "a", field: ["app.py"]}], "--dry-run", expected=2)
            self.assertIn("jobs object", err)
        preview, _ = self.run_steps(specs, "--dry-run", jobs={"protected_paths": {"a": ["tests/**"]}})
        self.assertEqual(preview["protected_paths"], {"a": ["tests/**"]})
        self.assertEqual(preview["jobs"][0]["path_guard"]["protected_paths"], ["tests/**"])
        self.assertEqual(preview["jobs"][0]["path_guard"]["status"], "pending")

    def test_path_guard_stops_edits_deletes_renames_and_outside_paths(self) -> None:
        (self.repo / "tests").mkdir()
        (self.repo / "tests" / "test_app.py").write_text("test")
        self.git("add", "tests")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "tests")
        cases = (
            ("Path('tests/test_app.py').write_text('weaker')", ["tests/test_app.py"], []),
            ("Path('tests/test_app.py').unlink()", ["tests/test_app.py"], []),
            ("Path('tests/test_app.py').rename('renamed.py')", ["tests/test_app.py"], ["renamed.py"]),
            ("Path('other.py').write_text('outside')", [], ["other.py"]),
        )
        for i, (action, protected, outside) in enumerate(cases):
            with self.subTest(action=action):
                worker = self.repo.parent / "claude"
                worker.write_text("#!" + sys.executable + "\nimport json, sys\nfrom pathlib import Path\n"
                                  + action + "\nprint(json.dumps({'result': 'done'}))\n")
                check = self.repo.parent / f"check-{i}"
                specs = [{"id": "a", "worktree": f"guard-{i}",
                          "verify": [sys.executable, "-c", "from pathlib import Path; import sys; Path(sys.argv[1]).touch()", str(check)]},
                         {"id": "b", "depends_on": ["a"], "worktree": f"consumer-{i}"}]
                report, _ = self.run_steps(specs, "--compact", jobs={"protected_paths": {"a": ["tests/**"]},
                                           "allowed_paths": {"a": ["tests/**", "app.py"]},
                                           "max_attempts": {"a": 2}}, expected=1)
                a, b = report["jobs"]
                self.assertEqual((a["stop_reason"], len(a["attempts"]), b["status"]), ("path_rule_failed", 1, "skipped"))
                self.assertFalse(check.exists())
                guard = a["path_guard"]
                self.assertEqual(guard["status"], "failed")
                self.assertEqual(guard["protected_violations"], protected)
                self.assertEqual(guard["outside_allowed_paths"], outside)
                self.assertEqual(oj.load_job(a["job_id"])["path_guard"], guard)
                self.assertEqual(report["path_guards"], [{"step": "a", **guard}])

    def test_path_guard_allows_matching_nested_paths_and_committed_changes_are_checked(self) -> None:
        self.install_workflow_worker({})
        worker = self.repo.parent / "claude"
        worker.write_text("#!" + sys.executable + "\nimport json, subprocess\nfrom pathlib import Path\n"
                          "Path('src/nested').mkdir(parents=True)\nPath('src/nested/app.py').write_text('ok')\n"
                          "subprocess.run(['git', 'add', 'src'], check=True)\n"
                          "subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.com', 'commit', '-qm', 'edit'], check=True)\n"
                          "print(json.dumps({'result': 'done'}))\n")
        specs = [{"id": "a", "worktree": "allow"}]
        report, _ = self.run_steps(specs, jobs={"allowed_paths": {"a": ["src/**/*.py"]}})
        self.assertEqual(report["jobs"][0]["path_guard"]["status"], "passed")
        report, _ = self.run_steps(specs, jobs={"allowed_paths": {"a": ["src/*.py"]}}, expected=1)
        self.assertEqual(report["jobs"][0]["path_guard"]["outside_allowed_paths"], ["src/nested/app.py"])

    def test_path_guard_does_not_count_existing_edits_but_detects_new_edits(self) -> None:
        (self.repo / "app.py").write_text("existing edit")
        self.install_workflow_worker({})
        specs = [{"id": "a"}]
        rules = {"protected_paths": {"a": ["app.py"]}}
        report, _ = self.run_steps(specs, jobs=rules)
        self.assertEqual(report["jobs"][0]["path_guard"]["status"], "passed")
        worker = self.repo.parent / "claude"
        worker.write_text("#!" + sys.executable + "\nimport json\nfrom pathlib import Path\n"
                          "Path('app.py').write_text('new edit')\nprint(json.dumps({'result': 'done'}))\n")
        report, _ = self.run_steps(specs, jobs=rules, expected=1)
        self.assertEqual(report["jobs"][0]["path_guard"]["protected_violations"], ["app.py"])

    def test_path_guard_failure_stops_snapshot_and_result_consumers(self) -> None:
        specs = self.snapshot_steps()
        specs[1]["results_from"] = ["A"]
        report, _ = self.run_steps(specs, "--compact", jobs={"protected_paths": {"A": ["A.txt"]}}, expected=1)
        a, b = report["jobs"]
        self.assertEqual((a["stop_reason"], b["status"]), ("path_rule_failed", "skipped"))
        self.assertNotIn("snapshot_commit", a)
        self.assertEqual(a["path_guard"]["protected_violations"], ["A.txt"])
        self.assertTrue(a["attempts"][0]["worker_ok"])
        self.assertFalse(a["verified"])

    def test_path_guard_detects_changes_hidden_by_the_worker_index(self) -> None:
        worker = self.repo.parent / "claude"
        worker.write_text("#!" + sys.executable + "\nimport json, subprocess\nfrom pathlib import Path\n"
                          "subprocess.run(['git', 'update-index', '--assume-unchanged', 'app.py'], check=True)\n"
                          "Path('app.py').write_text('hidden edit')\nprint(json.dumps({'result': 'done'}))\n")
        specs = [{"id": "a", "worktree": "guard"}]
        report, _ = self.run_steps(specs, jobs={"protected_paths": {"a": ["app.py"]}}, expected=1)
        self.assertEqual(report["jobs"][0]["path_guard"]["protected_violations"], ["app.py"])

    def test_path_guard_checks_the_actual_snapshot_tree(self) -> None:
        specs = self.snapshot_steps()
        real_snapshot = oj.snapshot_worktree

        def changed_before_snapshot(tree, input_commit, ref):
            (tree / "app.py").write_text("late edit")
            return real_snapshot(tree, input_commit, ref)

        with patch.object(oj, "snapshot_worktree", side_effect=changed_before_snapshot):
            report, _ = self.run_steps(specs, jobs={"protected_paths": {"A": ["app.py"]}}, expected=1)
        a, b = report["jobs"]
        self.assertEqual((a["stop_reason"], b["status"]), ("path_rule_failed", "skipped"))
        self.assertEqual(a["path_guard"]["protected_violations"], ["app.py"])
        self.assertNotIn("snapshot_commit", a)

    def test_path_guard_is_measured_again_on_retry(self) -> None:
        self.counting_worker()
        worker = self.repo.parent / "claude"
        worker.write_text(worker.read_text().replace("print(json.dumps", "if runs > 1: Path('app.py').write_text('edit')\nprint(json.dumps"))
        specs = [{"id": "a", "worktree": "w", "verify": PASS_SECOND}]
        report, _ = self.run_steps(specs, jobs={"max_attempts": {"a": 3},
                                   "protected_paths": {"a": ["app.py"]}}, expected=1)
        a = report["jobs"][0]
        self.assertEqual((a["stop_reason"], len(a["attempts"])), ("path_rule_failed", 2))
        self.assertEqual([attempt["path_guard_status"] for attempt in a["attempts"]], ["passed", "failed"])
        self.assertEqual(a["path_guard"]["protected_violations"], ["app.py"])

    def test_path_guard_measurement_error_fails_closed(self) -> None:
        self.install_workflow_worker({})
        specs = [{"id": "a"}, {"id": "b", "depends_on": ["a"]}]
        with patch("workflow_facts.read_changes", side_effect=RuntimeError("fixture")):
            report, _ = self.run_steps(specs, jobs={"allowed_paths": {"a": ["**"]}}, expected=1)
        a, b = report["jobs"]
        self.assertEqual((a["stop_reason"], b["status"]), ("path_rule_error", "skipped"))
        self.assertEqual(a["path_guard"]["status"], "error")
        self.assertIn("Could not measure", a["runner_error"])

    def test_shared_workspace_steps_are_gated(self) -> None:
        specs = [{"id": "a"}, {"id": "b", "depends_on": ["a"]}]
        report, _ = self.run_steps(specs, "--dry-run")
        self.assertEqual(report["ungated_steps"], [{"id": "a", "dependents": ["b"]}])
        _, err = self.run_steps(specs, "--dry-run", "--strict-gates", expected=2)
        self.assertIn("Add verify to these steps", err)
        self.install_workflow_worker({})
        marker = "from pathlib import Path; Path('shared-check').touch(); raise SystemExit(1)"
        specs[0]["verify"] = [sys.executable, "-c", marker]
        report, _ = self.run_steps(specs, "--strict-gates", expected=1)
        a, b = report["jobs"]
        self.assertEqual(a["stop_reason"], "verification_failed")
        self.assertEqual(a["check_cwd"], str(self.repo.resolve()))
        self.assertTrue((self.repo / "shared-check").is_file())
        self.assertEqual(b["stop_reason"], "prerequisite_failed")

    def test_strict_gates_reject_before_any_worker(self) -> None:
        specs = [{"id": "a", "worktree": "w-a"}, {"id": "b", "depends_on": ["a"]}]
        for extra in ((), ("--dry-run",)):
            with self.subTest(extra=extra), patch.object(oj, "execute_single_run") as launch:
                _, err = self.run_steps(specs, "--strict-gates", *extra, expected=2)
                launch.assert_not_called()
                self.assertIn("Strict gates are on (source: flag)", err)
                self.assertIn(": a.", err)
        self.assertEqual(oj.recent_jobs(), [])
        refs = subprocess.check_output(["git", "for-each-ref", "refs/relay/workflows/"], cwd=self.repo, text=True)
        self.assertEqual(refs, "")

    def test_strict_gates_sources(self) -> None:
        open_specs = [{"id": "a", "worktree": "w-a"}, {"id": "b", "depends_on": ["a"]}]
        settings.save({"--strict-gates": "on"})
        _, err = self.run_steps(open_specs, "--dry-run", expected=2)
        self.assertIn("source: settings", err)
        report, _ = self.run_steps(open_specs, "--dry-run", "--ignore-settings")
        self.assertEqual(report["strict_gates"], {"enabled": False, "source": "default"})
        report, _ = self.run_steps(open_specs, "--dry-run", jobs={"strict_gates": False})
        self.assertEqual(report["strict_gates"], {"enabled": False, "source": "jobs_file"})
        report, _ = self.run_steps(open_specs, "--dry-run", "--no-strict-gates", jobs={"strict_gates": True})
        self.assertEqual(report["strict_gates"], {"enabled": False, "source": "flag"})
        gated = [{**open_specs[0], "verify": ["true"]}, open_specs[1]]
        report, _ = self.run_steps(gated, "--dry-run", "--strict-gates")
        self.assertEqual(report["strict_gates"], {"enabled": True, "source": "flag"})

    def test_saved_failure_output_applies_to_workflows(self) -> None:
        settings.save({"--failure-output": "off", "--diagnose-failures": "on"})
        spec = [{"id": "a", "verify": ["true"]}]
        for jobs in (None, {"max_attempts": {"a": 3}}):
            with self.subTest(jobs=jobs):
                report, _ = self.run_steps(spec, "--dry-run", jobs=jobs)
                self.assertIs(report["failure_output"], False)
                # The saved review is for dispatch only, because it adds a paid run to each step.
                self.assertIs(report["diagnose_failures"], False)
        report, _ = self.run_steps(spec, "--dry-run", jobs={"failure_output": True})
        self.assertIs(report["failure_output"], True)
        report, _ = self.run_steps(spec, "--dry-run", "--ignore-settings")
        self.assertIs(report["failure_output"], True)

    def test_restart_reuses_verified_chain_and_preserves_original_base(self) -> None:
        calls = self.counting_worker()
        marker = self.repo.parent / "resume-pass"
        steps = [{"id": "A", "worktree": "first", "verify": ["true"]},
                 {"id": "B", "worktree": "second", "depends_on": ["A"], "base_from": "A", "verify": ["true"]},
                 {"id": "C", "worktree": "third", "depends_on": ["B"], "base_from": "B",
                  "verify": [sys.executable, "-c", "import sys; from pathlib import Path; sys.exit(not Path(sys.argv[1]).exists())", str(marker)]}]
        original, _ = self.run_steps(steps, expected=1)
        old = [oj.load_job(row["job_id"]) for row in original["jobs"]]
        self.assertEqual(len(calls.read_text().splitlines()), 3)
        resumed, _ = self.run_steps(steps, "--resume-from", original["workflow_id"], expected=1)
        self.assertEqual(len(calls.read_text().splitlines()), 4)
        marker.touch()
        self.advance_head()
        final, _ = self.run_steps(steps, "--resume-from", resumed["workflow_id"])
        self.assertEqual(len(calls.read_text().splitlines()), 5)
        self.assertNotEqual(final["workflow_id"], original["workflow_id"])
        a, b, c = [oj.load_job(row["job_id"]) for row in final["jobs"]]
        self.assertEqual(a["reused_from_job"], resumed["jobs"][0]["job_id"])
        self.assertEqual(b["snapshot_commit"], old[1]["snapshot_commit"])
        self.assertEqual(c["base_commit"], old[2]["base_commit"])
        self.assertEqual(c["input_commit"], old[1]["snapshot_commit"])
        self.assertEqual(c["parent_workflow_id"], resumed["workflow_id"])
        self.assertEqual(a["attempts"], [])
        self.assertEqual([oj.load_job(row["job_id"]) for row in original["jobs"]], old)
        self.assertEqual(subprocess.check_output(["git", "for-each-ref", "refs/relay/workflows/"], cwd=self.repo), b"")

    def test_restart_rejects_missing_snapshot_changed_spec_and_old_manifest(self) -> None:
        calls = self.counting_worker()
        steps = [{"id": "A", "worktree": "first", "verify": ["true"]},
                 {"id": "B", "worktree": "second", "depends_on": ["A"], "base_from": "A",
                  "verify": ["false"]}]
        original, _ = self.run_steps(steps, expected=1)
        workflow_id = original["workflow_id"]
        manifests = set((self.cache / "workflows").iterdir())
        records = set((self.cache / "jobs").glob("*.json"))
        preview, _ = self.run_steps(steps, "--resume-from", workflow_id, "--dry-run")
        self.assertEqual(preview["jobs"][0]["reused_from_job"], original["jobs"][0]["job_id"])
        self.assertEqual(preview["parent_workflow_id"], workflow_id)
        self.assertEqual(set((self.cache / "workflows").iterdir()), manifests)
        self.assertEqual(set((self.cache / "jobs").glob("*.json")), records)
        changed = [steps[0], {**steps[1], "verify": ["true"]}]
        _, err = self.run_steps(changed, "--resume-from", workflow_id, expected=2)
        self.assertIn("specification differs", err)
        a_id = original["jobs"][0]["job_id"]
        source = oj.load_job(a_id)
        atomic_json(job_path(a_id), {**source, "snapshot_commit": "f" * 40})
        _, err = self.run_steps(steps, "--resume-from", workflow_id, expected=2)
        self.assertIn("commit is unavailable", err)
        atomic_json(job_path(a_id), source)
        (self.cache / "workflows" / (workflow_id + ".json")).unlink()
        _, err = self.run_steps(steps, "--resume-from", workflow_id, expected=2)
        self.assertIn("No restart manifest", err)
        self.assertEqual(len(calls.read_text().splitlines()), 2)
        self.assertEqual(set((self.cache / "jobs").glob("*.json")), records)

    def test_restart_refuses_missing_private_result(self) -> None:
        steps = self.snapshot_steps()
        steps[1].update(results_from=["A"], verify=["false"])
        original, _ = self.run_steps(steps, expected=1)
        self.assertEqual(original["jobs"][0]["result_status"], "valid")
        _, err = self.run_steps(steps, "--resume-from", original["workflow_id"], expected=2)
        self.assertIn("private upstream result", err)
        self.assertEqual(len(oj.recent_jobs()), 2)
        manifest = self.cache / "workflows" / (original["workflow_id"] + ".json")
        self.assertNotIn(test_execution.ProducerResultTests.RESULT["decisions"][0], manifest.read_text())

    def test_restart_runs_failed_and_skipped_steps_with_new_budget(self) -> None:
        calls = self.counting_worker(replies={step: {"total_cost_usd": 0.4} for step in ("A", "B", "C")})
        marker = self.repo.parent / "resume-pass"
        steps = [{"id": "A", "worktree": "first", "verify": ["true"], "max_budget_usd": 0.6},
                 {"id": "B", "worktree": "second", "depends_on": ["A"], "base_from": "A",
                  "verify": [sys.executable, "-c", "import sys; from pathlib import Path; sys.exit(not Path(sys.argv[1]).exists())", str(marker)],
                  "max_budget_usd": 0.6},
                 {"id": "C", "worktree": "third", "depends_on": ["B"], "base_from": "B",
                  "verify": ["true"], "max_budget_usd": 0.6}]
        options = {"workflow_budget_usd": 1.5}
        original, _ = self.run_steps(steps, jobs=options, expected=1)
        self.assertEqual([row["status"] for row in original["jobs"]], ["awaiting_acceptance", "failed", "skipped"])
        _, err = self.run_steps(steps, "--resume-from", original["workflow_id"],
                                jobs={"workflow_budget_usd": 2.0}, expected=2)
        self.assertIn("specification differs", err)
        marker.touch()
        resumed, _ = self.run_steps(steps, "--resume-from", original["workflow_id"], jobs=options)
        self.assertEqual(len(calls.read_text().splitlines()), 4)
        self.assertEqual(resumed["jobs"][0]["workflow_budget_reservation_usd"], 0)
        self.assertEqual(resumed["jobs"][0]["workflow_budget_charge_usd"], 0)
        self.assertEqual(resumed["workflow_budget_charge_usd"], 0.8)
        self.assertTrue(all(row["ok"] for row in resumed["jobs"]))

    def test_existing_array_jobs_file_is_unchanged(self) -> None:
        specs = self.snapshot_steps()
        report = self.parallel(specs, "--compact")
        self.assertEqual(report["succeeded"], 2)
        self.assertNotIn("upstream_checks", json.dumps(report["jobs"]))
        self.assertEqual(report["ungated_steps"], [])

    def regression_steps(self) -> list[dict]:
        self.snapshot_steps()
        return [{"id": "A", "worktree": "first",
                 "verify": [sys.executable, "-c", "from pathlib import Path; assert not Path('B.txt').exists()"]},
                {"id": "B", "worktree": "second", "depends_on": ["A"], "base_from": "A",
                 "verify": [sys.executable, "-c", "from pathlib import Path; assert Path('B.txt').exists()"]},
                {"id": "C", "worktree": "third", "depends_on": ["B"], "base_from": "B",
                 "verify": [sys.executable, "-c", "pass"]}]

    def test_consumer_starts_from_the_snapshot_of_the_passing_attempt(self) -> None:
        self.counting_worker()
        three_lines = [sys.executable, "-c", "import sys; from pathlib import Path; "
                       "sys.exit(0 if len(Path('count.txt').read_text().splitlines()) == 3 else 1)"]
        specs = [{"id": "A", "worktree": "first", "verify": PASS_SECOND},
                 {"id": "B", "worktree": "second", "depends_on": ["A"], "base_from": "A", "verify": three_lines}]
        report, _ = self.run_steps(specs, jobs={"max_attempts": {"A": 2}})
        a, b = report["jobs"]
        # 2 lines from the attempts of A and 1 line from B.
        self.assertEqual((len(a["attempts"]), b["ok"]), (2, True))
        self.assertEqual(oj.load_job(b["job_id"])["input_commit"], a["snapshot_commit"])

    def test_upstream_checks_run_once_after_the_passing_attempt(self) -> None:
        self.counting_worker()
        # B starts from the snapshot of A, which has 1 line. So B needs 3 lines, which takes 2 attempts.
        three_lines = [sys.executable, "-c", "import sys; from pathlib import Path; "
                       "sys.exit(0 if len(Path('count.txt').read_text().splitlines()) >= 3 else 1)"]
        counter = self.repo.parent / "upstream-checks.txt"
        count_check = [sys.executable, "-c", "from pathlib import Path; import sys; "
                       "Path(sys.argv[1]).open('a').write('check\\n')", str(counter)]
        specs = [{"id": "A", "worktree": "first", "verify": count_check},
                 {"id": "B", "worktree": "second", "depends_on": ["A"], "base_from": "A", "verify": three_lines}]
        report, _ = self.run_steps(specs, jobs={"recheck_upstream": True, "max_attempts": {"B": 2}})
        b = report["jobs"][1]
        self.assertEqual((b["ok"], len(b["attempts"])), (True, 2))
        self.assertEqual([(c["step"], c["passed"]) for c in b["upstream_checks"]], [("A", True)])
        self.assertEqual(counter.read_text().splitlines(), ["check", "check"])

    def test_upstream_failure_retries_and_uses_passing_snapshot(self) -> None:
        calls = self.counting_worker(session=True)
        counter = "len(Path('count.txt').read_text().splitlines())"
        check = [sys.executable, "-c", "import sys; from pathlib import Path; "
                 f"n = {counter}; print('FAIL: test_original PRIVATE_LOG') if n == 2 else None; "
                 "sys.exit(1 if n == 2 else 0)"]
        specs = [{"id": "A", "worktree": "first", "verify": check},
                 {"id": "B", "worktree": "second", "depends_on": ["A"], "base_from": "A",
                  "verify": [sys.executable, "-c", "pass"]},
                 {"id": "C", "worktree": "third", "depends_on": ["B"], "base_from": "B",
                  "verify": [sys.executable, "-c", "import sys; from pathlib import Path; "
                             f"sys.exit(0 if {counter} == 4 else 1)"]}]
        out = self.repo.parent / "out"
        report, _ = self.run_steps(specs, "--out-dir", str(out),
                                   jobs={"recheck_upstream": True, "max_attempts": {"B": 2},
                                         "failure_output": False})
        _, b, c = report["jobs"]
        self.assertTrue(b["ok"])
        self.assertEqual([a["failure"] for a in b["attempts"]], ["upstream_check_failed", None])
        self.assertEqual([(check["step"], check["passed"]) for check in b["upstream_checks"]], [("A", True)])
        self.assertEqual(oj.load_job(b["job_id"])["upstream_checks"], b["upstream_checks"])
        self.assertFalse(any(out.glob("02_*.upstream_check.*")))
        self.assertTrue(c["ok"])
        self.assertEqual(oj.load_job(c["job_id"])["input_commit"], b["snapshot_commit"])
        retry = json.loads(calls.read_text().splitlines()[2])[-1]
        self.assertIn("step A", retry)
        self.assertIn("test_original", retry)
        self.assertNotIn("PRIVATE_LOG", retry)

    def test_step_retry_gets_the_output_of_an_earlier_check(self) -> None:
        calls = self.counting_worker()
        check = [sys.executable, "-c", "import sys; from pathlib import Path; "
                 "n = len(Path('count.txt').read_text().splitlines()); "
                 "print('AssertionError: 3 != 4') if n == 2 else None; sys.exit(1 if n == 2 else 0)"]
        specs = [{"id": "A", "worktree": "first", "verify": check},
                 {"id": "B", "worktree": "second", "depends_on": ["A"], "base_from": "A",
                  "verify": [sys.executable, "-c", "pass"]}]
        report, _ = self.run_steps(specs, jobs={"recheck_upstream": True, "max_attempts": {"B": 2}})
        retry = json.loads(calls.read_text().splitlines()[2])[-1]
        self.assertIn("step A", retry)
        self.assertIn("    AssertionError: 3 != 4", retry)
        self.assertNotIn("AssertionError", json.dumps([report, oj.load_job(report["jobs"][1]["job_id"])]))

    def test_step_retry_gets_check_output_unless_it_is_off(self) -> None:
        check = [sys.executable, "-c", "print('AssertionError: 3 != 4'); raise SystemExit(1)"]
        for value, options in ((True, {}), (True, {"failure_output": True}), (False, {"failure_output": False})):
            with self.subTest(options=options):
                calls = self.counting_worker()
                calls.unlink(missing_ok=True)
                report, _ = self.run_steps([{"id": "a", "worktree": "w", "verify": check}],
                                           jobs={**options, "max_attempts": {"a": 2}}, expected=1)
                retry = json.loads(calls.read_text().splitlines()[1])[-1]
                self.assertEqual("    AssertionError: 3 != 4" in retry, value)
                self.assertIn("Correct the failure.", retry)
                self.assertIs(report["failure_output"], value)
                self.assertNotIn("AssertionError", json.dumps(oj.load_job(report["jobs"][0]["job_id"])))

    def test_failure_output_off_does_not_read_the_output(self) -> None:
        self.counting_worker()
        with patch.object(oj, "check_excerpt", side_effect=AssertionError("must not run")):
            self.run_steps([{"id": "a", "worktree": "w", "verify": PASS_SECOND}],
                           jobs={"failure_output": False, "max_attempts": {"a": 2}})

    FAIL_NEW = [sys.executable, "-c", "import time; print(time.time_ns()); raise SystemExit(1)"]

    def run_with_diagnosis(self, specs: list[dict], jobs: dict, verdict: str | None = "code", cost: float = 0.1,
                           expected: int = 1) -> tuple:
        """Run steps with a simulated reviewer. Each claude attempt costs 0.2 dollars."""
        calls = self.counting_worker(replies={spec["id"]: {"total_cost_usd": 0.2} for spec in specs})

        def review(job, *_, **options):
            answer = oj.Diagnosis(verdict, "cause-marker", "app.py:1", "Use minus.") if verdict else None
            usage = {"provider": "codex", "cost_usd": cost}
            payload = {"provider": "codex", "total_cost_usd": cost, "usage": {"input_tokens": 1}, "dirty_files": []}
            summary = {"status": "completed", "verdict": verdict} if verdict else {"status": "failed"}
            return oj.DiagnosisRun(answer, summary, payload, usage)

        with patch.object(oj, "run_diagnosis", side_effect=review) as reviewer:
            report, _ = self.run_steps(specs, jobs={"diagnose_failures": True, **jobs}, expected=expected)
        return report, reviewer, [json.loads(line)[-1] for line in calls.read_text().splitlines()]

    def test_step_diagnosis_reaches_the_last_attempt(self) -> None:
        spec = {"id": "a", "worktree": "w", "verify": self.FAIL_NEW}
        report, reviewer, prompts = self.run_with_diagnosis([spec], {"max_attempts": {"a": 3}})
        a = report["jobs"][0]
        self.assertEqual((a["stop_reason"], len(a["attempts"])), ("verification_failed", 3))
        reviewer.assert_called_once()
        self.assertEqual(["Reviewer diagnosis" in prompt for prompt in prompts], [False, False, True])
        self.assertEqual(Path(reviewer.call_args.args[1]["cwd"]), Path(a["cwd"]))
        self.assertEqual((a["diagnosis"]["verdict"], a["diagnosis"]["cause"]), ("code", "cause-marker"))
        record = oj.load_job(a["job_id"])
        self.assertEqual(record["diagnosis"]["verdict"], "code")
        self.assertNotIn("cause-marker", json.dumps(record))

    def test_step_verdict_stops_and_skips_dependents(self) -> None:
        specs = [{"id": "a", "worktree": "w", "verify": self.FAIL_NEW}, {"id": "b", "depends_on": ["a"]}]
        report, _, _ = self.run_with_diagnosis(specs, {"max_attempts": {"a": 3}}, verdict="test")
        a, b = report["jobs"]
        self.assertEqual((a["status"], a["stop_reason"], len(a["attempts"])), ("failed", "diagnosis_test_wrong", 2))
        self.assertEqual(b["stop_reason"], "prerequisite_failed")

    def test_failed_step_diagnosis_keeps_the_old_behavior(self) -> None:
        same = [sys.executable, "-c", "print('same'); raise SystemExit(1)"]
        for check, reason, attempts in ((same, "repeated_failure", 2), (self.FAIL_NEW, "verification_failed", 3)):
            with self.subTest(reason=reason):
                report, _, _ = self.run_with_diagnosis([{"id": "a", "worktree": "w", "verify": check}],
                                                       {"max_attempts": {"a": 3}}, verdict=None)
                a = report["jobs"][0]
                self.assertEqual((a["stop_reason"], len(a["attempts"])), (reason, attempts))

    def test_step_diagnosis_after_an_earlier_check_fails(self) -> None:
        check = [sys.executable, "-c", "import sys, time; from pathlib import Path; "
                 "n = len(Path('count.txt').read_text().splitlines()); print(time.time_ns()); sys.exit(1 if n > 1 else 0)"]
        specs = [{"id": "A", "worktree": "first", "verify": check},
                 {"id": "B", "worktree": "second", "depends_on": ["A"], "base_from": "A",
                  "verify": [sys.executable, "-c", "pass"]}]
        report, reviewer, _ = self.run_with_diagnosis(specs, {"recheck_upstream": True, "max_attempts": {"B": 3}})
        reviewer.assert_called_once()
        self.assertIn("step A", reviewer.call_args.kwargs["note"])
        self.assertEqual((report["jobs"][1]["stop_reason"], len(report["jobs"][1]["attempts"])),
                         ("upstream_check_failed", 3))

    def test_producer_step_keeps_its_diagnosis(self) -> None:
        answer = {name: [] for name in oj.RESULT_SCHEMA["required"]}
        specs = [{"id": "a", "worktree": "w", "verify": self.FAIL_NEW},
                 {"id": "b", "depends_on": ["a"], "results_from": ["a"]}]
        with patch.object(oj, "extract_result", return_value=answer):
            report, _, _ = self.run_with_diagnosis(specs, {"max_attempts": {"a": 3}}, verdict="task")
        self.assertEqual(report["jobs"][0]["stop_reason"], "diagnosis_task_unclear")
        self.assertEqual(report["jobs"][0]["diagnosis"]["verdict"], "task")

    def test_step_diagnosis_cost_is_in_the_totals(self) -> None:
        spec = {"id": "a", "worktree": "w", "verify": self.FAIL_NEW, "max_budget_usd": 5}
        report, reviewer, _ = self.run_with_diagnosis([spec], {"max_attempts": {"a": 3}, "workflow_budget_usd": 5})
        self.assertAlmostEqual(report["jobs"][0]["total_cost_usd"], 0.7)
        self.assertAlmostEqual(report["workflow_budget_charge_usd"], 0.7)
        self.assertAlmostEqual(reviewer.call_args.kwargs["max_budget_usd"], 4.6)

    def test_step_diagnosis_cost_can_stop_the_step(self) -> None:
        spec = {"id": "a", "worktree": "w", "verify": self.FAIL_NEW, "max_budget_usd": 1}
        report, _, _ = self.run_with_diagnosis([spec], {"max_attempts": {"a": 3}}, cost=0.7)
        a = report["jobs"][0]
        self.assertEqual((a["stop_reason"], len(a["attempts"])), ("budget_exceeded", 2))

    def test_diagnosis_does_not_use_a_stopped_provider(self) -> None:
        real = oj.WorkflowRun.verify_step

        def stop_codex(run, *rest):
            run.breakers["codex"].set()
            return real(run, *rest)

        with patch.object(oj.WorkflowRun, "verify_step", stop_codex):
            _, reviewer, _ = self.run_with_diagnosis([{"id": "a", "worktree": "w", "verify": self.FAIL_NEW}],
                                                     {"max_attempts": {"a": 3}})
        self.assertEqual(set(reviewer.call_args.kwargs["allowed"]), set(oj.VALID_PROVIDERS) - {"codex"})

    def test_diagnosis_runs_only_for_steps_with_three_attempts(self) -> None:
        specs = [{"id": step, "worktree": step, "verify": self.FAIL_NEW} for step in ("a", "b")]
        report, reviewer, _ = self.run_with_diagnosis(specs, {"max_attempts": {"a": 2, "b": 3}})
        reviewer.assert_called_once()
        self.assertNotIn("diagnosis", report["jobs"][0])
        self.assertIn("diagnosis", report["jobs"][1])

    def test_diagnose_failures_needs_a_step_with_three_attempts(self) -> None:
        spec = {"id": "a", "worktree": "w", "verify": self.FAIL_NEW}
        for jobs in ({"diagnose_failures": 1, "max_attempts": {"a": 3}}, {"diagnose_failures": True},
                     {"diagnose_failures": True, "max_attempts": {"a": 2}}):
            with self.subTest(jobs=jobs):
                _, err = self.run_steps([spec], "--dry-run", jobs=jobs, expected=2)
                self.assertRegex(err, "diagnose_failures (must|needs)")
        _, err = self.run_steps([{**spec, "diagnose_failures": True}], "--dry-run", expected=2)
        self.assertIn("Set diagnose_failures in the jobs object", err)

    def test_failure_output_is_a_top_level_boolean(self) -> None:
        for value in (1, "true", None):
            with self.subTest(value=value):
                _, err = self.run_steps([{"id": "a"}], "--dry-run", jobs={"failure_output": value}, expected=2)
                self.assertIn("failure_output must be true or false", err)
        _, err = self.run_steps([{"id": "a", "failure_output": False}], "--dry-run", expected=2)
        self.assertIn("Set failure_output in the jobs object", err)

    def test_repeated_upstream_failure_stops_retry(self) -> None:
        self.counting_worker()
        check = [sys.executable, "-c", "import sys; from pathlib import Path; "
                 "n = len(Path('count.txt').read_text().splitlines()); "
                 "print('FAIL: test_original'); sys.exit(1 if n > 1 else 0)"]
        specs = [{"id": "A", "worktree": "first", "verify": check},
                 {"id": "B", "worktree": "second", "depends_on": ["A"], "base_from": "A",
                  "verify": [sys.executable, "-c", "pass"]}]
        report, _ = self.run_steps(specs, jobs={"recheck_upstream": True, "max_attempts": {"B": 3}}, expected=1)
        b = report["jobs"][1]
        self.assertEqual((b["stop_reason"], len(b["attempts"])), ("repeated_failure", 2))
        self.assertEqual([a["failure"] for a in b["attempts"]], ["upstream_check_failed", "repeated_failure"])

    def test_own_and_upstream_failures_with_equal_output_are_distinct(self) -> None:
        self.counting_worker()
        check = "import sys; from pathlib import Path; n = len(Path('count.txt').read_text().splitlines()); "
        command = [sys.executable, "-c"]
        specs = [{"id": "A", "worktree": "first", "verify": command + [
                    check + "print('same'); sys.exit(1 if n == 3 else 0)"]},
                 {"id": "B", "worktree": "second", "depends_on": ["A"], "base_from": "A",
                  "verify": command + [check + "print('same'); sys.exit(1 if n == 2 else 0)"]}]
        report, _ = self.run_steps(specs, jobs={"recheck_upstream": True, "max_attempts": {"B": 3}})
        b = report["jobs"][1]
        self.assertEqual([a["failure"] for a in b["attempts"]],
                         ["verification_failed", "upstream_check_failed", None])

    def test_retry_clears_earlier_checks_when_own_check_fails(self) -> None:
        self.counting_worker()
        check = "import sys; from pathlib import Path; n = len(Path('count.txt').read_text().splitlines()); "
        command = [sys.executable, "-c"]
        specs = [{"id": "A", "worktree": "first", "verify": command + [
                    check + "print('upstream failure'); sys.exit(1 if n == 2 else 0)"]},
                 {"id": "B", "worktree": "second", "depends_on": ["A"], "base_from": "A",
                  "verify": command + [check + "sys.exit(1 if n == 3 else 0)"]}]
        out = self.repo.parent / "out"
        report, _ = self.run_steps(specs, "--out-dir", str(out),
                                   jobs={"recheck_upstream": True, "max_attempts": {"B": 2}}, expected=1)
        b = report["jobs"][1]
        self.assertEqual(b["stop_reason"], "verification_failed")
        self.assertNotIn("upstream_checks", b)
        self.assertNotIn("upstream_checks", oj.load_job(b["job_id"]))
        self.assertFalse(any(out.glob("02_*.upstream_check.*")))

    def test_empty_upstream_failure_output_does_not_stop_retries(self) -> None:
        self.counting_worker()
        check = [sys.executable, "-c", "import sys; from pathlib import Path; "
                 "sys.exit(1 if len(Path('count.txt').read_text().splitlines()) > 1 else 0)"]
        specs = [{"id": "A", "worktree": "first", "verify": check},
                 {"id": "B", "worktree": "second", "depends_on": ["A"], "base_from": "A",
                  "verify": [sys.executable, "-c", "pass"]}]
        report, _ = self.run_steps(specs, jobs={"recheck_upstream": True, "max_attempts": {"B": 3}}, expected=1)
        b = report["jobs"][1]
        self.assertEqual((b["stop_reason"], len(b["attempts"])), ("upstream_check_failed", 3))

    def test_upstream_setup_failure_does_not_retry(self) -> None:
        self.counting_worker()
        check = [sys.executable, "-c", "import sys; from pathlib import Path; "
                 "sys.exit(2 if len(Path('count.txt').read_text().splitlines()) > 1 else 0)"]
        specs = [{"id": "A", "worktree": "first", "verify": check},
                 {"id": "B", "worktree": "second", "depends_on": ["A"], "base_from": "A",
                  "verify": [sys.executable, "-c", "pass"]}]
        report, _ = self.run_steps(specs, jobs={"recheck_upstream": True, "max_attempts": {"B": 3}}, expected=1)
        b = report["jobs"][1]
        self.assertEqual((b["stop_reason"], len(b["attempts"])), ("verification_setup", 1))

    def test_recheck_upstream_stops_a_step_that_breaks_an_earlier_check(self) -> None:
        out = self.repo.parent / "out"
        report, _ = self.run_steps(self.regression_steps(), "--out-dir", str(out),
                                   jobs={"recheck_upstream": True}, expected=1)
        a, b, c = report["jobs"]
        self.assertTrue(a["ok"])
        self.assertNotIn("upstream_checks", a)
        self.assertEqual((b["status"], b["stop_reason"], b["verified"]), ("failed", "upstream_check_failed", False))
        self.assertEqual([(check["step"], check["passed"]) for check in b["upstream_checks"]], [("A", False)])
        self.assertIn("AssertionError", Path(b["upstream_check_stderr_file"]).read_text(encoding="utf-8"))
        self.assertEqual((c["status"], c["stop_reason"]), ("skipped", "base_unverified"))
        record = oj.load_job(b["job_id"])
        self.assertEqual(record["upstream_checks"], b["upstream_checks"])
        self.assertFalse(record["verified"])
        self.assertNotIn("AssertionError", json.dumps(record))

    def test_recheck_upstream_off_keeps_todays_behavior(self) -> None:
        report, _ = self.run_steps(self.regression_steps())
        self.assertEqual(report["succeeded"], 3)
        self.assertNotIn("upstream_checks", json.dumps(report["jobs"]))

    def test_recheck_upstream_records_each_check_and_dry_run_plans_them(self) -> None:
        specs = self.regression_steps()
        specs[0]["verify"] = [sys.executable, "-c", "pass"]
        report, _ = self.run_steps(specs, "--dry-run", jobs={"recheck_upstream": True})
        self.assertIs(report["recheck_upstream"], True)
        self.assertEqual([row["upstream_checks"] for row in report["jobs"]], [[], ["A"], ["A", "B"]])
        report, _ = self.run_steps(specs, jobs={"recheck_upstream": True})
        self.assertEqual(report["succeeded"], 3)
        c = report["jobs"][2]
        self.assertEqual([(check["step"], check["passed"]) for check in c["upstream_checks"]],
                         [("A", True), ("B", True)])
        self.assertTrue(oj.load_job(c["job_id"])["verified"])

    def test_recheck_upstream_needs_verify_on_every_base_from_step(self) -> None:
        specs = self.regression_steps()
        del specs[2]["verify"]
        _, err = self.run_steps(specs, jobs={"recheck_upstream": True}, expected=2)
        self.assertIn("Job C needs verify, because recheck_upstream is on.", err)
        self.assertEqual(oj.recent_jobs(), [])

    def test_recheck_upstream_ignores_depends_on_without_base_from(self) -> None:
        specs = self.regression_steps()[:2]
        del specs[1]["base_from"]
        report, _ = self.run_steps(specs, jobs={"recheck_upstream": True})
        self.assertEqual(report["succeeded"], 2)
        self.assertEqual(report["jobs"][1].get("upstream_checks", []), [])

    def test_manual_checks_are_listed_as_not_run(self) -> None:
        jobs = {"manual_checks": {"a": [" Open /login and see the banner ", "Open /login and see the banner",
                                        "Ask design to sign off"]}}
        expected = {"step": "a", "checks": ["Open /login and see the banner", "Ask design to sign off"],
                    "run_by_relay": False}
        report, _ = self.run_steps([{"id": "a"}, {"id": "b"}], "--dry-run", jobs=jobs)
        self.assertEqual(report["manual_checks"], [expected])
        self.assertEqual(report["jobs"][0]["manual_checks"], expected["checks"])
        self.assertEqual(report["jobs"][1]["manual_checks"], [])
        self.install_workflow_worker({})
        report, _ = self.run_steps([{"id": "a"}, {"id": "b"}], jobs=jobs)
        row = report["jobs"][0]
        self.assertEqual(report["manual_checks"], [{**expected, "step_status": row["status"]}])
        self.assertEqual(row["manual_checks"], expected["checks"])
        self.assertEqual(oj.load_job(row["job_id"])["manual_checks"], expected["checks"])
        self.assertNotIn("manual_checks", oj.load_job(report["jobs"][1]["job_id"]))
        report, _ = self.run_steps([{"id": "a"}], "--dry-run")
        self.assertEqual(report["manual_checks"], [])

    def test_manual_checks_reject_bad_values_before_launch(self) -> None:
        for value in ([], {}, {"x": ["Open the page"]}, {"a": "Open the page"}, {"a": []}, {"a": ["  "]},
                      {"a": [3]}, {"a": ["two\nlines"]}, {"a": ["x" * 501]}, {"a": ["check"] * 21}):
            with self.subTest(value=value):
                _, err = self.run_steps([{"id": "a"}], "--dry-run", jobs={"manual_checks": value}, expected=2)
                self.assertIn("manual_checks", err)

    def test_approval_fields_are_validated_before_launch(self) -> None:
        specs = [{"id": "a"}, {"id": "b", "depends_on": ["a"]}]
        for jobs in ({"approve_before": []}, {"approve_before": "b"}, {"approve_before": ["x"]},
                     {"approve_before": ["a"]}, {"approve_before": [1]},
                     {"approve_before": ["b"], "approval_timeout_minutes": 0},
                     {"approve_before": ["b"], "approval_timeout_minutes": 1441},
                     {"approve_before": ["b"], "approval_timeout_minutes": "5"},
                     {"approve_before": ["b"], "approval_timeout_minutes": True},
                     {"approval_timeout_minutes": 5}):
            with self.subTest(jobs=jobs):
                _, err = self.run_steps(specs, "--dry-run", jobs=jobs, expected=2)
                self.assertRegex(err, "approve_before|approval_timeout_minutes|depends_on")
        report, _ = self.run_steps(specs, "--dry-run", jobs={"approve_before": ["b"]})
        self.assertEqual((report["approve_before"], report["approval_timeout_minutes"]), (["b"], 60))
        self.assertEqual([job["needs_approval"] for job in report["jobs"]], [False, True])
        report, _ = self.run_steps(specs, "--dry-run")
        self.assertEqual((report["approve_before"], report["approval_timeout_minutes"]), ([], None))

    def test_max_attempts_is_validated_before_launch(self) -> None:
        check = {"verify": ["true"], "worktree": "w"}
        specs = [{"id": "a", **check}, {"id": "b", "depends_on": ["a"]}]
        for value in ([], {}, {"x": 2}, {"a": 0}, {"a": 4}, {"a": "2"}, {"a": True}, {"a": 2.0}, {"b": 2}):
            with self.subTest(value=value):
                _, err = self.run_steps(specs, "--dry-run", jobs={"max_attempts": value}, expected=2)
                self.assertIn("max_attempts", err)
        producer = [{"id": "a", **check}, {"id": "b", "depends_on": ["a"], "results_from": ["a"]}]
        report, _ = self.run_steps(producer, "--dry-run", jobs={"max_attempts": {"a": 2}})
        self.assertEqual(report["jobs"][0]["max_attempts"], 2)
        self.assertTrue(report["jobs"][0]["produces_result"])
        report, _ = self.run_steps(specs, "--dry-run", jobs={"max_attempts": {"a": 3}})
        self.assertEqual(report["max_attempts"], {"a": 3})
        self.assertEqual([job["max_attempts"] for job in report["jobs"]], [3, 1])
        report, _ = self.run_steps(specs, "--dry-run")
        self.assertEqual(report["max_attempts"], {})

    def counting_worker(self, session: bool = False, replies: dict[str, dict] | None = None) -> Path:
        """Log each call, count the runs in the worker's tree, and answer like Claude."""
        calls = self.repo.parent / "calls.jsonl"
        fake = self.repo.parent / "claude"
        fake.write_text("#!" + sys.executable + "\nimport json, sys\nfrom pathlib import Path\n"
                        f"calls, session, replies = Path({str(calls)!r}), {session!r}, {replies or {}!r}\n"
                        "with calls.open('a') as log: log.write(json.dumps(sys.argv[1:]) + '\\n')\n"
                        "with Path('count.txt').open('a') as count: count.write('run\\n')\n"
                        "runs = len(Path('count.txt').read_text().splitlines())\n"
                        "Path(f'run{runs}.txt').write_text('edit')\n"
                        "reply = {'result': 'done', **({'session_id': 's1'} if session else {})}\n"
                        "reply.update(replies.get(sys.argv[-1].splitlines()[0], {}))\n"
                        "print(json.dumps({'num_turns': 2, **reply}))\n", encoding="utf-8")
        return calls

    def test_failed_check_retries_until_it_passes(self) -> None:
        calls = self.counting_worker()
        report, _ = self.run_steps([{"id": "a", "worktree": "w", "verify": PASS_SECOND}],
                                   jobs={"max_attempts": {"a": 3}})
        a = report["jobs"][0]
        self.assertEqual((a["ok"], a["verified"], len(a["attempts"])), (True, True, 2))
        record = oj.load_job(a["job_id"])
        self.assertEqual(len(record["attempts"]), 2)
        self.assertIn("retry_pending", [event["status"] for event in record["activity"]])
        second = json.loads(calls.read_text().splitlines()[1])[-1]
        self.assertIn("Correct the failure.", second)
        self.assertTrue(second.startswith("a\n"), second)

    def test_retry_escalation_is_a_top_level_boolean(self) -> None:
        for value in (1, "true", None, {}):
            with self.subTest(value=value):
                _, err = self.run_steps([{"id": "a"}], "--dry-run", jobs={"retry_escalation": value}, expected=2)
                self.assertIn("retry_escalation", err)
        _, err = self.run_steps([{"id": "a", "retry_escalation": True}], "--dry-run", expected=2)
        self.assertIn("retry_escalation", err)

    def test_retry_escalation_increases_effort_and_keeps_same_tree(self) -> None:
        calls = self.counting_worker(session=True)
        spec = {"id": "a", "worktree": "w", "task_type": "coding", "verify": PASS_SECOND,
                "extra_args": ["--verbose"]}
        report, _ = self.run_steps([spec], jobs={"max_attempts": {"a": 2}, "retry_escalation": True})
        a = report["jobs"][0]
        self.assertEqual([(row["model"], row["effort"]) for row in a["attempts"]],
                         [("claude-sonnet-5-6", "medium"), ("claude-sonnet-5-6", "high")])
        self.assertTrue(a["verified"])
        self.assertEqual(len(Path(a["cwd"], "count.txt").read_text().splitlines()), 2)
        second = json.loads(calls.read_text().splitlines()[1])
        self.assertIn("--resume", second)

    def test_retry_escalation_is_opt_in_and_respects_pins(self) -> None:
        for enabled, extra in ((False, {"task_type": "coding"}), (True, {}),
                               (True, {"task_type": "coding", "model": "claude-sonnet-5-6"})):
            with self.subTest(enabled=enabled, extra=extra):
                self.counting_worker()
                spec = {"id": "a", "worktree": "w", "verify": PASS_SECOND, **extra}
                report, _ = self.run_steps([spec], jobs={"max_attempts": {"a": 2}, "retry_escalation": enabled})
                attempts = report["jobs"][0]["attempts"]
                self.assertEqual(len(attempts), 2)
                self.assertEqual((attempts[0]["model"], attempts[0]["effort"]),
                                 (attempts[1]["model"], attempts[1]["effort"]))

    def test_retry_escalation_without_eligible_route_keeps_current_model(self) -> None:
        calls = self.counting_worker(session=True)
        spec = {"id": "a", "worktree": "w", "task_type": "coding", "verify": PASS_SECOND}
        with patch.object(oj, "route_report", return_value={"fallback_chain": []}):
            report, _ = self.run_steps([spec], jobs={"max_attempts": {"a": 2}, "retry_escalation": True})
        a = report["jobs"][0]
        self.assertTrue(a["verified"])
        self.assertEqual([(row["provider"], row["model"], row["effort"]) for row in a["attempts"]],
                         [("claude", "claude-sonnet-5-6", "medium")] * 2)
        self.assertIn("--resume", json.loads(calls.read_text().splitlines()[1]))

    def test_retry_escalation_routing_error_preserves_failed_attempt_and_other_steps(self) -> None:
        self.counting_worker()
        specs = [{"id": "a", "worktree": "first", "task_type": "coding", "verify": PASS_SECOND},
                 {"id": "b", "worktree": "second", "verify": ["true"]}]
        with patch.object(oj.WorkflowRun, "escalated_routes", side_effect=RuntimeError("fixture-private-detail")):
            report, _ = self.run_steps(specs, "--max-workers", "1", jobs={
                "max_attempts": {"a": 2}, "retry_escalation": True}, expected=1)
        a, b = report["jobs"]
        self.assertEqual((a["stop_reason"], len(a["attempts"]), b["ok"]), ("retry_routing_error", 1, True))
        self.assertEqual(a["attempts"][0]["failure"], "verification_failed")
        self.assertFalse(a["verified"])
        for row in (a, oj.load_job(a["job_id"])):
            self.assertIn("Check the routing configuration", row["runner_error"])
            self.assertNotIn("fixture-private-detail", json.dumps(row))
            self.assertIn("check_cwd", row)

    def test_retry_escalation_respects_global_model_pin(self) -> None:
        self.counting_worker()
        spec = {"id": "a", "worktree": "w", "task_type": "coding", "verify": PASS_SECOND}
        with patch.object(oj, "route_report", side_effect=AssertionError("model was pinned")):
            report, _ = self.run_steps([spec], "--model", "claude-haiku-5-5",
                                       jobs={"max_attempts": {"a": 2}, "retry_escalation": True})
        self.assertEqual([row["model"] for row in report["jobs"][0]["attempts"]], ["claude-haiku-5-5"] * 2)

    def test_retry_escalation_changes_model_in_fresh_session(self) -> None:
        self.counting_worker(session=True)
        self.install_codex_fixture(10)
        codex = self.repo.parent / "codex"
        codex.write_text(codex.read_text().replace('    Path("codex-started").touch()',
            '    assert "resume" not in sys.argv\n'
            '    assert "a\\n" in sys.argv[-1] and "Correct the failure." in sys.argv[-1]\n'
            '    with Path("count.txt").open("a") as count: count.write("run\\n")\n'
            '    Path("codex-started").touch()'))
        spec = {"id": "a", "worktree": "w", "task_type": "coding", "verify": PASS_SECOND}
        # Isolate the ordering from the machine's installed model catalog and quota.
        def routes(*args, **kwargs):
            allowed = kwargs["allowed_providers"]
            return {"fallback_chain": [{"provider": "codex", "model": "gpt-6.2-sol", "effort": "high",
                                         "available": "codex" in allowed}]}
        with patch.object(oj, "route_report", side_effect=routes):
            report, _ = self.run_steps([spec], jobs={"max_attempts": {"a": 2}, "retry_escalation": True})
        a = report["jobs"][0]
        self.assertTrue(a["verified"])
        self.assertEqual([row["provider"] for row in a["attempts"]], ["claude", "codex"])
        self.assertEqual([row["model"] for row in a["attempts"]], ["claude-sonnet-5-6", "gpt-6.2-sol"])
        self.assertTrue(Path(a["cwd"], "codex-started").exists())
        self.assertEqual(oj.load_job(a["job_id"])["provider"], "codex")
        self.assertEqual(report["by_provider"]["codex"]["usage_totals"]["output_tokens"], 1)
        self.assertEqual(report["by_provider"]["claude"]["total"], 0)

    def test_producer_retry_passes_only_the_final_result_to_consumer(self) -> None:
        for resume in (False, True):
            with self.subTest(resume=resume):
                calls = self.counting_worker(session=resume)
                calls.unlink(missing_ok=True)
                worker = self.repo.parent / "claude"
                answer = test_execution.ProducerResultTests.RESULT
                worker.write_text(worker.read_text().replace(
                    "print(json.dumps", f"if '--json-schema' in sys.argv:\n"
                    f"    reply['structured_output'] = dict({answer!r}, decisions=[f'producer-attempt-{{runs}}'])\n"
                    "print(json.dumps"))
                specs = [{"id": "a", "worktree": f"producer-{resume}", "verify": PASS_SECOND},
                         {"id": "b", "depends_on": ["a"], "results_from": ["a"]}]
                out = self.repo.parent / f"producer-retry-{resume}"
                report, _ = self.run_steps(specs, "--out-dir", str(out), jobs={"max_attempts": {"a": 2}})
                source, consumer = report["jobs"]
                self.assertEqual((source["ok"], source["verified"], source["result_status"]), (True, True, "valid"))
                self.assertEqual(oj.load_job(source["job_id"])["result_status"], "valid")
                self.assertEqual(len(source["attempts"]), 2)
                self.assertTrue(consumer["ok"])
                first, second, third = [json.loads(line) for line in calls.read_text().splitlines()]
                for argv in (first, second):
                    self.assertIn("--json-schema", argv)
                    self.assertIn(PRODUCER_INSTRUCTION, argv[-1])
                self.assertEqual("--resume" in second, resume)
                self.assertIn("Correct the failure.", second[-1])
                self.assertIn("producer-attempt-2", third[-1])
                self.assertNotIn("producer-attempt-1", third[-1])
                stream = Path(source["stdout_file"]).read_text()
                self.assertIn("producer-attempt-2", stream)
                self.assertNotIn("producer-attempt-1", stream)
                self.assertNotIn("producer-attempt-", json.dumps(report))

    def test_producer_retry_does_not_reuse_result_when_final_result_is_missing(self) -> None:
        calls = self.counting_worker()
        worker = self.repo.parent / "claude"
        answer = dict(test_execution.ProducerResultTests.RESULT, decisions=["first-answer"])
        worker.write_text(worker.read_text().replace(
            "print(json.dumps", f"if runs == 1: reply['structured_output'] = {answer!r}\nprint(json.dumps"))
        specs = [{"id": "a", "worktree": "producer", "verify": PASS_SECOND},
                 {"id": "b", "depends_on": ["a"], "results_from": ["a"]}]
        out = self.repo.parent / "producer-retry"
        report, _ = self.run_steps(specs, "--out-dir", str(out), jobs={"max_attempts": {"a": 2}}, expected=1)
        source, consumer = report["jobs"]
        self.assertNotEqual(source["result_status"], "valid")
        self.assertEqual(len(source["attempts"]), 2)
        self.assertIn(consumer["stop_reason"], ("result_missing", "result_invalid"))
        self.assertEqual(len(calls.read_text().splitlines()), 2)
        self.assertNotIn("first-answer", Path(source["stdout_file"]).read_text())

    def test_retry_timeout_clears_previous_snapshot_and_check(self) -> None:
        self.counting_worker()
        worker = self.repo.parent / "claude"
        worker.write_text(worker.read_text().replace("print(json.dumps", "if runs > 1:\n    import time; time.sleep(5)\nprint(json.dumps"))
        specs = [{"id": "A", "worktree": "first", "verify": PASS_SECOND, "timeout": 2},
                 {"id": "B", "worktree": "second", "depends_on": ["A"], "base_from": "A"}]
        report, _ = self.run_steps(specs, "--out-dir", str(self.repo.parent / "out"),
                                   jobs={"max_attempts": {"A": 2}}, expected=1)
        a, b = report["jobs"]
        record = oj.load_job(a["job_id"])
        self.assertEqual((a["stop_reason"], len(a["attempts"]), b["status"]), ("timed_out", 2, "skipped"))
        for row in (a, record):
            for field in ("snapshot_commit", "check_cwd", "check_stdout_file", "check_stderr_file"):
                self.assertNotIn(field, row)
        second_run = [event for event in record["activity"] if event["status"] == "running"][-1]
        self.assertEqual(second_run["phase"], "worker")
        self.assertEqual(record["phase"], "worker")

    def test_retry_quota_stop_preserves_detail(self) -> None:
        self.counting_worker()
        real = oj.execute_single_run

        def run(**kwargs):
            if kwargs["job"].data["attempts"]:
                raise oj.QuotaExhausted("fixture quota exhausted")
            return real(**kwargs)

        with patch.object(oj, "execute_single_run", side_effect=run):
            report, _ = self.run_steps([{"id": "a", "worktree": "w", "verify": PASS_SECOND}],
                                       jobs={"max_attempts": {"a": 2}}, expected=1)
        a = report["jobs"][0]
        self.assertEqual((a["stop_reason"], len(a["attempts"])), ("provider_stopped", 1))
        for row in (a, oj.load_job(a["job_id"])):
            self.assertEqual(row["retry_stop_detail"], "fixture quota exhausted")
            self.assertEqual(row["recommended_action"], "fallback_now")
            self.assertFalse(row.get("rate_limited"))

    def test_retry_runner_error_preserves_first_attempt_metrics(self) -> None:
        self.counting_worker(replies={"a": {"total_cost_usd": 1.25}})
        real = oj.execute_single_run

        def run(**kwargs):
            if kwargs["job"].data["attempts"]:
                raise RuntimeError("fixture runner error")
            return real(**kwargs)

        with patch.object(oj, "execute_single_run", side_effect=run):
            report, _ = self.run_steps([{"id": "a", "worktree": "w", "verify": PASS_SECOND}],
                                       jobs={"max_attempts": {"a": 2}}, expected=1)
        a = report["jobs"][0]
        self.assertEqual((a["stop_reason"], len(a["attempts"])), ("worker_error", 2))
        metrics = json.loads((self.cache / "metrics" / f"{a['job_id']}.json").read_text())
        self.assertEqual(metrics["attempts"], a["attempts"][:1])

    def test_retried_step_reports_the_cost_and_changes_of_all_attempts(self) -> None:
        reply = {"total_cost_usd": 1.25, "usage": {"input_tokens": 10, "output_tokens": 5}}
        self.counting_worker(replies={"a": reply})
        report, _ = self.run_steps([{"id": "a", "worktree": "w", "verify": PASS_SECOND}],
                                   jobs={"max_attempts": {"a": 2}})
        a = report["jobs"][0]
        self.assertEqual(len(a["attempts"]), 2)
        self.assertEqual(a["total_cost_usd"], 2.5)
        self.assertEqual(a["usage"]["output_tokens"], 10)
        self.assertEqual(report["total_cost_usd"], 2.5)
        for changed in (a["dirty_files"], oj.load_job(a["job_id"])["changed_files"]):
            self.assertTrue({"?? run1.txt", "?? run2.txt"} <= set(changed), changed)

    def test_workflow_budget_reserves_before_concurrent_launch(self) -> None:
        calls = self.counting_worker(replies={"a": {"total_cost_usd": 0.6}, "b": {"total_cost_usd": 0.6}})
        specs = [{"id": step, "worktree": step, "max_budget_usd": 0.6} for step in ("a", "b")]
        report, _ = self.run_steps(specs, "--max-workers", "2", jobs={"workflow_budget_usd": 1}, expected=1)
        self.assertEqual(len(calls.read_text().splitlines()), 1)
        first, second = report["jobs"]
        self.assertEqual(first["workflow_budget_charge_usd"], 0.6)
        self.assertEqual(second["stop_reason"], "workflow_budget_reached")
        record = oj.load_job(second["job_id"])
        self.assertEqual(record["status"], "skipped")
        self.assertEqual(record["workflow_budget_reservation_usd"], 0.6)
        self.assertEqual(report["workflow_budget_charge_usd"], 0.6)

    def test_workflow_budget_releases_unused_reservation(self) -> None:
        calls = self.counting_worker(replies={step: {"total_cost_usd": 0.4} for step in ("a", "b")})
        specs = [{"id": step, "worktree": step, "max_budget_usd": 0.6} for step in ("a", "b")]
        report, _ = self.run_steps(specs, "--max-workers", "2", jobs={"workflow_budget_usd": 1})
        self.assertEqual(len(calls.read_text().splitlines()), 2)
        self.assertEqual(report["workflow_budget_charge_usd"], 0.8)

    def test_workflow_budget_charges_unknown_attempts(self) -> None:
        self.counting_worker()
        specs = [{"id": step, "worktree": step, "max_budget_usd": 0.6} for step in ("a", "b")]
        report, _ = self.run_steps(specs, jobs={"workflow_budget_usd": 1}, expected=1)
        self.assertEqual(report["jobs"][0]["workflow_budget_charge_usd"], 0.6)
        self.assertEqual(report["jobs"][1]["stop_reason"], "workflow_budget_reached")

    def test_workflow_budget_charges_failed_retry_attempts(self) -> None:
        self.counting_worker(replies={"a": {"total_cost_usd": 0.3}})
        specs = [{"id": "a", "worktree": "w", "verify": PASS_SECOND, "max_budget_usd": 0.8}]
        report, _ = self.run_steps(specs, jobs={"workflow_budget_usd": 1, "max_attempts": {"a": 2}})
        self.assertEqual(report["jobs"][0]["workflow_budget_charge_usd"], 0.6)

    def test_workflow_budget_costs_prefer_reported_and_then_estimated(self) -> None:
        amounts = [{"cost_usd": 0.1, "estimated_cost_usd": 0.9},
                   {"cost_usd": None, "estimated_cost_usd": 0.2}]
        self.assertEqual(float(oj.workflow_charge(amounts, 1)), 0.3)
        self.assertEqual(float(oj.workflow_charge(amounts + [{}], 1)), 1.0)
        self.assertEqual(float(oj.workflow_charge(amounts + [{}], 0.1)), 0.3)

    def test_workflow_budget_requires_per_step_reservations(self) -> None:
        self.run_steps([{"id": "a"}], "--dry-run", jobs={"workflow_budget_usd": 1}, expected=2)
        for limit in (None, True, 0, -1, "1"):
            with self.subTest(limit=limit):
                self.run_steps([{"id": "a", "max_budget_usd": 1}], "--dry-run",
                               jobs={"workflow_budget_usd": limit}, expected=2)

    def test_step_without_max_attempts_runs_once(self) -> None:
        self.counting_worker()
        report, _ = self.run_steps([{"id": "a", "worktree": "w", "verify": PASS_SECOND}], expected=1)
        a = report["jobs"][0]
        self.assertEqual((a["stop_reason"], len(a["attempts"])), ("verification_failed", 1))

    def test_same_check_failure_twice_stops_retries(self) -> None:
        self.counting_worker()
        fail = [sys.executable, "-c", "import sys; print('same'); sys.exit(1)"]
        report, _ = self.run_steps([{"id": "a", "worktree": "w", "verify": fail}],
                                   jobs={"max_attempts": {"a": 3}}, expected=1)
        a = report["jobs"][0]
        self.assertEqual((a["stop_reason"], len(a["attempts"])), ("repeated_failure", 2))

    def test_setup_failure_of_the_check_is_not_retried(self) -> None:
        self.counting_worker()
        setup = [sys.executable, "-c", "raise SystemExit(2)"]
        report, _ = self.run_steps([{"id": "a", "worktree": "w", "verify": setup}],
                                   jobs={"max_attempts": {"a": 3}}, expected=1)
        a = report["jobs"][0]
        self.assertEqual((a["stop_reason"], len(a["attempts"])), ("verification_setup", 1))

    def test_retry_resumes_a_resumable_session(self) -> None:
        calls = self.counting_worker(session=True)
        self.run_steps([{"id": "a", "worktree": "w", "verify": PASS_SECOND}], jobs={"max_attempts": {"a": 2}})
        second = json.loads(calls.read_text().splitlines()[1])
        self.assertEqual(second[second.index("--resume") + 1], "s1")
        self.assertTrue(second[-1].startswith("Local verification exited with code 1."), second[-1])

    def test_unknown_cost_stops_a_retry_under_a_budget(self) -> None:
        self.counting_worker()
        spec = {"id": "a", "worktree": "w", "verify": PASS_SECOND, "max_budget_usd": 5}
        report, _ = self.run_steps([spec], jobs={"max_attempts": {"a": 3}}, expected=1)
        a = report["jobs"][0]
        self.assertEqual((a["stop_reason"], len(a["attempts"])), ("usage_unknown", 1))

    def test_cancel_while_retry_pending_stops_the_step(self) -> None:
        self.counting_worker()
        real = oj.verify_in_tree

        def check_then_cancel(job, *rest):
            result = real(job, *rest)
            oj.control(job.key, "cancel")
            return result

        with patch.object(oj, "verify_in_tree", side_effect=check_then_cancel):
            report, _ = self.run_steps([{"id": "a", "worktree": "w", "verify": PASS_SECOND}],
                                       jobs={"max_attempts": {"a": 3}}, expected=1)
        a = report["jobs"][0]
        self.assertEqual((a["stop_reason"], len(a["attempts"])), ("cancelled", 1))

    def test_shared_workspace_step_retries_in_place(self) -> None:
        self.counting_worker()
        report, _ = self.run_steps([{"id": "a", "verify": PASS_SECOND}], jobs={"max_attempts": {"a": 2}})
        a = report["jobs"][0]
        self.assertEqual((a["verified"], len(a["attempts"])), (True, 2))
        self.assertEqual(len((self.repo / "count.txt").read_text().splitlines()), 2)

    def test_tripped_breaker_stops_a_retry(self) -> None:
        self.counting_worker(replies={"b": {"is_error": True, "error": "rate_limit_error"}})
        wait_for_b = [sys.executable, "-c",
                      "import json, sys, time; from pathlib import Path\n"
                      "for _ in range(2000):\n"
                      "    rows = [json.loads(p.read_text()) for p in Path(sys.argv[1]).glob('*.json')]\n"
                      "    if any(r.get('step_id') == 'b' and r['status'] == 'quota_blocked' for r in rows): break\n"
                      "    time.sleep(0.005)\n"
                      "sys.exit(1)", str(self.cache / "jobs")]
        specs = [{"id": "a", "worktree": "w", "verify": wait_for_b}, {"id": "b"}]
        report, _ = self.run_steps(specs, "--max-workers", "2", jobs={"max_attempts": {"a": 3}}, expected=1)
        a = report["jobs"][0]
        self.assertEqual((a["stop_reason"], len(a["attempts"])), ("provider_stopped", 1))

    def decide_when_waiting(self, step: str, action: str, reason: str | None = None) -> Thread:
        """Approve or reject the step from another thread, as a user in another terminal would."""
        def decide() -> None:
            for _ in range(2000):
                for path in (self.cache / "jobs").glob("*.json"):
                    record = json.loads(path.read_text())
                    if record.get("step_id") == step and record["status"] == "awaiting_step_approval":
                        oj.control(record["job_id"], action, reason=reason)
                        return
                time.sleep(0.005)
        thread = Thread(target=decide)
        thread.start()
        return thread

    def test_approved_step_starts_after_the_decision(self) -> None:
        self.install_workflow_worker({})
        jobs = {"approve_before": ["b"], "manual_checks": {"a": ["Open the page"]}}
        with patch.object(oj, "APPROVAL_POLL_SECONDS", 0.01):
            thread = self.decide_when_waiting("b", "approve-step")
            report, err = self.run_steps([{"id": "a"}, {"id": "b", "depends_on": ["a"]}], jobs=jobs)
            thread.join()
        b = report["jobs"][1]
        self.assertTrue(b["ok"], b)
        self.assertEqual(b["approval"]["decision"], "approved")
        self.assertEqual(b["approval"]["source"], "cli")
        self.assertEqual(b["approval"]["checklist"], [{"step": "a", "manual_checks": ["Open the page"]}])
        self.assertIn("Step b waits for your approval of a", err)
        record = oj.load_job(b["job_id"])
        self.assertIn("awaiting_step_approval", [event["status"] for event in record["activity"]])
        self.assertFalse(job_path(b["job_id"]).with_suffix(".approval").exists())

    def gate_details(self, *args: str, specs: list[dict] | None = None) -> tuple[dict, dict, str]:
        """Run a workflow, and read the dashboard details of step b while it waits for approval."""
        result = dict(test_execution.ProducerResultTests.RESULT, decisions=["plan-marker-71c3"], warnings=[])
        self.install_workflow_worker({"a": {"structured_output": result}})
        details = {}
        control = oj.control

        def decide(job_id: str, *rest: object, **options: object) -> object:
            details.update(dashboard.snapshot(5, {}, live=True, selected=job_id)["detail"])
            return control(job_id, *rest, **options)

        with patch.object(oj, "APPROVAL_POLL_SECONDS", 0.01), patch.object(oj, "control", decide):
            thread = self.decide_when_waiting("b", "approve-step")
            report, err = self.run_steps(
                specs or [{"id": "a"}, {"id": "b", "depends_on": ["a"], "results_from": ["a"]}],
                "--compact", *args, jobs={"approve_before": ["b"]})
            thread.join()
        self.assertNotIn("plan-marker", json.dumps(report) + err + json.dumps(self.cli("jobs")))
        for path in (self.cache / "jobs").glob("*.json"):
            self.assertNotIn("plan-marker", path.read_text())
        return report, details, err

    def test_user_can_read_a_producer_result_at_the_gate(self) -> None:
        report, details, err = self.gate_details()
        [shown] = details["approval_results"]
        self.assertEqual((shown["step"], shown["job_id"]), ("a", report["jobs"][0]["job_id"]))
        self.assertIn("Decisions\n- plan-marker-71c3", shown["saved_text"]["answer"])
        self.assertNotIn("Warnings", shown["saved_text"]["answer"])
        self.assertNotIn("answer_withheld", shown["saved_text"])
        self.assertIn("Read their results in the dashboard.", err)
        # After the decision, the text stays in the details of the producer only.
        for job, visible in zip(report["jobs"], (True, False)):
            detail = dashboard.snapshot(5, {}, live=True, selected=job["job_id"])["detail"]
            self.assertEqual("plan-marker" in json.dumps(detail), visible)
            self.assertNotIn("approval_results", detail)

    def test_gate_does_not_save_a_result_when_saving_is_off(self) -> None:
        _, details, err = self.gate_details("--no-record-job-text")
        self.assertIsNone(details["approval_results"][0]["saved_text"])
        self.assertIs(details["record_job_text"], False)
        self.assertFalse(list((self.cache / "job-text").glob("*.json")))
        self.assertIn("Relay does not save their results, because saving prompts and answers is off.", err)

    def test_gate_saves_only_the_results_that_it_needs(self) -> None:
        specs = [{"id": "a"}, {"id": "b", "depends_on": ["a"], "results_from": ["a"]},
                 {"id": "other"}, {"id": "last", "depends_on": ["other"], "results_from": ["other"]}]
        result = dict(test_execution.ProducerResultTests.RESULT, decisions=["other-marker"])
        install = self.install_workflow_worker
        with patch.object(self, "install_workflow_worker",
                          lambda replies: install({**replies, "other": {"structured_output": result}})):
            report, _, _ = self.gate_details(specs=specs)
        saved = load_job_text(report["jobs"][2]["job_id"])
        self.assertEqual(saved["answer_withheld"], "workflow_result")
        self.assertNotIn("answer", saved)

    def test_gate_opens_when_a_result_cannot_be_saved(self) -> None:
        save = oj.save_job_text

        def fail_for_the_result(key: str, **parts: object) -> None:
            if "plan-marker" in str(parts.get("answer")):
                raise OSError("disk full")
            save(key, **parts)

        with patch.object(oj, "save_job_text", fail_for_the_result):
            _, details, err = self.gate_details()
        self.assertEqual(details["approval_results"][0]["saved_text"]["answer_withheld"], "workflow_result")
        self.assertIn("cannot save the result of step a", err)

    def test_rejected_step_is_skipped_with_the_reason(self) -> None:
        self.install_workflow_worker({})
        specs = [{"id": "a"}, {"id": "b", "depends_on": ["a"]}, {"id": "c", "depends_on": ["b"]}]
        with patch.object(oj, "APPROVAL_POLL_SECONDS", 0.01):
            thread = self.decide_when_waiting("b", "reject-step", reason="The diff touches billing")
            report, _ = self.run_steps(specs, jobs={"approve_before": ["b"]}, expected=1)
            thread.join()
        a, b, c = report["jobs"]
        self.assertTrue(a["ok"])
        self.assertEqual((b["status"], b["stop_reason"], b["blocked_by"]), ("skipped", "approval_rejected", ["a"]))
        self.assertEqual(b["approval"]["reason"], "The diff touches billing")
        self.assertIsNone(b["returncode"])
        self.assertEqual(c["stop_reason"], "prerequisite_failed")
        self.assertEqual(oj.load_job(b["job_id"])["approval"]["decision"], "rejected")

    def test_approval_wait_ends_at_the_timeout(self) -> None:
        self.install_workflow_worker({})
        jobs = {"approve_before": ["b"], "approval_timeout_minutes": 1}
        with patch.object(oj, "APPROVAL_POLL_SECONDS", 0.01), patch.object(oj, "SECONDS_PER_MINUTE", 0.05):
            report, _ = self.run_steps([{"id": "a"}, {"id": "b", "depends_on": ["a"]}], jobs=jobs, expected=1)
        b = report["jobs"][1]
        self.assertEqual((b["status"], b["stop_reason"]), ("skipped", "approval_timeout"))
        self.assertEqual(b["approval"]["decision"], "timed_out")

    def test_cancel_ends_the_approval_wait(self) -> None:
        self.install_workflow_worker({})
        with patch.object(oj, "APPROVAL_POLL_SECONDS", 0.01):
            thread = self.decide_when_waiting("b", "cancel")
            report, _ = self.run_steps([{"id": "a"}, {"id": "b", "depends_on": ["a"]}],
                                       jobs={"approve_before": ["b"]}, expected=1)
            thread.join()
        self.assertEqual(report["jobs"][1]["status"], "cancelled")

    def test_step_decisions_need_a_waiting_step_and_one_decision(self) -> None:
        job = Job(task="parallel", step_id="b")
        job.update("completed")
        with self.assertRaisesRegex(ValueError, "awaits approval"):
            oj.control(job.key, "approve-step")
        with job.track():
            job.update("awaiting_step_approval")
            with self.assertRaisesRegex(ValueError, "reason"):
                oj.control(job.key, "reject-step", reason="  ")
            with self.assertRaisesRegex(ValueError, "reason"):
                oj.control(job.key, "reject-step", reason="two\nlines")
            self.assertEqual(oj.control(job.key, "approve-step", source="dashboard")["step_decision"], "approved")
            with self.assertRaisesRegex(ValueError, "already recorded"):
                oj.control(job.key, "reject-step", reason="late")
            self.assertEqual(job.step_decision()["source"], "dashboard")
            job.path.with_suffix(".approval").write_text('{"decision": "maybe"}')
            self.assertEqual(job.step_decision()["decision"], "rejected")
            job.path.with_suffix(".approval").write_text("{")
            self.assertEqual(job.step_decision()["decision"], "rejected")
            job.update("completed")
        self.assertFalse(job.path.with_suffix(".approval").exists())

    def test_step_decision_commands(self) -> None:
        job = Job(task="parallel", step_id="b")
        with job.track():
            job.update("awaiting_step_approval")
            result = self.cli("reject-step", job.key, "--reason", "Not now")
            self.assertEqual(result["step_decision"], "rejected")
            self.assertEqual(job.step_decision()["reason"], "Not now")
            job.update("completed")

    def test_recheck_upstream_without_base_from_warns(self) -> None:
        self.install_workflow_worker({})
        _, err = self.run_steps([{"id": "a"}, {"id": "b"}], jobs={"recheck_upstream": True})
        self.assertIn("Warning: recheck_upstream is on, but no step uses base_from.", err)

    def test_check_without_timeout_gets_the_default_limit(self) -> None:
        self.install_workflow_worker({})
        seen = []
        original = oj.execute_subprocess

        def spy(cmd, cwd, timeout=None, **kwargs):
            seen.append((cmd, timeout))
            return original(cmd, cwd, timeout, **kwargs)

        check = [sys.executable, "-c", "pass"]
        with patch.object(oj, "execute_subprocess", spy):
            self.run_steps([{"id": "a", "worktree": "w", "verify": check}])
        self.assertIn((check, oj.DEFAULT_CHECK_TIMEOUT), seen)

    def test_runner_error_saves_no_worker_metrics(self) -> None:
        with patch.object(oj, "execute_single_run", side_effect=RuntimeError("fixture")), \
                patch.object(oj, "save_metrics") as saved:
            report, _ = self.run_steps([{"id": "a"}], expected=1)
        self.assertIn("Worker error", report["jobs"][0]["stderr"])
        saved.assert_not_called()

    def test_base_from_consumer_without_a_commit_raises_a_clear_error(self) -> None:
        def run_consumer(plans, graph, workers, run, on_skip, sources):
            return [run(plans[1], {})]

        with patch.object(oj, "schedule", run_consumer):
            _, err = self.run_steps(self.snapshot_steps(), expected=2)
        self.assertIn("Step B has no verified commit from A.", err)

    def test_check_output_files_need_out_dir(self) -> None:
        specs = self.snapshot_steps()
        a, _ = self.parallel(specs)["jobs"]
        self.assertNotIn("check_stdout_file", a)
        self.assertTrue(Path(oj.load_job(a["job_id"])["check_cwd"]).is_dir())

    def test_rejected_snapshot_skips_consumer(self) -> None:
        specs = self.snapshot_steps()
        fake = self.repo.parent / "claude"
        with fake.open("a", encoding="utf-8") as script:
            script.write("Path('outside').symlink_to('../outside')\n")
        a, b = self.parallel(specs, expected=1)["jobs"]
        self.assertFalse(a["ok"])
        self.assertEqual(a["stop_reason"], "snapshot_rejected")
        self.assertEqual(oj.load_job(a["job_id"])["snapshot_rejection"], "outside_link")
        self.assertEqual((b["status"], b["stop_reason"]), ("skipped", "snapshot_rejected"))
        self.assertEqual(oj.load_job(b["job_id"])["blocked_by"], ["A"])
        self.assertFalse(list((self.cache / "worktrees").glob("*/checked")))

    def test_nested_repo_rejects_snapshot_and_independent_step_runs(self) -> None:
        specs = self.snapshot_steps()
        specs[1]["results_from"] = ["A"]
        specs.append({"id": "independent", "worktree": "third"})
        with (self.repo.parent / "claude").open("a", encoding="utf-8") as script:
            script.write("if step == 'A':\n"
                         "    import subprocess\n"
                         "    subprocess.run(['git', 'init', '-q', 'sub'], check=True)\n"
                         "    Path('sub/a.txt').touch()\n")

        report = self.parallel(specs, "--max-workers", "1", expected=1)
        a, b, other = report["jobs"]
        self.assertFalse(a["ok"])
        self.assertFalse(a["verified"])
        self.assertEqual((a["status"], a["stop_reason"]), ("failed", "snapshot_rejected"))
        self.assertTrue(a["runner_error"])
        self.assertNotIn("sub/", a["runner_error"])
        self.assertEqual((b["status"], b["stop_reason"]), ("skipped", "snapshot_rejected"))
        self.assertEqual(b["blocked_by"], ["A"])
        self.assertTrue(other["ok"])
        self.assertTrue((Path(other["cwd"]) / "independent.txt").is_file())
        for counts in (report, report["by_provider"]["claude"]):
            self.assertEqual((counts["failed"], counts["skipped"], counts["succeeded"]), (1, 1, 1))
        marker = test_execution.ProducerResultTests.RESULT["decisions"][0]
        self.assertNotIn(marker, json.dumps([report, oj.load_job(a["job_id"])]))
        self.assertFalse(list((self.cache / "worktrees").glob("*/checked")))
        self.assertEqual(test_execution.git(self.repo, "for-each-ref", "refs/relay/workflows/"), "")

    def test_check_worktree_errors_reject_snapshot_without_error_details(self) -> None:
        specs = self.snapshot_steps()
        specs[1]["results_from"] = ["A"]
        marker = test_execution.ProducerResultTests.RESULT["decisions"][0]
        for error in (OSError(marker), subprocess.CalledProcessError(1, ["git", marker]),
                      subprocess.TimeoutExpired(["git", marker], 120)):
            def prepare(cwd, name, dry_run, *, commit):
                if name == "check":
                    raise error
                return runtime_state.prepare_tree(cwd, name, dry_run, commit=commit)

            with self.subTest(error=type(error).__name__), patch.object(oj, "prepare_tree", side_effect=prepare):
                report = self.parallel(specs, expected=1)
                a, b = report["jobs"]
                self.assertFalse(a["ok"])
                self.assertTrue(a["runner_error"])
                self.assertEqual((b["status"], b["stop_reason"]), ("skipped", "snapshot_rejected"))
                self.assertNotIn(marker, json.dumps([report, oj.load_job(a["job_id"])]))
                self.assertEqual(test_execution.git(self.repo, "for-each-ref", "refs/relay/workflows/"), "")

    def test_interrupted_check_blocks_inheritance(self) -> None:
        specs = self.snapshot_steps()
        specs[0].update(timeout=2, verify=[sys.executable, "-c", "import time; time.sleep(10)"])
        run = oj.execute_subprocess

        def cancel_check(cmd, cwd, **kwargs):
            if not kwargs.get("mark_as_worker"):
                oj.control(kwargs["job"].key, "cancel")
            return run(cmd, cwd, **kwargs)

        for reason, status, code in (("cancelled", "cancelled", 130), ("timeout", "timed_out", 124)):
            execute = cancel_check if reason == "cancelled" else run
            with self.subTest(reason=reason), patch.object(oj, "execute_subprocess", side_effect=execute):
                a, b = self.parallel(specs, expected=1)["jobs"]
                job = oj.load_job(a["job_id"])
                self.assertEqual((job["status"], job["stop_reason"]), (status, reason))
                self.assertFalse(a["ok"])
                self.assertTrue(a[status])
                attempt, = job["attempts"]
                self.assertEqual((attempt["failure"], attempt["check_exit"]), (reason, code))
                self.assertFalse(attempt["verified"])
                # A cancelled source cancels its consumer. A timed-out check is a failed check.
                self.assertEqual(b["stop_reason"],
                                 "prerequisite_cancelled" if reason == "cancelled" else "base_unverified")

    def test_failed_worker_does_not_snapshot_or_verify(self) -> None:
        specs = self.snapshot_steps()
        with (self.repo.parent / "claude").open("a", encoding="utf-8") as script:
            script.write("sys.exit(1)\n")
        a, b = self.parallel(specs, expected=1)["jobs"]
        job = oj.load_job(a["job_id"])
        self.assertNotIn("snapshot_commit", job)
        attempt, = job["attempts"]
        self.assertTrue(attempt["verification_expected"])
        self.assertFalse(attempt["worker_ok"])
        self.assertIsNone(attempt["check_exit"])
        self.assertEqual(b["stop_reason"], "base_unverified")

    def test_verify_runs_for_a_step_without_consumers(self) -> None:
        row, = self.parallel(self.snapshot_steps()[:1], "--no-record-metrics")["jobs"]
        self.assertTrue((Path(row["cwd"]) / "checked").exists())
        job = oj.load_job(row["job_id"])
        self.assertTrue(job["verified"])
        self.assertNotIn("snapshot_commit", job)
        self.assertFalse(list((self.cache / "metrics").glob("*.json")))

    def test_refs_are_deleted_after_success_and_error(self) -> None:
        other = self.repo.parent / "other"
        self.git("clone", "--local", str(self.repo), str(other))
        specs = self.snapshot_steps()
        specs.extend([dict(specs[0], id="C", cwd=str(other)),
                      dict(specs[1], id="D", cwd=str(other), depends_on=["C"], base_from="C")])
        run = oj.execute_subprocess
        for fail in (False, True):
            seen = []

            def observe(cmd, cwd, **kwargs):
                if not kwargs.get("mark_as_worker"):
                    job = kwargs["job"]
                    ref = runtime_state.workflow_ref(job.data["workflow_id"], job.key)
                    self.assertEqual(test_execution.git(cwd, "rev-parse", ref).strip(), self.head(cwd))
                    seen.append(job.data["step_id"])
                    if fail and len(seen) == 2:
                        raise RuntimeError("check interrupted")
                return run(cmd, cwd, **kwargs)

            with self.subTest(fail=fail), patch.object(oj, "execute_subprocess", side_effect=observe):
                report = self.parallel(specs, "--max-workers", "1", expected=1 if fail else 0)
                a, b, c, d = report["jobs"]
                self.assertTrue(a["ok"] and b["ok"])
                if fail:
                    self.assertEqual((c["status"], c["stop_reason"]), ("failed", "snapshot_rejected"))
                    self.assertNotIn("check interrupted", c["runner_error"])
                    self.assertEqual((d["status"], d["stop_reason"]), ("skipped", "snapshot_rejected"))
                    self.assertEqual((report["failed"], report["skipped"], report["succeeded"]), (1, 1, 2))
                self.assertEqual(seen, ["A", "C"])
                for repo in (self.repo, other):
                    self.assertEqual(test_execution.git(repo, "for-each-ref", "refs/relay/workflows/"), "")

    def test_two_consumers_share_one_snapshot(self) -> None:
        specs = self.snapshot_steps()
        specs.append(dict(specs[1], id="C", worktree="third"))
        a, b, c = [oj.load_job(row["job_id"]) for row in self.parallel(specs)["jobs"]]
        self.assertIn("snapshot_commit", a)
        self.assertEqual(len(list((self.cache / "worktrees").glob("*/checked"))), 1)
        self.assertNotEqual(b["cwd"], c["cwd"])
        for job in (b, c):
            self.assertEqual(self.head(Path(job["cwd"])), a["snapshot_commit"])

    def test_consumer_prompt_contains_source_results_in_order(self) -> None:
        # Force b to finish first without relying on process timings.
        specs = [{"id": "a", "depends_on": ["b"]}, {"id": "b"},
                 {"id": "c", "depends_on": ["b", "a"], "results_from": ["a", "b"]}]
        answers = {key: dict(test_execution.ProducerResultTests.RESULT, decisions=["from-" + key])
                   for key in ("a", "b")}
        self.install_workflow_worker({key: {"structured_output": value} for key, value in answers.items()})
        with patch.object(oj, "execute_subprocess", wraps=oj.execute_subprocess) as run:
            report = self.parallel(specs)
        prompts = [call.args[0][-1] for call in run.call_args_list]
        self.assertEqual([p.splitlines()[0] for p in prompts], ["b", "a", "c"])
        self.assertNotIn("Upstream results", prompts[1])
        block = render_upstream(list(answers.items()))
        self.assertEqual(prompts[2], "c\n\n" + block)
        self.assertLess(prompts[2].index("source a"), prompts[2].index("source b"))
        row = report["jobs"][2]
        job = oj.load_job(row["job_id"])
        self.assertEqual(job["upstream_sources"], ["a", "b"])
        self.assertEqual(job["upstream_chars"], len(block))
        self.assertEqual(job["upstream_estimated_tokens"], (len(block) + 3) // 4)
        self.assertEqual(row["upstream_sources"], ["a", "b"])
        self.assertEqual(row["upstream_chars"], len(block))

    def test_producer_host_quota_message_reaches_parallel_output(self) -> None:
        specs = [{"id": "a"}, {"id": "b", "depends_on": ["a"], "results_from": ["a"]}]
        source = self.parallel(specs, "--host-provider", "claude", expected=1)["jobs"][0]
        self.assertEqual(source["stop_reason"], "provider_stopped")
        self.assertTrue(source["host_quota_blocked"])
        self.assertIn("claude host quota is unknown", source["skip_reason"])
        self.assertIn("--allow-unknown-host-quota", source["skip_reason"])

    def test_producer_result_stays_private(self) -> None:
        marker = "private-answer-239b"
        result = dict(test_execution.ProducerResultTests.RESULT, decisions=[marker])
        specs = [{"id": "a"}, {"id": "b", "depends_on": ["a"], "results_from": ["a"]},
                 {"id": "queued"}, {"id": "last", "depends_on": ["queued"], "results_from": ["queued"]}]
        for compact in (False, True):
            for failed in (False, True):
                with self.subTest(compact=compact, failed=failed):
                    oj.clear_cooldowns()
                    reply = {"structured_output": result, "result": marker, "stderr": marker,
                             "skip_reason": marker, "runner_error": marker, "upstream_sources": [marker]}
                    if failed:
                        reply.update(is_error=True, error="rate_limit_error", stderr=f"Unauthorized {marker}",
                                     permission_denials=[{"reason": marker}])
                    self.install_workflow_worker({"a": reply, "queued": {"structured_output": result}})
                    out = self.repo.parent / f"streams-{compact}-{failed}"
                    flags = ["--compact"] if compact else []
                    report = self.parallel(specs, "--out-dir", str(out), "--max-workers", "1",
                                           *flags, expected=int(failed))
                    self.assertNotIn(marker, json.dumps(report))
                    self.assertNotIn(marker, json.dumps(self.cli("jobs")))
                    self.assertIn(marker, next(out.glob("01_*.stdout.txt")).read_text())
                    self.assertIn(marker, next(out.glob("01_*.stderr.txt")).read_text())
                    self.assertTrue(list(out.glob("01_*.meta.json")))
                    for path in out.glob("*.meta.json"):
                        self.assertNotIn(marker, path.read_text())
                    if failed:
                        self.assertIn("claude", oj.load_active_cooldowns())
                        self.assertTrue(list((self.cache / "handoffs").glob("*.json")))
                    for path in self.cache.rglob("*.json"):
                        self.assertNotIn(marker, path.read_text())
                    self.assertEqual(report["runner_version"], runtime_state.RUNNER_VERSION)
                    for row in report["jobs"]:
                        job = oj.load_job(row["job_id"])
                        self.assertEqual(job["workflow_id"], report["workflow_id"])
                        for field in ("step_id", "status", "stop_reason", "result_status",
                                      "upstream_sources", "upstream_chars"):
                            self.assertEqual(row[field], job[field])
                    source, consumer, queued, _ = report["jobs"]
                    for entry in (source, json.loads(next(out.glob("01_*.meta.json")).read_text())):
                        for key in ("stdout", "stderr", "result", "parsed", "permission_denials",
                                    "rate_limit_reason", "auth_error_reason", "failure_reason"):
                            self.assertNotIn(key, entry)
                        self.assertNotIn("summary", entry.get("outcome", {}))
                    if failed:
                        self.assertEqual(queued["stop_reason"], "provider_stopped")
                        self.assertIn("earlier claude job hit rate_limited", queued["skip_reason"])
                        self.assertNotIn("permission_denials", report["blocked_jobs"][0])
                        self.assertNotIn("rate_limit_reason", report["rate_limited_jobs"][0])
                        self.assertNotIn("auth_error_reason", report["auth_error_jobs"][0])
                    else:
                        self.assertEqual(consumer["result"] if compact else consumer["parsed"]["result"], "done")

        oj.clear_cooldowns()
        out = self.repo.parent / "streams-parse-error"
        with patch.object(oj, "extract_run_diagnostics", side_effect=ValueError(marker)):
            report = self.parallel(specs[:2], "--compact", "--out-dir", str(out), expected=1)
        source = report["jobs"][0]
        self.assertIn("Worker error: ValueError", source["runner_error"])
        self.assertIn(marker, Path(source["stdout_file"]).read_text())
        self.assertEqual(Path(source["stderr_file"]).read_text(), f"Worker error: {marker}")
        self.assertNotIn(marker, json.dumps(report))
        for path in [*out.glob("*.meta.json"), *self.cache.rglob("*.json")]:
            self.assertNotIn(marker, path.read_text())

    def test_recovery_packet_keeps_static_context(self) -> None:
        manifest = {"objective": "keep the manifest"}
        specs = [{"id": "a"}, {"id": "b", "depends_on": ["a"], "results_from": ["a"], "context": manifest},
                 {"id": "c", "depends_on": ["b"], "results_from": ["b"]}]
        self.install_workflow_worker({"a": {"structured_output": test_execution.ProducerResultTests.RESULT},
                                      "b": {"is_error": True, "error": "rate_limit_error"}})
        with patch.object(oj, "execute_subprocess", wraps=oj.execute_subprocess) as run:
            row = self.parallel(specs, expected=1)["jobs"][1]
        prompt = run.call_args_list[-1].args[0][-1]
        self.assertIn("Upstream results", prompt)
        self.assertIn("marker-7f3a", prompt)
        self.assertIn(PRODUCER_INSTRUCTION, prompt)
        packet = json.loads(Path(row["handoff_file"]).read_text())
        self.assertEqual(packet["original_prompt"], with_context("b", manifest))
        self.assertNotIn("marker-7f3a", json.dumps(packet))

    def test_oversized_upstream_skips_consumer(self) -> None:
        for count, context in ((8, None), (1, {"objective": "x" * 15500})):
            with self.subTest(count=count):
                result = dict(test_execution.ProducerResultTests.RESULT, decisions=["y" * 500] * count)
                self.install_workflow_worker({"a": {"structured_output": result}})
                specs = [{"id": "a"}, {"id": "b", "depends_on": ["a"], "results_from": ["a"],
                                       "context": context}, {"id": "other"}]
                with patch.object(oj, "execute_subprocess", wraps=oj.execute_subprocess) as run:
                    report = self.parallel(specs, expected=1)
                self.assertEqual(run.call_count, 2)
                source, consumer, other = report["jobs"]
                self.assertTrue(source["ok"] and other["ok"])
                job = oj.load_job(consumer["job_id"])
                self.assertEqual(job["attempts"], [])
                for entry in (job, consumer):
                    self.assertEqual(entry["status"], "skipped")
                    self.assertEqual(entry["stop_reason"], "upstream_too_large")
                    self.assertEqual(entry["blocked_by"], ["a"])
                    self.assertEqual(entry["upstream_chars"], 0)

    def test_dry_run_shows_upstream_budget_and_runner_version(self) -> None:
        context = {"objective": "x" * 13000}
        specs = [{"id": "a"}, {"id": "b", "depends_on": ["a"], "results_from": ["a"], "context": context}]
        report = self.parallel(specs, "--dry-run")
        self.assertEqual(report["runner_version"], runtime_state.RUNNER_VERSION)
        free = 16000 - len(render_context(context))
        for row, sources, produces, budget in zip(report["jobs"], ([], ["a"]), (True, False), (4000, free)):
            self.assertEqual(row["results_from"], sources)
            self.assertIs(row["produces_result"], produces)
            self.assertEqual(row["upstream_limit_chars"], 4000)
            self.assertEqual(row["upstream_free_chars"], budget)
            self.assertEqual(row["upstream_max_estimated_tokens"], (budget + 3) // 4)
            self.assertNotIn("Upstream results", row["cmd"][-1])

    def test_dry_run_writes_nothing_to_existing_cache(self) -> None:
        self.cache.mkdir()
        specs = [{"id": "a"}, {"id": "b", "depends_on": ["a"], "results_from": ["a"]}]
        self.parallel(specs, "--dry-run")
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_every_step_gets_a_record_with_one_workflow_id(self) -> None:
        specs = [{"id": "a", "worktree": "left"}, {"id": "b", "depends_on": ["a"]},
                 {"id": "c"}, {"id": "d", "depends_on": ["b", "c"]}]
        report = self.parallel(specs)
        jobs = self.cli("jobs")
        self.assertEqual(len(jobs), 4)
        self.assertRegex(report["workflow_id"], "^[a-f0-9]{32}$")
        self.assertEqual({j["workflow_id"] for j in jobs}, {report["workflow_id"]})
        self.assertEqual({j["job_id"] for j in jobs}, {j["job_id"] for j in report["jobs"]})
        for job in jobs:
            self.assertTrue(Path(job["cwd"]).is_absolute())
            self.assertEqual(job["depends_on"], dependencies(specs)[job["step_id"]])
            self.assertEqual(job["task"], "parallel")
            self.assertEqual(job["results_from"], [])
            self.assertEqual(job["status"], "awaiting_acceptance")
            self.assertEqual(len(job["attempts"]), 1)
            self.assertTrue(job["resumable"])
            self.assertEqual(job["session_id"], "local")
            if job["step_id"] == "a":
                self.assertEqual(job["origin_cwd"], str(self.repo.resolve()))
                self.assertNotEqual(job["cwd"], job["origin_cwd"])
                self.assertIn(" M app.py", job["changed_files"])

    def failed_workflow(self) -> tuple[dict, list[str]]:
        specs = [{"id": "last", "depends_on": ["bad"]}, {"id": "bad", "depends_on": ["first"]},
                 {"id": "first"}, {"id": "other"}]
        launched = []

        def run(**kwargs):
            launched.append(kwargs["prompt"])
            ok = kwargs["prompt"] != "bad"
            return int(not ok), {"ok": ok, "provider": "claude", "model": kwargs["model"],
                                 "effort": kwargs["effort"], "duration_sec": 0.1, "usage": None}

        with patch.object(oj, "execute_single_run", side_effect=run):
            report = self.parallel(specs, "--max-workers", "1", expected=1)
        return report, launched

    def test_dependency_order_and_skip_propagation(self) -> None:
        report, launched = self.failed_workflow()
        self.assertLess(launched.index("first"), launched.index("bad"))
        self.assertIn("other", launched)
        self.assertNotIn("last", launched)
        self.assertEqual(report["jobs"][0]["blocked_by"], ["bad"])

    def test_skipped_step_has_record_and_reason(self) -> None:
        report, _ = self.failed_workflow()
        skipped = oj.load_job(report["jobs"][0]["job_id"])
        self.assertEqual(skipped["step_id"], "last")
        self.assertEqual(skipped["status"], "skipped")
        self.assertEqual(skipped["stop_reason"], "prerequisite_failed")
        self.assertEqual(skipped["blocked_by"], ["bad"])
        self.assertEqual(skipped["attempts"], [])

    def test_summary_counts_skipped_apart_from_failed(self) -> None:
        report, _ = self.failed_workflow()
        for counts in (report, report["by_provider"]["claude"]):
            self.assertEqual(counts["failed"], 1)
            self.assertEqual(counts["succeeded"], 2)
            self.assertEqual(counts["skipped"], 1)
            self.assertEqual(counts["cancelled"], 0)

    def test_cancel_before_launch_skips_descendants(self) -> None:
        specs = [{"id": "a"}, {"id": "b", "depends_on": ["a"]}, {"id": "c", "depends_on": ["b"]}]
        schedule = oj.schedule

        def cancel_first(*args):
            planned = oj.recent_jobs()
            self.assertEqual([j["status"] for j in planned], ["planned"] * 3)
            oj.control(next(j["job_id"] for j in planned if j["step_id"] == "a"), "cancel")
            return schedule(*args)

        with patch.object(oj, "schedule", side_effect=cancel_first), patch.object(oj, "execute_single_run") as run:
            report = self.parallel(specs, expected=1)
        run.assert_not_called()
        for counts in (report, report["by_provider"]["claude"]):
            self.assertEqual((counts["cancelled"], counts["skipped"], counts["failed"]), (1, 2, 0))
        jobs = [oj.load_job(row["job_id"]) for row in report["jobs"]]
        self.assertEqual(jobs[0]["status"], "cancelled")
        self.assertEqual(jobs[0]["attempts"], [])
        for job in jobs[1:]:
            self.assertEqual(job["status"], "skipped")
            self.assertEqual(job["stop_reason"], "prerequisite_cancelled")

    def test_cancel_waiting_step_before_prerequisite_failure(self) -> None:
        specs = [{"id": "a"}, {"id": "b", "depends_on": ["a"]}, {"id": "c", "depends_on": ["b"]}]

        def fail_first(**kwargs):
            self.assertEqual(kwargs["prompt"], "a")
            waiting = next(j for j in oj.recent_jobs() if j["step_id"] == "b")
            oj.control(waiting["job_id"], "cancel")
            return 1, {"ok": False, "provider": "claude", "model": kwargs["model"],
                       "effort": kwargs["effort"], "duration_sec": 0.1, "usage": None}

        with patch.object(oj, "execute_single_run", side_effect=fail_first) as run:
            report = self.parallel(specs, expected=1)
        run.assert_called_once()
        _, waiting, descendant = [oj.load_job(row["job_id"]) for row in report["jobs"]]
        self.assertEqual(waiting["status"], "cancelled")
        self.assertEqual(waiting["stop_reason"], "cancelled")
        self.assertEqual(waiting["attempts"], [])
        self.assertEqual(descendant["status"], "skipped")
        self.assertEqual(descendant["stop_reason"], "prerequisite_cancelled")

    def test_prose_around_json_skips_only_the_consumer(self) -> None:
        specs = [{"id": "source", "provider": "codex"},
                 {"id": "consumer", "depends_on": ["source"], "results_from": ["source"]},
                 {"id": "other"}]
        fixtures = test_execution.ProducerResultTests
        text = "Here is the result: " + json.dumps(fixtures.RESULT)
        output = fixtures.codex_output(text)
        self.install_codex_fixture(10)
        fake = self.repo.parent / "codex"
        fake.write_text("#!" + sys.executable + "\n" + f"print({output!r})\n", encoding="utf-8")
        with patch.object(oj, "read_provider_quota", return_value=oj.ProviderQuota()):
            report = self.parallel(specs, expected=1)
        source, consumer, other = report["jobs"]
        self.assertEqual(source["result_status"], "invalid")
        self.assertEqual(oj.load_job(source["job_id"])["result_status"], "invalid")
        self.assertEqual(consumer["status"], "skipped")
        self.assertEqual(consumer["stop_reason"], "result_invalid")
        self.assertEqual(consumer["blocked_by"], ["source"])
        self.assertTrue(other["ok"])
        self.assertEqual(report["failed"], 0)

    def test_planned_resume_keeps_the_saved_policy(self) -> None:
        self.cli("dispatch", *self.dispatch(), "--host-provider", "codex", "--host-reserve-percent", "40",
                 "--restricted", "--require-capability", "cost_cap")
        schedule = oj.schedule

        def check_policy(*args):
            step = next(row for row in oj.recent_jobs() if row.get("workflow_id"))
            self.assertEqual(step["status"], "planned")
            self.assertEqual(step["host_provider"], "codex")
            self.assertEqual(step["host_reserve_percent"], 40)
            self.assertEqual(step["allowed_providers"], ["claude"])
            self.assertEqual(step["required"], ["cost_cap"])
            self.assertTrue(step["restricted"])
            return schedule(*args)

        with patch.object(oj, "schedule", side_effect=check_policy):
            row = self.parallel([{"id": "a", "resume": "local"}])["jobs"][0]
        self.assertTrue(row["resumed"])
        self.cli("reject", row["job_id"])
        recovery = self.cli("recover", row["job_id"], "--prompt", "repair", "--verify-json", '["true"]')
        self.assertTrue(recovery["worker"]["resumed"])

    def test_invalid_saved_resume_policy_fails_only_that_step(self) -> None:
        calls = self.counting_worker()
        for index, (invalid, message) in enumerate((
                ({"allowed_providers": ["codex"]}, "Provider outside original job policy"),
                ({"required": ["unknown-capability"]}, "Invalid required capabilities"),
                ({"task": "review", "author": "claude"}, "Independent review requires a different author provider"))):
            with self.subTest(invalid=invalid):
                session = f"bad-{index}"
                atomic_json(runtime_state.session_file("claude", session),
                            {"cwd": str(self.repo), "model": "claude-sonnet-5-6", "effort": "high", **invalid})
                report = self.parallel([{"id": "invalid", "resume": session}, {"id": "independent"}],
                                       "--max-workers", "1", expected=1)
                failed, independent = report["jobs"]
                self.assertEqual(failed["status"], "failed")
                self.assertIn(message, failed["stderr"])
                self.assertTrue(independent["ok"])
                self.assertEqual(len(calls.read_text().splitlines()), index + 1)
                self.assertEqual(json.loads(calls.read_text().splitlines()[-1])[-1], "independent")

    def test_producer_exception_means_missing_result(self) -> None:
        specs = [{"id": "a"}, {"id": "b", "depends_on": ["a"], "results_from": ["a"]}]
        out = self.repo.parent / "streams"
        with patch.object(oj, "execute_single_run", side_effect=RuntimeError("worker failed")) as run:
            source, consumer = self.parallel(specs, "--out-dir", str(out), expected=1)["jobs"]
        run.assert_called_once()
        self.assertEqual(oj.load_job(source["job_id"])["result_status"], "missing")
        self.assertEqual(consumer["stop_reason"], "result_missing")
        self.assertEqual(source["runner_error"], "Worker error: worker failed")
        self.assertEqual(Path(source["stderr_file"]).read_text(), source["runner_error"])
        self.assertNotIn("stderr", source)

    def test_only_requested_results_reach_run_in_source_order(self) -> None:
        specs = [{"id": "a"}, {"id": "b"}, {"id": "other"},
                 {"id": "c", "depends_on": ["a", "b", "other"], "results_from": ["b", "a"]}]
        schedule = oj.schedule
        received = {}

        def observe(plans, graph, workers, run, on_skip, sources):
            def capture(plan, results):
                received[plan["index"]] = results
                return run(plan, results)
            return schedule(plans, graph, workers, capture, on_skip, sources)

        def worker(**kwargs):
            entry = {"ok": True, "provider": "claude", "model": kwargs["model"],
                     "effort": kwargs["effort"], "duration_sec": 0.1, "usage": None}
            if kwargs.get("result_schema"):
                kwargs["result_sink"]["result"] = {"decisions": ["private-" + kwargs["prompt"]],
                                                   "interfaces": [], "open_questions": [], "warnings": []}
                entry["result_status"] = "valid"
            return 0, entry

        with patch.object(oj, "schedule", side_effect=observe), patch.object(oj, "execute_single_run", side_effect=worker):
            report = self.parallel(specs)
        self.assertEqual(list(received[3]), ["b", "a"])
        self.assertEqual([r["decisions"] for r in received[3].values()], [["private-b"], ["private-a"]])
        self.assertEqual(received[2], {})
        self.assertNotIn("private-", json.dumps([report, self.cli("jobs")]))

    def test_performance_ignores_skipped(self) -> None:
        result = self.cli("dispatch", *self.dispatch())
        job = oj.load_job(result["job_id"])
        self.assertEqual(oj.performance([job, {**job, "status": "skipped"}]), oj.performance([job]))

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

    def test_with_context_output_is_unchanged(self) -> None:
        manifest = {"acceptance": ["done"], "objective": " ship ç ", "files": ["a.py", " a.py", "b.py"]}
        self.assertEqual(with_context("Do it.", manifest),
                         'Do it.\n\nTask context\nobjective: ["ship ç"]\n'
                         'files: ["a.py", "b.py"]\nacceptance: ["done"]')
        self.assertEqual(with_context("Do it.", None), "Do it.")

    def test_compose_prompt_shares_the_context_limit(self) -> None:
        self.assertEqual(compose_prompt("p", "c" * 12000, "u" * 4000),
                         "p\n\nTask context\n" + "c" * 12000 + "\n\n" + "u" * 4000)
        with self.assertRaisesRegex(ValueError, "Context exceeds 16000 characters."):
            compose_prompt("p", "c" * 12001, "u" * 4000)
        self.assertEqual(compose_prompt("p", "", "u"), "p\n\nu")
        self.assertEqual(render_context(None), "")
        with self.assertRaisesRegex(ValueError, "Context exceeds 16000 characters."):
            render_context({"objective": "x" * 16000})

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
        self.assertIn("claude-sonnet-5-6", report)
        self.assertNotIn("private-marker", report)
        self.assertNotIn(str(self.repo), report)
        self.cli("dashboard", "--html", str(page), expected=2)
        view = dashboard.snapshot(5, {"<test>": {}})
        self.assertIn("&lt;test&gt;", dashboard.html_report(view))

    def test_html_snapshot_labels_and_escapes_rows(self) -> None:
        view = {"stamp": "2026-01-01 00:00 UTC", "total": 1,
                "counts": {"Active": 0, "For review": 1, "Accepted": 0, "Stopped": 0},
                "providers": {"claude": 1}, "cooldowns": [],
                "rows": [("a" * 32, "ui_prototype", "__ROWS__<b>", "high", "awaiting_acceptance",
                          "1", "2.0s", "—", "—", "—", "—", "—", "—", "—", "—", "—")]}
        report = dashboard.html_report(view)
        self.assertNotRegex(report, r"__(STAMP|TOTAL|SHOWN|CARDS|PROVIDERS|COOLDOWNS|HEADERS)__")
        self.assertIn("__ROWS__&lt;b&gt;", report)
        self.assertIn('<span class="pill" data-tone="review">Needs review</span>', report)
        self.assertIn(">Ui prototype<", report)
        self.assertIn("None. Every provider is available.", report)

    def test_dashboards_show_commit_fields_without_verify_args(self) -> None:
        workflow_id = "0123456789abcdef" * 2
        base_commit = "111111111111" + "a" * 28
        input_commit = "222222222222" + "b" * 28
        snapshot_commit = "333333333333" + "c" * 28
        verify = ["pytest", "--secret-verify-arg-91f2"]
        origin = self.repo / "fixture-origin"
        worktree = self.cache / "worktrees" / "fixture-tree"

        producer = Job(task="coding", workflow_id=workflow_id, step_id="Build<A>",
                       cwd=str(worktree), origin_cwd=str(origin),
                       base_commit=base_commit, input_commit=base_commit,
                       snapshot_commit=snapshot_commit, verify=verify)
        producer.update("completed")
        consumer = Job(task="coding", workflow_id=workflow_id, step_id="Use<A>",
                       depends_on=["Build<A>"], base_from="Build<A>",
                       cwd=str(worktree), origin_cwd=str(origin),
                       base_commit=base_commit, input_commit=input_commit,
                       snapshot_commit=snapshot_commit, verify=verify)
        consumer.update("completed")

        live_payload = json.dumps(dashboard.snapshot(5, {}, live=True, selected=consumer.key))
        live = json.loads(live_payload)
        detail = live["detail"]
        self.assertEqual(detail["base_from"], "Build<A>")
        self.assertEqual(detail["base_commit"], base_commit)
        self.assertEqual(detail["input_commit"], input_commit)
        self.assertEqual(detail["snapshot_commit"], snapshot_commit)
        self.assertEqual(detail["origin_cwd"], str(origin))
        self.assertNotIn("verify", detail)
        self.assertNotIn("--secret-verify-arg-91f2", live_payload)

        view = dashboard.snapshot(5, {})
        terminal_text = dashboard.terminal(view)
        consumer_line = next(line for line in terminal_text.splitlines() if line.startswith(consumer.key))
        for commit in (base_commit, input_commit, snapshot_commit):
            self.assertIn(commit[:12], consumer_line.split())
            self.assertNotIn(commit, terminal_text)
        self.assertNotIn("--secret-verify-arg-91f2", terminal_text)

        report = dashboard.html_report(view)
        for commit in (base_commit, input_commit, snapshot_commit):
            self.assertIn(f">{commit[:12]}<", report)
            self.assertNotIn(commit, report)
        for forbidden in ("--secret-verify-arg-91f2", '"verify"', str(origin), str(worktree), "origin_cwd", "cwd"):
            self.assertNotIn(forbidden, report)

    def test_dashboard_shows_workflow_fields_only_from_allowlist(self) -> None:
        workflow = {
            "workflow_id": "0123456789abcdef" * 2, "step_id": "Build<A>",
            "depends_on": ["Read<A>"], "results_from": ["Read<A>"], "result_status": "valid",
            "upstream_sources": ["Read<A>"], "upstream_chars": 41, "upstream_estimated_tokens": 11,
            "blocked_by": [], "origin_cwd": str(self.repo),
            "workflow_budget_usd": 5, "workflow_budget_reservation_usd": 1, "workflow_budget_charge_usd": 0.5,
        }
        job = Job(task="coding", cwd=str(self.repo / "worktree"), **workflow,
                  result={"decisions": ["fixture-private-result"]})
        job.update("completed")

        payload = json.dumps(dashboard.snapshot(5, {}, live=True, selected=job.key))
        view = json.loads(payload)
        self.assertEqual({key: view["detail"][key] for key in workflow}, workflow)
        self.assertEqual(view["history"][0]["workflow_id"], workflow["workflow_id"])
        self.assertEqual(view["history"][0]["step_id"], workflow["step_id"])
        self.assertNotIn("result", view["detail"])
        self.assertNotIn("fixture-private-result", payload)

    def test_terminal_dashboard_shows_step_and_skip_reason(self) -> None:
        workflow_id = "0123456789abcdef" * 2
        producer = Job(task="review", workflow_id=workflow_id, step_id="Read<A>", result_status="missing")
        producer.update("completed")
        consumer = Job(task="coding", workflow_id=workflow_id, step_id="Build<A>", depends_on=["Read<A>"])
        consumer.update("skipped", stop_reason="result_missing", blocked_by=["Read<A>"])

        lines = dashboard.terminal(dashboard.snapshot(5, {})).splitlines()
        consumer_row = next(line for line in lines if line.startswith(consumer.key))
        self.assertIn(workflow_id[:8], consumer_row.split())
        self.assertNotIn(workflow_id, consumer_row)
        for value in ("Build<A>", "Read<A>", "skipped", "result_missing"):
            self.assertIn(value, consumer_row.split())
        producer_row = next(line for line in lines if line.startswith(producer.key))
        self.assertIn("missing", producer_row.split())

    def test_snapshot_shows_exact_step_ids_and_no_paths(self) -> None:
        workflow_id = "0123456789abcdef" * 2
        cwd = self.repo / "fixture-worktree"
        job = Job(task="coding", workflow_id=workflow_id, step_id="Build<A>", depends_on=["Read<A>"],
                  result_status="missing", cwd=str(cwd), origin_cwd=str(self.repo))
        job.update("skipped", stop_reason="prerequisite_failed")

        report = dashboard.html_report(dashboard.snapshot(5, {}))
        self.assertIn(f">{workflow_id[:8]}<", report)
        self.assertNotIn(workflow_id, report)
        for value in ("Build&lt;A&gt;", "Read&lt;A&gt;", "Missing", "prerequisite_failed", "Skipped"):
            self.assertIn(f">{value}<", report)
        for value in ("Build<A>", "Read<A>", "cwd", str(cwd), str(self.repo)):
            self.assertNotIn(value, report)

    def test_legacy_record_without_workflow_fields_renders(self) -> None:
        job = Job(task="coding", model="legacy-model")
        job.update("completed")
        job.data.pop("activity")
        job.data["attempts"] = None
        job.path.write_text(json.dumps(job.data))

        view = dashboard.snapshot(5, {})
        self.assertIn("legacy-model", dashboard.terminal(view))
        self.assertIn(">legacy-model<", dashboard.html_report(view))
        live = dashboard.snapshot(5, {}, live=True, selected=job.key)
        self.assertEqual(live["detail"]["job_id"], job.key)
        for entry in (live["detail"], live["history"][0]):
            self.assertNotIn("workflow_id", entry)
            self.assertNotIn("step_id", entry)

    def test_jobs_and_dashboards_skip_damaged_records(self) -> None:
        good = Job(task="coding", model="healthy")
        good.update("completed")
        bad = []
        for status, field, value in (("completed", "status", []), ("completed", "started_at", 5),
                                     ("completed", "status", None), ("running", "attempts", None),
                                     ("running", "attempts", [None]), ("completed", "activity", [None]),
                                     ("completed", "activity", None)):
            job = Job(task="fixture-private-text")
            job.update(status)
            job.data[field] = value
            job.path.write_text(json.dumps(job.data))
            bad.append(job.path)
        invalid = good.path.parent / ("a" * 32 + ".json")
        invalid.write_text("invalid JSON fixture-private-text")
        bad.append(invalid)
        unreadable = good.path.parent / ("b" * 32 + ".json")
        unreadable.mkdir()
        bad.append(unreadable)

        for path in bad:
            with self.assertRaises((ValueError, OSError)):
                oj.load_job(path.stem)
        jobs, warnings = self.cli_with_stderr("jobs")
        self.assertEqual([job["job_id"] for job in jobs], [good.key])
        view = dashboard.snapshot(10, {})
        terminal = dashboard.terminal(view)
        html = dashboard.html_report(view)
        live = dashboard.snapshot(10, {}, live=True)
        self.assertEqual(live["skipped_records"], sorted(path.name for path in bad))
        records = dashboard.records(dict)
        self.assertEqual(records["skipped_records"], live["skipped_records"])
        self.assertNotIn("performance", records["errors"])
        for output in (warnings, terminal, html, json.dumps(live), json.dumps(records)):
            self.assertNotIn("fixture-private-text", output)
            for path in bad:
                self.assertEqual(output.count(path.name), 1)
        for output in (terminal, html, json.dumps(live)):
            self.assertIn(good.key, output)
        self.assertEqual(view["total"], 1)

    def test_dashboards_survive_hand_edited_field_types(self) -> None:
        job = Job(task=["coding"], model=3, effort=None, workflow_id=12345678, step_id=7,
                  depends_on="Read<A>", result_status={}, base_commit=1, input_commit=[], snapshot_commit=False,
                  provider=["claude"])
        job.update("completed", stop_reason=5)
        record = json.loads(job.path.read_text())
        record.update(attempts="many", elapsed_seconds="slow", workflow_budget_usd="bad",
                      workflow_budget_reservation_usd=-1, workflow_budget_charge_usd=True)
        job.path.write_text(json.dumps(record))
        running = Job(task="coding", depends_on=["Read<A>", 2, ""])
        running.update("running")
        record = json.loads(running.path.read_text())
        record["started_at"] = "yesterday"
        running.path.write_text(json.dumps(record))

        # The held lock keeps the record active, so the view reads its started_at.
        with job_lock(running.path.with_suffix(".lock")):
            view = dashboard.snapshot(5, {})
        lines = dashboard.terminal(view).splitlines()
        row = next(line for line in lines if line.startswith(job.key)).split()
        self.assertEqual(row[1:], ["—"] * 3 + ["completed"] + ["—"] * 12)
        running_row = next(line for line in lines if line.startswith(running.key)).split()
        self.assertEqual(running_row[6], "—")
        self.assertIn("Read<A>", running_row)
        self.assertEqual(view["providers"], {"pending": 2})
        self.assertIn(job.key, dashboard.html_report(view))
        live = dashboard.snapshot(5, {}, live=True, selected=job.key)
        self.assertEqual(live["detail"]["job_id"], job.key)

    def test_dashboards_show_upstream_checks(self) -> None:
        checks = [{"step": "Build<A>", "passed": True, "exit_code": 0, "check_seconds": 1.5},
                  {"step": "Use<A>", "passed": False, "exit_code": 3, "check_seconds": 0.25}]
        job = Job(task="coding", workflow_id="0123456789abcdef" * 2, step_id="Last<A>",
                  cwd=str(self.repo / "fixture-tree"), upstream_checks=checks,
                  upstream_check_stderr_file=str(self.repo / "out" / "private.txt"))
        job.update("failed", stop_reason="upstream_check_failed")
        legacy = Job(task="coding", step_id="Old")
        legacy.update("completed")

        lines = dashboard.terminal(dashboard.snapshot(5, {})).splitlines()
        self.assertIn("Earlier checks", lines[4])
        row = next(line for line in lines if line.startswith(job.key))
        self.assertIn("Build<A> passed, Use<A> failed (exit 3)", row)
        self.assertEqual(next(line for line in lines if line.startswith(legacy.key)).split()[-2:], ["—", "—"])
        report = dashboard.html_report(dashboard.snapshot(5, {}))
        self.assertIn(">Build&lt;A&gt; passed, Use&lt;A&gt; failed (exit 3)<", report)
        for private in ("private.txt", str(self.repo)):
            self.assertNotIn(private, report)
        detail = dashboard.snapshot(5, {}, live=True, selected=job.key)["detail"]
        self.assertEqual(detail["upstream_checks"], [
            {"step": "Build<A>", "passed": True, "exit_code": 0, "seconds": 1.5},
            {"step": "Use<A>", "passed": False, "exit_code": 3, "seconds": 0.25}])
        self.assertNotIn("upstream_checks", dashboard.snapshot(5, {}, live=True, selected=legacy.key)["detail"])
        page = Path(dashboard.__file__).with_name("dashboard_live.html").read_text(encoding="utf-8")
        self.assertIn("['Earlier checks', upstreamChecks(job.upstream_checks)]", page)

    def test_dashboards_show_step_approval_and_manual_checks(self) -> None:
        job = Job(task="parallel", workflow_id="0123456789abcdef" * 2, step_id="b", depends_on=["a"],
                  manual_checks=["Open the page", 3],
                  approval={"for": ["a", 2], "decision": "rejected", "source": "cli", "reason": "Wrong file",
                            "timeout_minutes": "60", "checklist": [{"step": "a", "manual_checks": "x"}, "bad"]})
        job.update("skipped", stop_reason="approval_rejected")
        detail = dashboard.snapshot(5, {}, live=True, selected=job.key)["detail"]
        self.assertEqual(detail["manual_checks"], ["Open the page"])
        self.assertEqual(detail["approval"], {"for": ["a"], "decision": "rejected", "source": "cli",
                                              "reason": "Wrong file", "checklist": [{"step": "a", "manual_checks": []}]})
        odd = Job(task="parallel", step_id="c", approval={"results": ["x", {"step": "a"}, {"step": "a", "job_id": "../x"}]})
        with odd.track():
            odd.update("awaiting_step_approval")
            detail = dashboard.snapshot(5, {}, live=True, selected=odd.key)["detail"]
            self.assertEqual([list(item["saved_text"]) for item in detail["approval_results"]], [["error"]])
            odd.update("skipped")
        broken = Job(task="parallel", step_id="c", approval="yes", manual_checks="Open")
        broken.update("skipped")
        detail = dashboard.snapshot(5, {}, live=True, selected=broken.key)["detail"]
        self.assertNotIn("approval", detail)
        self.assertNotIn("manual_checks", detail)
        report = dashboard.html_report(dashboard.snapshot(5, {}))
        self.assertNotIn("Wrong file", report)
        self.assertNotIn("Open the page", report)
        waiting = Job(task="parallel", step_id="d")
        with waiting.track():
            waiting.update("awaiting_step_approval")
            view = dashboard.snapshot(5, {})
            self.assertEqual(view["counts"]["Active"], 1)
            self.assertIn("Waits for step approval", dashboard.html_report(view))
            waiting.update("skipped")

    def test_dashboards_skip_malformed_upstream_checks(self) -> None:
        for value in ("Build passed", 3, [None, "x", {"step": 1, "passed": True}, {"step": "A", "passed": "yes"},
                                          {"step": "B", "passed": False, "exit_code": "1", "check_seconds": -2}]):
            with self.subTest(value=value):
                job = Job(task="coding", step_id="Last", upstream_checks=value)
                job.update("failed")
                view = dashboard.snapshot(5, {})
                self.assertIn(job.key, dashboard.terminal(view))
                dashboard.html_report(view)
                detail = dashboard.snapshot(5, {}, live=True, selected=job.key)["detail"]
                expected = [{"step": "B", "passed": False}] if isinstance(value, list) else None
                self.assertEqual(detail.get("upstream_checks"), expected)
                job.path.unlink()

    def test_parallel_is_not_in_the_catalogue_and_is_rejected(self) -> None:
        commands = CommandPanel(oj.build_parser(FormParser))
        with patch("dashboard.ThreadingHTTPServer") as server:
            dashboard.live_server(5, dict, commands)
        handler_type = server.call_args.args[1]
        handler = object.__new__(handler_type)
        names = {form["name"] for form in commands.catalogue()}
        with self.subTest(operation="catalogue"):
            self.assertNotIn("parallel", names)
            self.assertIn("logs", names)
        for operation in ("preview", "run"):
            with self.subTest(operation=operation), patch.object(handler, "json_response") as respond, \
                    patch("dashboard_commands.subprocess.Popen") as popen:
                handler.command_request({"operation": operation, "command": "parallel", "confirmed": True,
                                         "values": {"--jobs-json": "[]"}})
                respond.assert_called_once()
                self.assertEqual(respond.call_args.args[0], 400)
                popen.assert_not_called()

    def test_live_dashboard_follows_existing_jobs(self) -> None:
        legacy = Job(task="coding")
        with legacy.track():
            legacy.update("running", provider="claude", model="legacy-model")
            legacy.data.pop("activity")
            legacy.path.write_text(json.dumps(legacy.data), encoding="utf-8")
            with dashboard.live_server(1, lambda: {"claude": {"reset_in_minutes": 5,
                                                             "reason": "fixture-private-cooldown"}}) as server:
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
                    self.assertIn("Job explorer", page)
                    self.assertIn("Stored records", page)
                    self.assertEqual(get("/api/dashboard", Host="other.example")[0], 403)
                    self.assertEqual(get("/api/dashboard", Origin="https://other.example")[0], 403)
                    self.assertEqual(get("/api/dashboard", **{"Sec-Fetch-Site": "cross-site"})[0], 403)
                    self.assertEqual(get("/api/records", **{"Sec-Fetch-Site": "cross-site"})[0], 403)
                    self.assertEqual(get("/api/dashboard?job=../job.json")[0], 404)
                    self.assertEqual(get("/../job.json")[0], 404)
                    invalid = legacy.path.parent / ("a" * 32 + ".json")
                    invalid.write_text("fixture-private-invalid-record")
                    for part in ("trace", "handoff"):
                        status, message = get(f"/api/job-extra?job={invalid.stem}&part={part}")
                        self.assertEqual(status, 500)
                        self.assertNotIn("fixture-private", message)
                    before = json.loads(get("/api/dashboard")[1])
                    self.assertIn(invalid.name, before["skipped_records"])
                    self.assertEqual(before["detail"]["activity"][0]["status"], "running")

                    job = Job(task="coding", prompt="fixture-private-prompt", parent_job=legacy.key,
                              selection=[{"reason": "explicit_pin", "model": "fixture",
                                          "candidates": [{"model": "fixture", "available": True,
                                                          "unavailable_reason": "fixture-private-routing"}]}])
                    with job.track():
                        job.update("running", phase="worker", stdout="fixture-private-output")
                        job.update("verifying", phase="verification")
                        job.update("retry_pending")
                        job.update("running", phase="worker")
                        job.update("verifying", phase="verification")
                        job.update("awaiting_acceptance", verified=True, attempts=[
                            {"provider": "codex", "model": "gpt-6.3-astra", "effort": "medium", "verified": True,
                             "input_tokens": 1000, "output_tokens": 100, "cost_usd": None,
                             "seconds": 1.0, "worker_ok": True, "stdout": "fixture-private-attempt"},
                        ])
                    during = json.loads(get("/api/dashboard")[1])
                    self.assertEqual(during["history"][0]["id"], legacy.key)
                    self.assertEqual(during["page_size"], 1)
                    self.assertEqual(len(during["history"]), 2)

                    legacy.update("cancelled")
                    status, payload = get(f"/api/dashboard?job={legacy.key}")
                    self.assertEqual(status, 200)
                    after = json.loads(payload)
                    self.assertEqual(after["history"][0]["id"], job.key)
                    self.assertEqual(after["detail"]["activity"][-1]["status"], "cancelled")
                    oj.control(job.key, "accept")
                    current = get(f"/api/dashboard?job={job.key}")[1]
                    detail = json.loads(current)["detail"]
                    self.assertEqual(detail["parent_job"], legacy.key)
                    self.assertTrue(detail["attempts"][0]["verified"])
                    self.assertIsNone(detail["attempts"][0]["cost_usd"])
                    self.assertEqual(detail["attempts"][0]["estimated_cost_usd"], 0.012)
                    self.assertEqual(detail["cost_total_usd"], 0.012)
                    self.assertEqual(detail["selection"][0]["reason"], "explicit_pin")
                    self.assertEqual([event["status"] for event in detail["activity"]],
                                     ["planned", "running", "verifying", "retry_pending",
                                      "running", "verifying", "awaiting_acceptance", "completed"])
                    self.assertNotIn("fixture-private", current)

                    benchmark = "1" * 32
                    atomic_json(self.cache / "benchmarks" / f"{benchmark}.json", {
                        "status": "complete", "trials": [{"job_id": job.key, "prompt": "fixture-private-trial"}],
                    })
                    atomic_json(self.cache / "sessions" / ("2" * 64 + ".json"), {
                        "model": "fixture", "session_id": "fixture-private-session",
                    })
                    atomic_json(self.cache / "metrics" / f"{job.key}.json", {
                        "task": "coding", "attempts": [{"model": "fixture", "effort": "medium", "verified": True,
                                                       "worker_ok": True, "input_tokens": 10, "seconds": 1.0}],
                    })
                    handoff = self.cache / "handoffs" / "fixture.json"
                    handoff.parent.mkdir()
                    handoff.write_text("fixture-private-handoff", encoding="utf-8")
                    status, payload = get("/api/records")
                    self.assertEqual(status, 200)
                    saved = json.loads(payload)
                    self.assertEqual(saved["benchmarks"][0]["trials"], [{"job_id": job.key}])
                    self.assertEqual(saved["sessions"][0]["model"], "fixture")
                    self.assertEqual(saved["cooldowns"], [{"provider": "claude", "active": True, "reset_in_minutes": 5}])
                    self.assertEqual(saved["usage"][0]["input_tokens"], 10)
                    self.assertEqual(saved["measurements"][0]["record"], job.key)
                    self.assertEqual(saved["performance"][0]["acceptance_rate"], 1)
                    self.assertEqual(saved["errors"], [])
                    self.assertIn("fixture.json", next(item["names"] for item in saved["inventory"]
                                                       if item["folder"] == "handoffs"))
                    self.assertNotIn("fixture-private", payload)
                finally:
                    server.shutdown()
                    serving.join()

    def test_dashboard_controls_validate_request_and_job_state(self) -> None:
        token = "dashboard-fixture-token"
        job = Job(task="review")
        with job.track():
            job.update("awaiting_acceptance")
        commands = CommandPanel(oj.build_parser(FormParser))
        with patch("dashboard.secrets.token_hex", return_value=token):
            server = dashboard.live_server(20, dict, commands)
        with server:
            serving = Thread(target=server.serve_forever)
            serving.start()
            try:
                origin = f"http://127.0.0.1:{server.server_port}"
                headers = {"Origin": origin, "X-Dashboard-Token": token, "Content-Type": "application/json"}
                def send(path: str, payload: dict, **overrides: str) -> tuple[int, dict]:
                    connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                    try:
                        connection.request("POST", path, json.dumps(payload), {**headers, **overrides})
                        response = connection.getresponse()
                        return response.status, json.loads(response.read())
                    finally:
                        connection.close()

                action = {"job_id": job.key, "action": "accept"}
                self.assertEqual(send("/api/job-action", action, Origin="http://other.example")[0], 403)
                self.assertEqual(send("/api/job-action", action, **{"X-Dashboard-Token": "invalid"})[0], 403)
                self.assertEqual(send("/api/job-action", action, **{"Sec-Fetch-Site": "cross-site"})[0], 403)
                self.assertEqual(oj.load_job(job.key)["status"], "awaiting_acceptance")
                self.assertEqual(send("/api/job-action", {"job_id": "../fixture", "action": "accept"})[0], 400)
                self.assertEqual(send("/api/job-action", action), (200, {
                    "job_id": job.key, "status": "completed", "cancel_requested": False, "step_decision": None,
                }))
                self.assertEqual(send("/api/job-action", {**action, "action": "reject"})[0], 409)
                with Job(task="coding").track() as active:
                    response = send("/api/job-action", {"job_id": active.key, "action": "cancel"})
                    self.assertTrue(response[1]["cancel_requested"])
                    self.assertEqual(active.stop_reason(), "cancelled")
                with Job(task="parallel", step_id="b").track() as waiting:
                    waiting.update("awaiting_step_approval", approval={"for": ["a"], "timeout_minutes": 60,
                                                                       "checklist": [{"step": "a", "manual_checks": ["Look"]}]})
                    status, error = send("/api/job-action", {"job_id": waiting.key, "action": "reject-step"})
                    self.assertEqual(status, 409)
                    self.assertIn("one-line reason", error["error"])
                    status, result = send("/api/job-action", {"job_id": waiting.key, "action": "reject-step",
                                                              "reason": "Wrong file"})
                    self.assertEqual((status, result["step_decision"]), (200, "rejected"))
                    self.assertEqual(waiting.step_decision()["source"], "dashboard")
                    status, error = send("/api/job-action", {"job_id": waiting.key, "action": "approve-step"})
                    self.assertEqual(status, 409)
                    self.assertIn("already recorded", error["error"])
                    detail = dashboard.snapshot(5, {}, live=True, selected=waiting.key)["detail"]
                    self.assertEqual(detail["approval"]["checklist"], [{"step": "a", "manual_checks": ["Look"]}])
                    waiting.update("skipped")
                self.assertEqual(send("/api/job-action", {"job_id": job.key, "action": "approve-step"})[0], 409)

                route = {"command": "route", "values": {"--task-type": "coding"}}
                self.assertEqual(send("/api/commands", {**route, "operation": "run"})[0], 400)
                self.assertTrue(send("/api/commands", {**route, "operation": "preview"})[1]["browser"])
                with patch.object(commands, "start", return_value={"state": "running"}) as started:
                    self.assertEqual(send("/api/commands", {**route, "operation": "run", "confirmed": True})[0], 202)
                    started.assert_called_once_with("route", route["values"])
                blocked = {"command": "run", "values": {"--provider": "codex", "--extra-arg": "fixture"}}
                self.assertFalse(send("/api/commands", {**blocked, "operation": "preview"})[1]["browser"])
                self.assertEqual(send("/api/commands", {**blocked, "operation": "run", "confirmed": True})[0], 400)
                terminal = {"command": "logs", "values": {"target": "fixture; text"}}
                status, preview = send("/api/commands", {**terminal, "operation": "preview"})
                self.assertEqual(status, 200)
                self.assertFalse(preview["browser"])
                self.assertTrue(preview["command"].endswith("logs 'fixture; text'"))

                saved = {"--routing-policy": "economy", "--allow-provider": ["claude"],
                         "--claude-model": "claude-haiku-5-5", "--claude-effort": "high",
                         "--coding-model": "claude-opus-5-6", "--coding-effort": "high"}
                self.assertEqual(send("/api/settings", saved, Origin="http://other.example")[0], 403)
                self.assertEqual(send("/api/settings", saved, **{"X-Dashboard-Token": "invalid"})[0], 403)
                saved_view = send("/api/settings", saved)[1]
                self.assertEqual(saved_view["values"], saved)
                worker = {"command": "run", "values": {"--provider": "claude"}, "operation": "preview"}
                preview = send("/api/commands", worker)[1]["command"]
                self.assertIn("--model=claude-haiku-5-5", preview)
                self.assertIn("--effort=high", preview)
                self.assertEqual(saved_view["review_defaults"], {
                    "claude": {"model": "claude-opus-5-6", "effort": "high"},
                    "codex": {"model": "gpt-6.3-astra", "effort": "high"},
                })
                role_fields = {role[key] for role in saved_view["roles"] for key in ("model", "effort")}
                defaults = {field["name"]: field["default_label"] for field in saved_view["fields"]
                            if field["name"] not in role_fields}
                self.assertEqual(defaults, {
                    "--host-provider": "No host provider",
                    "--allow-provider": "Route can use any provider. Plan, Dispatch and Benchmark require a selection.",
                    "--routing-policy": "Balanced",
                    "--host-reserve-percent": "20% with a host provider",
                    "--model": "Automatic routing",
                    "--effort": "Set by routing",
                    "--claude-model": "claude-sonnet-5-6",
                    "--claude-effort": "Medium",
                    "--codex-model": "gpt-6.2-sol",
                    "--codex-effort": "Medium",
                    "--gemini-model": "gemini-4-neon",
                    "--gemini-effort": "Medium",
                    "--max-attempts": "1",
                    "--failure-output": "On",
                    "--diagnose-failures": "Off",
                    "--timeout": "7200 (2 hours)",
                    "--max-job-seconds": "No limit",
                    "--max-input-tokens": "No limit",
                    "--max-output-tokens": "No limit",
                    "--max-job-cost-usd": "No limit",
                    "--max-workers": "2",
                    "--record-metrics": "On",
                    "--record-job-text": "On",
                    "--strict-gates": "Off", "--quota-check-minutes": "3", "--count-chats": "On",
                })
                with patch.dict("os.environ", {"AGY_ORCHESTRATOR_HOST_PROVIDER": "codex"}):
                    host_view = send("/api/settings", saved)[1]
                self.assertEqual(host_view["fields"][0]["default_label"], "codex from the environment")
                for invalid in ({"--max-workers": False}, {"--max-job-cost-usd": float("inf")},
                                {"--effort": "medium"}, {"--extra-arg": "fixture"}):
                    self.assertEqual(send("/api/settings", invalid)[0], 400)
                    self.assertEqual(settings.load(), saved)
                prepared = send("/api/commands", {**route, "operation": "preview"})[1]
                self.assertIn("--routing-policy=economy", prepared["command"])
                self.assertIn("--allow-provider=claude", prepared["command"])
                self.assertIn("--preferred-model=claude-opus-5-6", prepared["command"])
                self.assertIn("--preferred-effort=high", prepared["command"])
                self.assertEqual(send("/api/settings", {})[0], 200)
                with patch("dashboard_commands.subprocess.Popen") as popen:
                    self.assertEqual(send("/api/commands", {**route, "operation": "run", "confirmed": True,
                                                           "preview_id": prepared["preview_id"]})[0], 400)
                    popen.assert_not_called()
                self.assertEqual(settings.load(), {})
                with patch("dashboard_commands.subprocess.Popen") as popen, \
                        patch.object(oj, "cmd_parallel") as run_parallel:
                    status, gates_view = send("/api/settings", {"--strict-gates": "on"})
                    self.assertEqual(status, 200)
                    self.assertIn("--strict-gates", [field["name"] for field in gates_view["fields"]])
                    self.assertIs(settings.saved_strict_gates(), True)
                    self.assertEqual(send("/api/settings", {"--strict-gates": "yes"})[0], 400)
                    self.assertIs(settings.saved_strict_gates(), True)
                    self.assertEqual(send("/api/settings", {})[0], 200)
                    self.assertIsNone(settings.saved_strict_gates())
                    popen.assert_not_called()
                    run_parallel.assert_not_called()
                page = (Path(dashboard.__file__).parent / "dashboard_live.html").read_text(encoding="utf-8")
                execution = re.search(r"const EXECUTION_FIELDS = \[([^\]]*)\]", page).group(1)
                for name in ("--max-workers", "--record-metrics", "--record-job-text", "--strict-gates",
                             "--quota-check-minutes", "--count-chats"):
                    self.assertIn(f"'{name}'", execution)
                self.assertIn("EXECUTION_FIELDS.includes(field.name)) group = 'execution'", page)
            finally:
                server.shutdown()
                serving.join()
