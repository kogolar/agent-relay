"""Integration tests use local Git repositories and simulated providers."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout, redirect_stderr
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from dashboard_data import job_details
import orchestrator_job as oj
from provider_quota import ProviderQuota, parse_codex_quota
from runtime_state import (SnapshotRejected, delete_workflow_refs, snapshot, snapshot_worktree,
                           workflow_ref)
from runtime_state import _is_secret_path, _reject_outside_links, _tree_entries
from costs import cost_estimate, cost_totals
from verification import budget_stop, metrics_report


class ExecutionFixture(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.repo = base / "repo"
        self.repo.mkdir()
        self.cache = base / "state"
        fake = base / "claude"
        fake.write_text(
            "#!" + sys.executable + "\n" + """
import json, sys, time
from pathlib import Path
level = sys.argv[sys.argv.index("--effort")+1]
assert "--model" in sys.argv
if sys.argv[-1] == "hold-reserve":
    Path("worker-ready").touch()
    deadline = time.monotonic() + 10
    while not Path("release-worker").exists():
        assert time.monotonic() < deadline
        time.sleep(0.02)
if "--resume" in sys.argv:
    assert sys.argv[sys.argv.index("--resume")+1] in ("local", "job1")
    assert "original-marker" not in sys.argv[-1]
    Path("resumed.txt").write_text("yes")
if "sleep-clean" in sys.argv[-1]:
    if "quota" in sys.argv[-1]:
        print("Rate limit exceeded, try again in 15 minutes", file=sys.stderr, flush=True)
    time.sleep(20)
if "partial" in sys.argv[-1]:
    Path("app.py").write_text("partial")
    print(json.dumps({"session_id":"job1", "is_error": True, "error": "rate_limit_error"}))
    print("Rate limit exceeded, try again in 15 minutes", file=sys.stderr)
    sys.exit(1)
if "stop" in sys.argv[-1]:
    print(json.dumps({"is_error": True, "error": "rate_limit_error"}))
    print("Rate limit exceeded, try again in 15 minutes", file=sys.stderr)
    sys.exit(1)
Path("app.py").write_text(level)
# Claude Code reports the cost of the whole session, so a resumed run adds to the earlier runs.
total = Path(__file__).with_name("cost-" + Path.cwd().name)
cost = 0.2 + (float(total.read_text()) if "--resume" in sys.argv and total.exists() else 0)
total.write_text(str(cost))
print(json.dumps({"session_id":"local", "num_turns":2, "total_cost_usd":cost, "result":"done",
                  "usage":{"input_tokens":10,"cache_read_input_tokens":5,"output_tokens":3}}))
""", encoding="utf-8")
        fake.chmod(0o700)
        env = patch.dict(os.environ, {"AGY_ORCHESTRATOR_CACHE_DIR": str(self.cache),
                                      "AGY_ORCHESTRATOR_HOST_PROVIDER": "",
                                      "CLAUDE_BIN": str(fake), "CODEX_BIN": sys.executable,
                                      "AGY_BIN": str(base / "agy-unavailable"),
                                      "GEMINI_BIN": str(base / "gemini-unavailable")})
        env.start()
        self.addCleanup(env.stop)
        cache = patch.object(oj, "read_codex_models_cache", return_value={"exists": False})
        cache.start()
        self.addCleanup(cache.stop)
        # The fake workers count their runs, so a quota read must not start them.
        usage = patch("provider_quota._read_claude_usage", return_value=None)
        self.claude_usage = usage.start()
        self.addCleanup(usage.stop)
        self.git("init")
        (self.repo / "app.py").write_text("initial")
        self.git("add", "app.py")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "initial")

    def git(self, *args: str) -> None:
        subprocess.run(["git", *args], cwd=self.repo, capture_output=True, check=True)

    def cli(self, *args: str, expected: int = 0) -> dict:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = oj.main(list(args))
        self.assertEqual(rc, expected, f"stderr:\n{err.getvalue()}\nstdout:\n{out.getvalue()}")
        if expected == 2:
            self.assertIn("Error:", err.getvalue())
            return {}
        return json.loads(out.getvalue())


    def install_codex_fixture(self, used_percent: int) -> None:
        fake = self.repo.parent / "codex"
        fake.write_text(
            "#!" + sys.executable + "\n" + f"used_percent = {used_percent}\n" + """
import json
from pathlib import Path
import sys

if sys.argv[1] == "app-server":
    init = json.loads(input())
    assert init["method"] == "initialize"
    print(json.dumps({"id": init["id"], "result": {}}), flush=True)
    assert json.loads(input())["method"] == "initialized"
    request = json.loads(input())
    assert request["method"] == "account/rateLimits/read"
    print(json.dumps({"method": "test/notification"}), flush=True)
    print(json.dumps({"id": request["id"], "result": {
        "rateLimits": {"primary": {"usedPercent": used_percent, "windowDurationMins": 300}}
    }}), flush=True)
else:
    Path("codex-started").touch()
    print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "done"}}))
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}))
""",
            encoding="utf-8",
        )
        fake.chmod(0o700)
        env = patch.dict(os.environ, {"CODEX_BIN": str(fake)})
        env.start()
        self.addCleanup(env.stop)

    def install_agy_fixture(self, remaining_fraction: float) -> None:
        fake = self.repo.parent / "agy"
        usage = {"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": [
            {"buckets": [{"id": "gemini-5h", "remaining_fraction": remaining_fraction}]},
        ]}}}
        fake.write_text(
            "#!" + sys.executable + "\nimport json, sys\nfrom pathlib import Path\n"
            + f"usage = {json.dumps(usage)!r}\n" + """
if sys.argv[1:] == ["usage", "--json"]:
    print(usage)
else:
    Path("agy-started").touch()
    print(json.dumps({"status": "SUCCESS", "result": "done"}))
""", encoding="utf-8")
        fake.chmod(0o700)
        env = patch.dict(os.environ, {"AGY_BIN": str(fake)})
        env.start()
        self.addCleanup(env.stop)



class ProducerResultTests(ExecutionFixture):
    RESULT = {"decisions": ["marker-7f3a"], "interfaces": [], "open_questions": [], "warnings": []}

    def produce(self, provider: str, stdout: str, *, stderr: str = "",
                code: int = 0) -> tuple[dict, dict]:
        fake = self.repo.parent / f"producer-{provider}"
        fake.write_text("#!" + sys.executable + "\nimport sys\n"
                        + f"sys.stdout.write({stdout!r})\nsys.stderr.write({stderr!r})\n"
                        + f"sys.exit({code})\n", encoding="utf-8")
        fake.chmod(0o700)
        variable = {"claude": "CLAUDE_BIN", "codex": "CODEX_BIN", "gemini": "AGY_BIN"}[provider]
        sink: dict = {}
        with patch.dict(os.environ, {variable: str(fake), oj.WORKER_ENV_FLAG: ""}):
            _, entry = oj.execute_single_run(
                provider=provider, cwd=self.repo, prompt="plan", model=None, effort="medium",
                skills=[], allow_claude_only_skill=False, lean=True, include_default_guardrails=False,
                restricted=True, route_quota=oj.ProviderQuota(), result_schema=True, result_sink=sink)
        return entry, sink

    @staticmethod
    def claude_output(**fields: object) -> str:
        return json.dumps({"type": "result", "session_id": "s1", "num_turns": 2, "result": "", **fields})

    @staticmethod
    def codex_output(*messages: str) -> str:
        events = [{"type": "item.completed", "item": {"type": "agent_message", "text": text}}
                  for text in messages]
        events.append({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}})
        return "\n".join(json.dumps(event) for event in events)

    @staticmethod
    def agy_output(**fields: object) -> str:
        return json.dumps({"status": "SUCCESS", "conversation_id": "c1", **fields})

    def assert_valid(self, entry: dict, sink: dict) -> None:
        self.assertTrue(entry["ok"], entry)
        self.assertFalse(entry["invalid_response"])
        self.assertEqual(entry["result_status"], "valid")
        self.assertEqual(sink["result"], self.RESULT)

    def test_claude_structured_output_is_valid(self) -> None:
        self.assert_valid(*self.produce("claude", self.claude_output(structured_output=self.RESULT)))

    def test_reused_sink_drops_previous_result(self) -> None:
        sink = {"result": self.RESULT}
        oj.execute_single_run(provider="claude", cwd=self.repo, prompt="edit", model=None, effort="medium",
                              skills=[], allow_claude_only_skill=False, lean=True, include_default_guardrails=False,
                              result_schema=True, result_sink=sink)
        self.assertNotIn("result", sink)

    def test_codex_final_message_json_is_valid(self) -> None:
        self.assert_valid(*self.produce("codex", self.codex_output("I start now.", json.dumps(self.RESULT))))

    def test_agy_json_response_is_valid(self) -> None:
        self.assert_valid(*self.produce("gemini", self.agy_output(response=json.dumps(self.RESULT))))

    def test_agy_structured_output_alone_is_valid(self) -> None:
        self.assert_valid(*self.produce("gemini", self.agy_output(structured_output=self.RESULT)))

    def test_prose_around_json_is_invalid(self) -> None:
        text = "Here is the result: " + json.dumps(self.RESULT)
        for provider, stdout in (("codex", self.codex_output(json.dumps(self.RESULT), text)),
                                 ("gemini", self.agy_output(response=text))):
            with self.subTest(provider=provider):
                entry, sink = self.produce(provider, stdout)
                self.assertEqual(entry["result_status"], "invalid")
                self.assertNotIn("result", sink)

    def test_producer_without_answer_is_missing(self) -> None:
        for provider, stdout in (("claude", self.claude_output()), ("codex", self.codex_output()),
                                 ("gemini", self.agy_output())):
            with self.subTest(provider=provider):
                entry, sink = self.produce(provider, stdout)
                self.assertEqual(entry["result_status"], "missing")
                self.assertNotIn("result", sink)

    def test_rate_limited_producer_has_missing_result(self) -> None:
        stdout = self.claude_output(structured_output=self.RESULT, is_error=True, error="rate_limit_error")
        for code in (0, 1):
            with self.subTest(code=code):
                oj.clear_cooldowns()
                entry, sink = self.produce("claude", stdout, stderr="Rate limit exceeded", code=code)
                self.assertTrue(entry["rate_limited"])
                self.assertEqual(entry["result_status"], "missing")
                self.assertNotIn("result", sink)

    def test_failed_exit_does_not_read_the_output(self) -> None:
        with patch.object(oj, "extract_result", side_effect=AssertionError("must not read")):
            entry, sink = self.produce("claude", self.claude_output(structured_output=self.RESULT), code=1)
        self.assertEqual(entry["result_status"], "missing")
        self.assertNotIn("result", sink)

    def test_producer_diagnostics_never_repeat_worker_text(self) -> None:
        marker = "private-diagnostic-037d"
        for error, flag in (("authentication_error", "auth_error"), ("rate_limit_error", "rate_limited")):
            with self.subTest(error=error):
                stdout = self.claude_output(result=marker, is_error=True, error=error,
                                            permission_denials=[{"reason": marker}])
                entry, sink = self.produce("claude", stdout, stderr=marker, code=1)
                self.assertTrue(entry[flag])
                self.assertTrue(entry["blocked"])
                self.assertIn(marker, sink["stdout"])
                self.assertNotIn(marker, json.dumps(entry))
                self.assertNotIn(marker, json.dumps(oj.compact_result(entry)))
                if flag == "rate_limited":
                    packet = json.loads(Path(entry["handoff_file"]).read_text())
                    self.assertEqual(packet["failure_reason"], "rate_limited")
                    self.assertEqual(oj.load_active_cooldowns()["claude"]["reason"], "rate_limited")

    def test_producer_rate_limit_excerpts_use_only_the_status(self) -> None:
        detail = "Rate limit exceeded on fixture-97"
        for parsed, stderr in (({"error": "rate_limit_error", "result": detail}, ""),
                               ({"error": {"type": "rate_limit_error", "message": detail}}, ""),
                               ({"api_error_status": 429, "message": detail}, ""), ({}, detail)):
            with self.subTest(parsed=parsed):
                self.assertEqual(oj.detect_rate_limit(parsed, stderr=stderr)["rate_limit_reason"], detail)
                self.assertEqual(oj.detect_rate_limit(parsed, stderr=stderr, producer=True),
                                 {"rate_limited": True, "rate_limit_reason": "rate_limited"})

    def test_producer_rejects_text_in_usage_metadata(self) -> None:
        marker = "unexpected-worker-text-924"
        stdout = self.claude_output(structured_output=self.RESULT, num_turns={"result": marker},
                                    modelUsage={marker: {}})
        entry, sink = self.produce("claude", stdout)
        self.assert_valid(entry, sink)
        self.assertNotIn(marker, json.dumps(entry))

    def test_public_entry_uses_an_allowlist_for_producers_only(self) -> None:
        entry = {"ok": True, "result_status": "valid", "unexpected": "private",
                 "outcome": {"summary": "private"}, "parsed": {"result": "private"}}
        safe = {"suggested_fallbacks": [{"provider": "codex"}],
                "attached_skills": [{"name": "review"}], "skill_warnings": ["Runner warning"]}
        entry.update(safe)
        self.assertEqual(oj.public_entry(entry), {"ok": True, "result_status": "valid", **safe})
        self.assertNotIn("private", json.dumps(oj.compact_result(entry)))
        ordinary = dict(entry, result_status=None)
        self.assertEqual(oj.public_entry(ordinary), ordinary)
        self.assertEqual(oj.compact_result(ordinary)["result"], "private")

    def test_result_is_only_in_the_sink(self) -> None:
        answer = json.dumps(self.RESULT)
        cases = (("claude", self.claude_output(result=answer, structured_output=self.RESULT)),
                 ("codex", self.codex_output(answer)),
                 ("gemini", self.agy_output(response=answer)))
        for provider, stdout in cases:
            with self.subTest(provider=provider):
                entry, sink = self.produce(provider, stdout, stderr="note marker-7f3a")
                self.assert_valid(entry, sink)
                self.assertNotIn("marker-7f3a", json.dumps(entry))
                self.assertNotIn("marker-7f3a", json.dumps(oj.compact_result(entry)))
                self.assertEqual(sink["stdout"], stdout)
                self.assertEqual(sink["stderr"], "note marker-7f3a")
        stored = [path.read_text(encoding="utf-8") for path in self.cache.rglob("*") if path.is_file()]
        self.assertFalse([text for text in stored if "marker-7f3a" in text])


class ExecutionTests(ExecutionFixture):
    def test_agy_non_producer_accepts_structured_output_alone(self) -> None:
        fake = self.repo.parent / "agy-structured"
        answer = {"summary": "done"}
        reply = json.dumps({"status": "SUCCESS", "conversation_id": "c1", "structured_output": answer})
        fake.write_text(f"#!{sys.executable}\nprint({reply!r})\n", encoding="utf-8")
        fake.chmod(0o700)
        with patch.dict(os.environ, {"AGY_BIN": str(fake)}):
            result = self.cli("run", "--provider", "gemini", "--outside-antigravity",
                              "--cwd", str(self.repo), "--prompt", "edit", "--compact")
        self.assertTrue(result["ok"])
        self.assertEqual(result["result"], answer)
        self.assertFalse(result["invalid_response"])
        self.assertIsNone(result.get("result_status"))

    AGY_DENIAL = ('jetski: no output produced — a tool required the "command" permission that headless mode cannot prompt '
                  "for, so it was auto-denied. Add an allow-rule under permissions.allow in settings.json (e.g. "
                  "command(<target>)). Alternatively, re-run with --dangerously-skip-permissions to auto-approve all tools.")

    def run_agy(self, *args: str, expected: int = 0, stderr: str = "", **fields: object) -> dict:
        fake = self.repo.parent / "agy-denied"
        reply = json.dumps({"status": "SUCCESS", "conversation_id": "c1", "num_turns": 1, **fields})
        fake.write_text(f"#!{sys.executable}\nimport sys\nprint({reply!r})\nprint({stderr!r}, file=sys.stderr)\n",
                        encoding="utf-8")
        fake.chmod(0o700)
        with patch.dict(os.environ, {"AGY_BIN": str(fake)}):
            return self.cli("run", "--provider", "gemini", "--outside-antigravity", "--cwd", str(self.repo),
                            "--prompt", "edit", *(args or ("--compact",)), expected=expected)

    def test_agy_denial_without_an_answer_is_blocked(self) -> None:
        denied = [{"action": "command", "display_name": "Bash"}]
        for args in (("--wrap-json",), ("--compact",)):
            with self.subTest(args=args):
                result = self.run_agy(*args, expected=1, stderr=self.AGY_DENIAL, response="", denied_actions=denied)
                self.assertEqual((result["status"], result["blocked"]), ("waiting_for_approval", True))
                self.assertEqual(result["permission_denials"], denied)
                self.assertIn("agy denied them: Bash (command). Add a narrow rule", result["stderr"])
                self.assertIn('required the "command" permission', result["stderr"])
                for unsafe in ("--dangerously-skip-permissions", "unblock"):
                    self.assertNotIn(unsafe, json.dumps(result))
                job = oj.load_job(result["job_id"])
                self.assertEqual(job["stop_reason"], "blocked")
                self.assertEqual(job_details(job)["attempts"][0]["denied_tools"], ["Bash (command)"])

    def test_agy_denial_with_an_answer_is_a_warning(self) -> None:
        result = self.run_agy(response="done", denied_actions=[{"action": "read_file", "display_name": "ReadFile"}] * 2)
        self.assertEqual((result["ok"], result["blocked"], result["status"]), (True, False, "awaiting_acceptance"))
        self.assertIn("agy denied them: ReadFile (read_file). The answer can be incomplete.", result["stderr"])
        self.assertEqual(oj.load_job(result["job_id"])["attempts"][0]["denied_tools"], ["ReadFile (read_file)"])

    def test_agy_empty_answer_without_a_usable_denial_is_invalid(self) -> None:
        for denied in (None, [], "command", {"action": "command"}, [None, 3, "command", {}, {"action": 5}, {"action": " "}]):
            with self.subTest(denied=denied):
                result = self.run_agy(expected=1, response="", denied_actions=denied)
                self.assertEqual((result["status"], result["blocked"]), ("failed", False))
                self.assertEqual(oj.load_job(result["job_id"])["stop_reason"], "invalid_response")
                self.assertEqual(result["permission_denials"], [])
                self.assertNotIn("agy denied", result["stderr"])
        result = self.run_agy(expected=1, response="")
        self.assertEqual(oj.load_job(result["job_id"])["stop_reason"], "invalid_response")

    def test_agy_denial_does_not_hide_a_usage_limit(self) -> None:
        result = self.run_agy(expected=1, response="", status="ERROR", error="RESOURCE_EXHAUSTED: rate limit exceeded",
                              denied_actions=[{"action": "command"}])
        self.assertEqual(oj.load_job(result["job_id"])["stop_reason"], "rate_limited")

    def test_codex_cost_estimate_reaches_job_and_usage_reports(self) -> None:
        self.install_codex_fixture(10)
        result = self.cli("dispatch", "--task-type", "tests_fast", "--allow-provider", "codex",
                          "--model", "gpt-6.2-sol", "--prompt", "fixture", "--cwd", str(self.repo),
                          "--verify-json", '["true"]')
        attempt = result["attempts"][0]
        self.assertIsNone(attempt["cost_usd"])
        self.assertEqual(attempt["estimated_cost_usd"], 0.000012)
        self.assertEqual(attempt["estimate_rates"], {"input_per_1m": 2.0, "output_per_1m": 10.0})
        self.assertEqual(result["worker"]["estimated_cost_usd"], 0.000012)
        self.assertEqual(budget_stop([attempt], {"cost_usd": 1}), "usage_unknown")
        for summary in (metrics_report()[0], self.cli("performance")[0]):
            self.assertIsNone(summary["cost_usd"])
            self.assertEqual(summary["estimated_cost_usd"], 0.000012)
            self.assertEqual(summary["cost_total_usd"], 0.000012)
            self.assertEqual(summary["estimated_attempts"], 1)

    def test_cost_estimates_distinguish_legacy_tokens_from_missing_cost(self) -> None:
        legacy = {"model": "gemini-4-neon", "provider": "gemini", "input_tokens": 1_000, "output_tokens": 200}
        self.assertEqual(cost_estimate(legacy)["estimated_cost_usd"], 0.006)
        for attempt in ({**legacy, "input_tokens": 0}, {**legacy, "output_tokens": None},
                        {**legacy, "output_tokens": True}, {**legacy, "model": "unknown"},
                        {**legacy, "provider": "codex"}, {**legacy, "cost_usd": 0},
                        {**legacy, "models_used": ["gemini-4-neon", "gemini-4-carbon"]}):
            with self.subTest(attempt=attempt):
                self.assertIsNone(cost_estimate(attempt)["estimated_cost_usd"])
        saved = {**legacy, **cost_estimate(legacy)}
        with patch.dict(oj.MODEL_CATALOG, {"gemini-4-neon": {
            "provider": "gemini", "input_per_1m": 30, "output_per_1m": 150,
        }}):
            self.assertEqual(cost_estimate(saved)["estimated_cost_usd"], 0.006)
            self.assertEqual(cost_estimate(legacy)["estimated_cost_usd"], 0.06)
        combined = cost_totals([legacy, {"cost_usd": 0.1}])
        self.assertAlmostEqual(combined["cost_total_usd"], 0.106)
        partial = cost_totals([legacy, {"cost_usd": None}])
        self.assertIsNone(partial["cost_total_usd"])
        self.assertEqual(partial["unknown_cost_attempts"], 1)

    def test_dispatch_skips_exhausted_codex_before_launch(self) -> None:
        self.install_codex_fixture(100)
        args = ["--task-type", "tests_fast"]
        route = self.cli("route", *args)
        codex = route["fallback_chain"][0]
        self.assertEqual(codex["quota"]["status"], "exhausted")
        self.assertFalse(codex["available"])
        result = self.cli("dispatch", *args, "--allow-provider", "codex", "--allow-provider", "claude",
                          "--cwd", str(self.repo), "--prompt", "edit",
                          "--verify-json", json.dumps([sys.executable, "-c", "pass"]))
        self.assertEqual(result["worker"]["provider"], "claude")
        self.assertFalse((self.repo / "codex-started").exists())

    def test_host_prefers_allowed_alternate_even_when_quota_remains(self) -> None:
        self.install_codex_fixture(10)
        route = self.cli("route", "--task-type", "tests_fast", "--host-provider", "codex",
                         "--allow-provider", "claude", "--allow-provider", "codex")
        self.assertEqual(route["selected"]["provider"], "claude")
        codex = next(item for item in route["fallback_chain"] if item["provider"] == "codex")
        self.assertTrue(codex["available"])
        self.assertTrue(codex["shares_host_quota"])
        result = self.cli("dispatch", "--task-type", "tests_fast", "--host-provider", "codex",
                          "--allow-provider", "claude", "--allow-provider", "codex",
                          "--cwd", str(self.repo), "--prompt", "edit", "--verify-json", '["true"]')
        self.assertEqual(result["worker"]["provider"], "claude")

    def test_pinned_host_reserve_blocks_exact_boundary_and_accepts_lower_reserve(self) -> None:
        self.install_codex_fixture(80)
        args = ("dispatch", "--task-type", "tests_fast", "--host-provider", "codex",
                "--allow-provider", "codex", "--model", "gpt-6.2-sol", "--cwd", str(self.repo),
                "--prompt", "edit", "--verify-json", '["true"]')
        self.cli(*args, expected=2)
        self.assertFalse((self.repo / "codex-started").exists())
        self.assertTrue(self.cli(*args, "--host-reserve-percent", "19")["verified"])

    def test_shared_host_quota_is_read_again_before_dispatch(self) -> None:
        self.install_codex_fixture(10)
        quota = [parse_codex_quota({"rateLimits": {"primary": {"usedPercent": used}}})
                 for used in (10, 90)]
        with patch.object(oj, "read_provider_quota", side_effect=quota) as probe:
            self.cli("dispatch", "--host-provider", "codex", "--allow-provider", "codex",
                     "--task-type", "tests_fast", "--cwd", str(self.repo), "--prompt", "edit",
                     "--verify-json", '["true"]', expected=2)
        self.assertEqual(probe.call_count, 2)
        self.assertFalse((self.repo / "codex-started").exists())

    def test_retry_respects_host_reserve_and_keeps_previous_results(self) -> None:
        self.install_codex_fixture(10)
        quota = [parse_codex_quota({"rateLimits": {"primary": {"usedPercent": used}}})
                 for used in (10, 90)]
        with patch.object(oj, "read_provider_quota", side_effect=lambda provider, *_, **__:
                          quota.pop(0) if provider == "codex" else ProviderQuota()):
            result = self.cli("dispatch", "--host-provider", "codex", "--task-type", "tests_fast",
                              "--allow-provider", "claude", "--allow-provider", "codex",
                              "--max-attempts", "3", "--cwd", str(self.repo), "--prompt", "edit",
                              "--verify-json", '["false"]', expected=1)
        self.assertEqual([attempt["provider"] for attempt in result["attempts"]], ["claude", "claude"])
        self.assertIn("20% reserve", result["skipped_attempts"][0]["reason"])
        self.assertFalse((self.repo / "codex-started").exists())

    def claude_limits(self, session: int, weekly: int = 0) -> None:
        self.claude_usage.return_value = {"rate_limits": {"limits": [
            {"kind": "session", "percent": session}, {"kind": "weekly_all", "percent": weekly}]}}

    def test_exhausted_claude_quota_stops_the_worker_before_launch(self) -> None:
        self.claude_limits(10, 100)
        route = self.cli("route", "--task-type", "coding", "--allow-provider", "claude", "--allow-provider", "codex")
        claude = next(item for item in route["fallback_chain"] if item["provider"] == "claude")
        self.assertFalse(claude["available"])
        self.assertIn("claude quota exhausted (weekly window)", claude["unavailable_reason"])
        run = ("run", "--provider", "claude", "--cwd", str(self.repo), "--prompt", "edit", "--json")
        self.cli(*run, expected=2)
        self.assertEqual((self.repo / "app.py").read_text(), "initial")
        # The subscription quota does not apply to a --bare run.
        self.cli(*run, "--bare")
        self.assertNotEqual((self.repo / "app.py").read_text(), "initial")

    def test_known_claude_host_quota_runs_without_approval_and_keeps_the_reserve(self) -> None:
        args = ("dispatch", "--host-provider", "claude", "--allow-provider", "claude", "--task-type", "tests_fast",
                "--cwd", str(self.repo), "--prompt", "edit", "--verify-json", '["true"]')
        self.claude_limits(80)
        self.cli(*args, expected=2)
        self.cli(*args, "--allow-unknown-host-quota", expected=2)
        self.claude_limits(79)
        self.assertTrue(self.cli(*args)["verified"])

    def test_unknown_claude_host_needs_approval_and_foreground(self) -> None:
        args = ("--host-provider", "claude", "--cwd", str(self.repo), "--prompt", "edit")
        self.cli("run", "--provider", "claude", *args, expected=2)
        self.assertEqual((self.repo / "app.py").read_text(), "initial")
        self.cli("bg", *args, "--allow-unknown-host-quota", expected=2)
        self.assertTrue(self.cli("run", "--provider", "claude", *args,
                                 "--allow-unknown-host-quota", "--compact")["ok"])

    def test_native_antigravity_host_never_launches_its_cli(self) -> None:
        with patch.object(oj, "select_gemini_backend", side_effect=AssertionError("launched CLI")):
            route = self.cli("route", "--host-provider", "gemini", "--allow-provider", "gemini",
                             "--task-type", "ui_prototype", expected=1)
            gemini = next(item for item in route["fallback_chain"] if item["provider"] == "gemini")
            self.assertIn("host quota is unknown", gemini["unavailable_reason"])
            route = self.cli("route", "--host-provider", "gemini", "--allow-provider", "gemini",
                             "--task-type", "ui_prototype", "--allow-unknown-host-quota")
            self.assertEqual(route["selected"]["execution"], "native_antigravity")
            self.cli("run", "--provider", "gemini", "--host-provider", "gemini", "--prompt", "edit",
                     "--allow-unknown-host-quota", expected=2)

    def gemini_host_dispatch(self, *extra: str, expected: int = 0) -> dict:
        return self.cli("dispatch", "--task-type", "ui_prototype", "--host-provider", "gemini",
                        "--allow-provider", "gemini", "--cwd", str(self.repo), "--prompt", "edit",
                        "--verify-json", '["true"]', *extra, expected=expected)

    def test_gemini_host_outside_antigravity_runs_agy_under_reserve(self) -> None:
        self.install_agy_fixture(0.9)
        self.gemini_host_dispatch(expected=2)
        self.assertFalse((self.repo / "agy-started").exists())
        result = self.gemini_host_dispatch("--outside-antigravity")
        self.assertEqual(result["worker"]["provider"], "gemini")
        self.assertTrue(result["verified"])
        self.assertTrue((self.repo / "agy-started").exists())
        self.assertTrue(oj.load_job(result["job_id"])["host_outside_antigravity"])
        route = self.cli("route", "--task-type", "ui_prototype", "--host-provider", "gemini",
                         "--allow-provider", "gemini", "--outside-antigravity")
        self.assertEqual((route["selected"]["execution"], route["selected"]["gemini_backend"]), ("cli", "agy"))
        self.assertTrue(route["selected"]["shares_host_quota"])

    def test_gemini_host_outside_antigravity_keeps_the_reserve(self) -> None:
        self.install_agy_fixture(0.1)
        self.gemini_host_dispatch("--outside-antigravity", expected=2)
        self.assertFalse((self.repo / "agy-started").exists())
        route = self.cli("route", "--task-type", "ui_prototype", "--host-provider", "gemini",
                         "--allow-provider", "gemini", "--outside-antigravity", expected=1)
        gemini = next(item for item in route["fallback_chain"] if item["provider"] == "gemini")
        self.assertIn("20% reserve", gemini["unavailable_reason"])

    def test_saved_antigravity_environment_cannot_be_widened(self) -> None:
        inside = {"host_provider": "gemini", "host_reserve_percent": 20}
        outside = {**inside, "host_outside_antigravity": True}
        caller = oj.HostReserve("gemini", 20, False, True)
        self.assertFalse(oj.restore_policy(inside, caller)[0].outside_antigravity)
        self.assertTrue(oj.restore_policy(outside, caller)[0].outside_antigravity)
        self.assertTrue(oj.restore_policy(outside, oj.HostReserve())[0].outside_antigravity)
        self.assertFalse(oj.restore_policy(outside, oj.HostReserve("gemini"))[0].outside_antigravity)
        with self.assertRaisesRegex(ValueError, "supervisor environment"):
            oj.restore_policy({**inside, "host_outside_antigravity": "yes"}, caller)

    def test_shared_host_lock_blocks_another_process_and_releases(self) -> None:
        args = ("run", "--provider", "claude", "--host-provider", "claude",
                "--allow-unknown-host-quota", "--cwd", str(self.repo), "--compact")
        with subprocess.Popen([sys.executable, oj.__file__, *args, "--prompt", "hold-reserve"],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as worker:
            try:
                deadline = time.monotonic() + 5
                while not (self.repo / "worker-ready").exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue((self.repo / "worker-ready").exists())
                jobs = [{"provider": "claude", "cwd": str(self.repo), "prompt": "edit"}]
                result = self.cli("parallel", "--host-provider", "claude",
                                  "--allow-unknown-host-quota", "--jobs-json", json.dumps(jobs), expected=1)
                job = result["jobs"][0]
                self.assertTrue(job["host_quota_blocked"])
                self.assertIn("already uses", job["skip_reason"])
            finally:
                (self.repo / "release-worker").touch()
                try:
                    _, stderr = worker.communicate(timeout=10)
                except subprocess.TimeoutExpired:
                    worker.kill()
                    worker.communicate()
                    raise
            self.assertEqual(worker.returncode, 0, stderr)
        self.assertTrue(self.cli(*args, "--prompt", "edit")["ok"])

    def test_run_blocks_exhausted_codex_before_worktree_creation(self) -> None:
        self.install_codex_fixture(100)
        self.cli("run", "--provider", "codex", "--cwd", str(self.repo), "--prompt", "edit",
                 "--worktree", "blocked", expected=2)
        self.assertFalse((self.repo / "codex-started").exists())
        self.assertEqual(subprocess.check_output(["git", "worktree", "list", "--porcelain"],
                                                 cwd=self.repo, text=True).count("worktree "), 1)

    def test_pinned_dispatch_checks_quota_before_creating_worktree(self) -> None:
        self.install_codex_fixture(100)
        self.cli("dispatch", "--task-type", "tests_fast", "--model", "gpt-6.2-sol",
                 "--allow-provider", "codex", "--cwd", str(self.repo), "--prompt", "edit",
                 "--worktree", "blocked", "--verify-json", '["true"]', expected=2)
        self.assertEqual(subprocess.check_output(["git", "worktree", "list", "--porcelain"],
                                                 cwd=self.repo, text=True).count("worktree "), 1)

    def test_dispatch_verifies_inside_the_worker_worktree(self) -> None:
        result = self.cli("dispatch", "--task-type", "coding", "--allow-provider", "claude",
                          "--cwd", str(self.repo), "--prompt", "edit", "--worktree", "isolated",
                          "--verify-json", json.dumps([sys.executable, "-c",
                          "from pathlib import Path; assert Path('app.py').read_text() == 'medium'"]))
        self.assertTrue(result["verified"])
        self.assertEqual((self.repo / "app.py").read_text(), "initial")

    def test_worktree_diff_and_apply_preserve_workspace_index(self) -> None:
        result = self.cli("dispatch", "--task-type", "coding", "--allow-provider", "claude",
                          "--cwd", str(self.repo), "--prompt", "edit", "--worktree", "isolated",
                          "--verify-json", '["true"]')
        job_id = result["job_id"]
        job = oj.load_job(job_id)
        tree = Path(job["cwd"])
        self.assertEqual(Path(job["origin_cwd"]), self.repo.resolve())
        binary = b"\x00\xffbinary"
        (tree / "new.bin").write_bytes(binary)
        (tree / "new.txt").write_text("new content")
        original_head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.repo)
        index_before = subprocess.check_output(["git", "diff", "--cached"], cwd=self.repo)
        self.git("config", "diff.noprefix", "true")
        self.assertEqual(self.cli("worktree-file", job_id, "--file", "app.py"),
                         {"before": "initial", "after": "medium"})
        self.assertEqual(self.cli("worktree-file", job_id, "--file", "new.txt"),
                         {"before": "", "after": "new content"})
        self.cli("worktree-file", job_id, "--file", "new.bin", expected=2)
        self.cli("worktree-file", job_id, "--file", "../app.py", expected=2)
        (self.repo / "app.py").write_text("conflict")
        self.cli("apply-worktree", job_id, "--cwd", str(self.repo), expected=2)
        self.assertEqual((self.repo / "app.py").read_text(), "conflict")
        self.assertFalse((self.repo / "new.bin").exists())
        (self.repo / "app.py").write_text("initial")
        self.assertTrue(self.cli("apply-worktree", job_id, "--cwd", str(self.repo))["applied"])
        self.assertEqual((self.repo / "app.py").read_text(), "medium")
        self.assertEqual((self.repo / "new.bin").read_bytes(), binary)
        self.assertEqual((self.repo / "new.txt").read_text(), "new content")
        self.assertEqual(subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.repo), original_head)
        self.assertEqual(subprocess.check_output(["git", "diff", "--cached"], cwd=self.repo), index_before)
        self.assertEqual(subprocess.check_output(["git", "for-each-ref", "refs/relay"], cwd=self.repo), b"")

    def test_worktree_transfer_rejects_unsafe_records_and_paths(self) -> None:
        result = self.cli("dispatch", "--task-type", "coding", "--allow-provider", "claude",
                          "--cwd", str(self.repo), "--prompt", "edit", "--worktree", "isolated",
                          "--verify-json", '["true"]')
        job_id = result["job_id"]
        job = oj.load_job(job_id)
        tree = Path(job["cwd"])
        record = self.cache / "jobs" / f"{job_id}.json"
        (tree / "sub").mkdir()
        for fields in ({"cwd": str(self.repo)}, {"cwd": "relative"}, {"origin_cwd": "relative"},
                       {"origin_cwd": str(tree / "sub")}, {"input_commit": "malformed"}):
            with self.subTest(fields=fields):
                oj.atomic_json(record, {**job, **fields})
                self.cli("worktree-file", job_id, "--file", "app.py", expected=2)
                self.cli("apply-worktree", job_id, "--cwd", str(self.repo), expected=2)
        oj.atomic_json(record, job)
        self.cli("apply-worktree", job_id, "--cwd", str(tree), expected=2)
        (tree / "outside").symlink_to(self.repo / "app.py")
        self.cli("apply-worktree", job_id, "--cwd", str(self.repo), expected=2)
        (tree / "outside").unlink()
        (tree / "fixture.pem").touch()  # A synthetic forbidden path, without secret contents.
        self.cli("apply-worktree", job_id, "--cwd", str(self.repo), expected=2)
        self.cli("worktree-file", job_id, "--file", "fixture.pem", expected=2)
        self.assertEqual((self.repo / "app.py").read_text(), "initial")
        self.assertFalse((self.repo / "fixture.pem").exists())
        self.assertEqual(subprocess.check_output(["git", "for-each-ref", "refs/relay"], cwd=self.repo), b"")

    def test_run_starts_codex_when_quota_remains(self) -> None:
        self.install_codex_fixture(10)
        self.cli("run", "--provider", "codex", "--cwd", str(self.repo), "--prompt", "edit", "--wrap-json")
        self.assertTrue((self.repo / "codex-started").exists())

    def test_parallel_skips_exhausted_codex_and_runs_claude(self) -> None:
        self.install_codex_fixture(100)
        jobs = [{"provider": provider, "cwd": str(self.repo), "prompt": "edit"}
                for provider in ("codex", "claude")]
        result = self.cli("parallel", "--jobs-json", json.dumps(jobs), expected=1)
        self.assertEqual(result["succeeded"], 1)
        self.assertEqual(result["rate_limited_jobs"][0]["failure_stage"], "before_start")
        self.assertTrue(result["jobs"][0]["skipped"])
        self.assertEqual(oj.load_job(result["jobs"][0]["job_id"])["stop_reason"], "provider_stopped")
        self.assertFalse((self.repo / "codex-started").exists())

    def test_route_skips_exhausted_antigravity_gemini_pool(self) -> None:
        fake = self.repo.parent / "agy"
        payload = {"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": [
            {"buckets": [{"id": "gemini-weekly", "remaining_fraction": 0}]},
            {"buckets": [{"id": "3p-weekly", "remaining_fraction": 1}]},
        ]}}}
        fake.write_text("#!" + sys.executable + "\nimport sys\n"
                        + "assert sys.argv[1:] == ['usage', '--json']\n"
                        + f"print({json.dumps(payload)!r})\n", encoding="utf-8")
        fake.chmod(0o700)
        with patch.dict(os.environ, {"AGY_BIN": str(fake)}):
            result = self.cli("route", "--outside-antigravity", "--task-type", "ui_prototype")
        self.assertEqual(result["fallback_chain"][0]["quota"]["status"], "exhausted")
        self.assertEqual(result["selected"]["provider"], "claude")

    def test_resumed_run_saves_only_its_own_cost(self) -> None:
        # Like Claude Code, this worker reports the cost of the whole session.
        (self.repo.parent / "claude").write_text("#!" + sys.executable + """
import json, sys
print(json.dumps({"type": "result", "session_id": "local", "result": "done", "total_cost_usd": float(sys.argv[-1]),
                  "usage": {"input_tokens": 10, "cache_read_input_tokens": 5, "output_tokens": 3}}))
""")
        common = ["--provider", "claude", "--cwd", str(self.repo), "--compact"]
        results = [self.cli("run", *common, "--prompt", "1.5"), self.cli("resume", "local", *common, "--prompt", "2.0"),
                   self.cli("resume", "local", *common, "--prompt", "2.75")]
        self.assertEqual([row["total_cost_usd"] for row in results], [1.5, 0.5, 0.75])
        saved = [oj.load_job(row["job_id"])["attempts"][0] for row in results]
        self.assertEqual([row["cost_usd"] for row in saved], [1.5, 0.5, 0.75])
        self.assertEqual([row.get("usage_scope") for row in saved], [None, "run", "run"])
        self.assertNotIn("session_totals", results[0])
        self.assertEqual(sum(oj.job_totals(row)["cost_usd"] for row in oj.recent_jobs()), 2.75)

    def test_isolated_changes_and_resume(self) -> None:
        result = self.cli("run", "--provider", "claude", "--cwd", str(self.repo), "--model",
                          "claude-opus-5-6", "--effort", "high", "--worktree", "my-job",
                          "--wrap-json", "--prompt", "edit")
        self.assertEqual((self.repo / "app.py").read_text(), "initial")
        self.assertEqual((Path(result["cwd"]) / "app.py").read_text(), "high")
        self.assertEqual(result["dirty_files"], [" M app.py"])
        resume = self.cli("resume", "local", "--provider", "claude", "--prompt", "continue", "--dry-run")
        self.assertEqual((resume["model"], resume["effort"], resume["cwd"]),
                         ("claude-opus-5-6", "high", result["cwd"]))
        self.cli("resume", "unknown", "--provider", "claude", "--prompt", "go", "--dry-run", expected=2)

    def test_timeout_help_describes_defaults_and_scope(self) -> None:
        cases = {
            "run": ("default: no limit",),
            "dispatch": ("each worker and each check", "default: 7200", "saved setting",
                         "Use --max-job-seconds for a total dispatch time limit"),
            "parallel": ("each worker and each check", "default: no worker limit", "7200 seconds per check"),
        }
        for command, phrases in cases.items():
            with self.subTest(command=command):
                out = io.StringIO()
                with redirect_stdout(out), self.assertRaises(SystemExit) as exited:
                    oj.main([command, "--help"])
                self.assertEqual(exited.exception.code, 0)
                help_text = " ".join(out.getvalue().split())
                for phrase in phrases:
                    self.assertIn(phrase, help_text)

    def test_worker_timeout_metadata(self) -> None:
        from dashboard_data import job_details
        for flags, limit, source in ((["--timeout", "900"], 900, "cli"), ([], None, "default")):
            with self.subTest(flags=flags):
                result = self.cli("run", "--provider", "claude", "--cwd", str(self.repo),
                                  "--prompt", "edit", "--wrap-json", *flags)
                status = self.cli("status", result["job_id"])
                self.assertEqual(status["timeout_seconds"], limit)
                self.assertEqual(status["timeout_source"], source)
                self.assertEqual(job_details(status)["timeout_seconds"], limit)
                status.pop("timeout_seconds")
                status.pop("timeout_source")
                self.assertNotIn("timeout_seconds", job_details(status))

    def test_dispatch_timeout_metadata(self) -> None:
        from orchestrator_settings import parse_args
        args = ["dispatch", "--task-type", "coding", "--allow-provider", "claude", "--verify-json", '["true"]']
        with patch.object(oj.orchestrator_settings, "defaults_for", return_value={"--timeout": 300}):
            for flags, limit, source in (([], 300, "saved_setting"), (["--timeout=300"], 300, "cli"),
                                         (["--ignore-settings"], 7200, "default")):
                with self.subTest(flags=flags):
                    parsed = parse_args(oj.build_parser(), args + flags)
                    self.assertEqual(parsed.timeout, limit)
                    self.assertEqual(parsed.timeout_source, source)
        oj.orchestrator_settings.save({"--timeout": 300})
        result = self.dispatch("pass")
        record = self.cli("status", result["job_id"])
        self.assertEqual((record["timeout_seconds"], record["timeout_source"]), (300, "saved_setting"))
        workflow = self.cli("parallel", "--jobs-json", json.dumps([
            {"provider": "claude", "cwd": str(self.repo), "prompt": "edit", "timeout": 45}
        ]), "--timeout", "100")
        record = self.cli("status", workflow["jobs"][0]["job_id"])
        self.assertEqual((record["timeout_seconds"], record["timeout_source"]), (45, "jobs_spec"))

    def test_timed_out_worker_with_clean_tree_is_mid_task(self) -> None:
        for prompt in ("sleep-clean", "sleep-clean quota"):
            with self.subTest(prompt=prompt):
                result = self.cli("run", "--provider", "claude", "--cwd", str(self.repo),
                                  "--prompt", prompt, "--timeout", "1", "--wrap-json", expected=124)
                self.assertTrue(result["timed_out"])
                self.assertTrue(result["partial_work"])
                self.assertEqual(result["failure_stage"], "mid_task")
                self.assertNotEqual(result["recommended_action"], "fallback_now")
                self.assertEqual(result["dirty_files"], [])
                self.assertIsNotNone(result["handoff_file"])

    def test_preexisting_edits_and_nonresumable_limit(self) -> None:
        (self.repo / "app.py").write_text("local")
        baseline = snapshot(self.repo)
        result = self.cli("run", "--provider", "claude", "--cwd", str(self.repo),
                          "--wrap-json", "--prompt", "stop", expected=1)
        self.assertEqual(result["failure_stage"], "before_start")
        self.assertEqual(result["recommended_action"], "fallback_now")
        self.assertIsNone(result["handoff_file"])
        (self.repo / "app.py").write_text("another edit")
        self.assertIsNotNone(baseline)
        diag = oj.extract_run_diagnostics(None, provider="claude", model="claude-opus-5-6", effort="high",
                                          ok=False, cwd=self.repo, baseline=baseline, original_prompt="edit",
                                          stderr="Rate limit exceeded, try again in 15 minutes")
        self.assertEqual(diag["recommended_action"], "handoff_fallback")
        packet = json.loads(Path(diag["handoff_file"]).read_text())
        self.assertEqual(packet["git_diff"], "")
        self.assertEqual(packet["dirty_files"], [" M app.py"])
        self.assertEqual(packet["suggested_fallbacks"][0]["model"], "gpt-6.3-astra")
        handoff = self.cli("handoff", diag["handoff_file"], "--provider", "codex", "--dry-run")
        self.assertEqual((handoff["model"], handoff["effort"]), ("gpt-6.3-astra", "high"))

    def test_concurrent_cooldowns(self) -> None:
        def update(provider: str) -> None:
            oj.record_cooldown(provider, reason="limit", reset_at=None, reset_in_minutes=None)
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(update, ["claude", "codex", "gemini"] * 8))
        self.assertEqual(set(oj.load_active_cooldowns()), {"claude", "codex", "gemini"})
        oj.clear_cooldowns("codex")
        self.assertEqual(set(oj.load_active_cooldowns()), {"claude", "gemini"})

    def test_routing_capabilities_and_review(self) -> None:
        extreme = oj.route_report("scan_triage", "extreme")
        self.assertEqual(extreme["selected"]["model"], "claude-fable-5-2")
        self.assertEqual(extreme["selected"]["effort"], "high")
        with patch.object(oj, "resolve_claude_bin", side_effect=FileNotFoundError("missing")):
            self.assertEqual(oj.route_report("coding")["selected"]["provider"], "codex")
            report = oj.route_report("review", author="codex", outside=False)
            self.assertFalse(any(c["provider"] == "codex" for c in report["fallback_chain"]))
            self.assertEqual(report["selected"]["provider"], "gemini")
        with patch.object(oj, "read_codex_models_cache", return_value={
            "models": {"gpt-6.2-sol": {"supported_efforts": ["high"]}}
        }):
            self.assertEqual(oj.route_report("tests_fast")["selected"]["provider"], "claude")
            self.cli("run", "--provider", "codex", "--prompt", "test", "--dry-run", expected=2)
        self.cli("review", "--provider", "claude", "--effort", "low", "--dry-run", expected=2)
        self.cli("review", "--provider", "claude", "--author-provider", "claude", "--dry-run", expected=2)
        self.cli("review", "--provider", "claude", "--dry-run", expected=2)
        review = self.cli("review", "--provider", "claude", "--author-provider", "codex", "--dry-run")
        self.assertIn("high", review["cmd"])
        self.assertIn("--restricted", review["cmd"])
        with self.assertRaises(ValueError):
            oj.build_agy_command(agy_bin="agy", prompt="x", model="gemini-4-carbon", effort="xhigh")
        with patch.object(oj, "select_gemini_backend", return_value=("gemini-cli", "gemini")):
            self.cli("run", "--provider", "gemini", "--prompt", "test", "--dry-run", expected=2)

    def dispatch(self, code: str, prompt: str = "edit", expected: int = 0) -> dict:
        return self.cli("dispatch", "--allow-provider", "claude", "--task-type", "coding",
                        "--prompt", prompt, "--cwd", str(self.repo), "--record-metrics", "--max-attempts", "2",
                        "--verify-json", json.dumps([sys.executable, "-c", code]), expected=expected)

    def test_verification_escalates_on_test_failure_only(self) -> None:
        result = self.dispatch("from pathlib import Path; assert Path('app.py').read_text() == 'high'",
                               prompt="original-marker")
        self.assertTrue((self.repo / "resumed.txt").exists())
        self.assertEqual([a["resumed"] for a in result["attempts"]], [False, True])
        summary = metrics_report(by_task=True)[0]
        self.assertEqual(summary["cost_per_verified_attempt_usd"], 0.4)
        self.assertEqual(summary["first_pass_rate"], 0)
        self.assertEqual(summary["jobs"], 1)
        self.assertEqual(summary["cache_read_tokens"], 10)
        self.assertTrue(result["verified"])
        self.assertEqual([a["effort"] for a in result["attempts"]], ["medium", "high"])
        self.assertEqual(sum(m["verified"] for m in metrics_report()), 1)
        records = list((self.cache / "metrics").glob("*.json"))
        self.assertNotIn("prompt", records[0].read_text())
        self.assertEqual(len(self.dispatch("raise SystemExit(2)", expected=1)["attempts"]), 1)
        blocked = self.dispatch("raise AssertionError()", prompt="stop", expected=1)
        self.assertIsNone(blocked["verification"])
        self.assertEqual(len(blocked["attempts"]), 1)

    def test_dispatch_skip_check_has_one_unverified_attempt(self) -> None:
        args = ["dispatch", "--allow-provider", "claude", "--task-type", "coding",
                "--prompt", "edit", "--cwd", str(self.repo), "--max-attempts", "3",
                "--verify-json", '["true"]', "--skip-check"]
        plan = self.cli(*args, "--dry-run")
        self.assertEqual(len(plan["plan"]), 1)
        self.assertTrue(plan["verification_skipped"])
        with patch.object(oj, "verify_in_tree", side_effect=AssertionError("Unexpected check")):
            result = self.cli(*args)
        self.assertEqual(result["status"], "awaiting_acceptance")
        self.assertFalse(result["verified"])
        self.assertTrue(result["verification_skipped"])
        self.assertIsNone(result["verification"])
        self.assertEqual(len(result["attempts"]), 1)
        self.assertFalse(result["attempts"][0]["verification_expected"])
        self.assertTrue(oj.load_job(result["job_id"])["verification_skipped"])
        self.cli(*args, "--baseline", expected=2)
        self.cli(*args, "--verify-json", '["false"]', expected=2)

    def test_dry_run_and_invalid_verifier(self) -> None:
        args = ["dispatch", "--allow-provider", "claude", "--task-type", "coding", "--prompt", "edit",
                "--dry-run", "--worktree", "--verify-json"]
        self.cli(*args, "[]", expected=2)
        result = self.cli(*args, '["true"]')
        self.assertEqual(len(result["plan"]), 1)
        self.assertEqual(len(self.cli(*args, '["true"]', "--max-attempts", "2")["plan"]), 2)
        self.assertFalse(self.cache.exists())

    def test_pinned_benchmark_and_provider_boundary(self) -> None:
        args = ["dispatch", "--allow-provider", "claude", "--task-type", "coding",
                "--prompt", "edit", "--dry-run", "--verify-json", '["true"]']
        self.cli(*args, "--model", "gpt-6.2-sol", expected=2)
        self.cli(*args, "--model", "claude-opus-5-6", "--effort", "max", expected=2)
        result = self.cli(*args, "--model", "claude-opus-5-6", "--effort", "high")
        self.assertEqual(result["plan"], [["claude", "claude-opus-5-6", "high"]])
        routed = self.cli(*args, "--allow-provider", "codex", "--max-attempts", "3")
        self.assertEqual(routed["plan"][-1], ["codex", "gpt-6.3-astra", "high"])

    def test_review_exhaustion_and_codex_resume(self) -> None:
        with patch.object(oj, "resolve_claude_bin", side_effect=FileNotFoundError("missing")), \
                patch.object(oj, "select_gemini_backend", side_effect=FileNotFoundError("missing")):
            self.assertIsNone(oj.route_report("review", author="codex")["selected"])
        oj.atomic_json(oj.session_file("codex", "abc"), {
            "cwd": str(self.repo), "model": "gpt-6.3-astra", "effort": "xhigh", "restricted": "yes",
        })
        result = self.cli("resume", "abc", "--provider", "codex", "--dry-run", "--prompt", "continue")
        self.assertIn('sandbox_mode="read-only"', result["cmd"])
        self.assertIn('model_reasoning_effort="xhigh"', result["cmd"])
        self.assertIn("gpt-6.3-astra", result["cmd"])

    def test_partial_worktree_handoff_and_recovery(self) -> None:
        (self.repo / "app.py").write_text("unrelated")
        result = self.cli("run", "--provider", "claude", "--cwd", str(self.repo), "--model",
                          "claude-opus-5-6", "--effort", "high", "--worktree", "interrupted",
                          "--wrap-json", "--prompt", "partial", expected=1)
        self.assertEqual(result["recommended_action"], "wait_and_resume")
        packet = json.loads(Path(result["handoff_file"]).read_text())
        self.assertEqual(packet["cwd"], result["cwd"])
        self.assertNotEqual(Path(packet["cwd"]), self.repo)
        self.assertIn("+partial", packet["git_diff"])
        self.assertNotIn("unrelated", packet["git_diff"])
        self.assertEqual((self.repo / "app.py").read_text(), "unrelated")
        handoff = self.cli("handoff", result["handoff_file"], "--provider", "codex", "--dry-run")
        self.assertEqual(handoff["cwd"], packet["cwd"])
        oj.clear_cooldowns("claude")
        resume = self.cli("resume", "job1", "--provider", "claude", "--prompt", "finish", "--wrap-json")
        self.assertEqual((Path(packet["cwd"]) / "app.py").read_text(), "high")
        self.assertEqual(resume["model"], "claude-opus-5-6")

    def test_economy_defaults_stop_after_one_real_failure(self) -> None:
        result = self.cli("dispatch", "--allow-provider", "claude", "--task-type", "coding",
                          "--prompt", "edit", "--cwd", str(self.repo), "--verify-json",
                          json.dumps([sys.executable, "-c", "raise SystemExit(1)"]), expected=1)
        self.assertEqual(len(result["attempts"]), 1)
        self.assertFalse(result["verified"])
        self.assertNotIn("stdout", result["worker"])
        self.assertEqual(result["worker"]["result"], "done")
        self.assertEqual(metrics_report()[0]["attempts"], 1)
        self.assertEqual(oj.build_parser().parse_args(["parallel"]).max_workers, 2)

    def test_metrics_are_saved_once_after_the_check(self) -> None:
        for code in (0, 1):
            verify = [sys.executable, "-c", f"raise SystemExit({code})"]
            specs = [{"prompt": "edit", "worktree": True, "verify": verify}]
            with self.subTest(code=code), patch.object(oj, "save_metrics", wraps=oj.save_metrics) as save:
                report = self.cli("parallel", "--provider", "claude", "--default-cwd", str(self.repo),
                                  "--jobs-json", json.dumps(specs), "--record-metrics", expected=code)
                job = oj.load_job(report["jobs"][0]["job_id"])
                save.assert_called_once_with("parallel", job["attempts"], job_id=job["job_id"])
                metric = self.cache / "metrics" / (job["job_id"] + ".json")
                self.assertEqual(json.loads(metric.read_text())["attempts"], job["attempts"])
                attempt, = job["attempts"]
                self.assertTrue(attempt["verification_expected"])
                self.assertTrue(attempt["worker_ok"])
                self.assertEqual(attempt["verified"], code == 0)
                self.assertEqual(attempt["check_exit"], code)
                self.assertGreater(attempt["check_seconds"], 0)
                self.assertEqual(attempt["seconds"], report["jobs"][0]["duration_sec"] + attempt["check_seconds"])

    def test_foreground_metrics_do_not_count_unverified_work_as_failed_checks(self) -> None:
        common = ["--provider", "claude", "--cwd", str(self.repo), "--compact"]
        self.cli("run", *common, "--prompt", "original-marker")
        self.cli("resume", "local", *common, "--prompt", "continue")
        self.cli("review", "--author-provider", "codex", *common)
        self.cli("run", *common, "--prompt", "skip", "--no-record-metrics")
        rows = {r["task_type"]: r for r in metrics_report()}
        self.assertEqual(set(rows), {"run", "resume", "review"})
        self.assertTrue(all(row["first_pass_rate"] is None for row in rows.values()))
        self.assertEqual(rows["resume"]["resumed"], 1)
        self.assertEqual(rows["run"]["attempts"], 1)
        self.assertEqual(rows["review"]["input_tokens"], 15)
        for record in (self.cache / "metrics").glob("*.json"):
            self.assertNotIn("original-marker", record.read_text())
            self.assertNotIn(str(self.repo), record.read_text())

    def test_extreme_effort_is_an_opt_in_retry(self) -> None:
        args = ["dispatch", "--allow-provider", "claude", "--task-type", "extreme_debug",
                "--prompt", "edit", "--dry-run", "--verify-json", '["true"]']
        self.assertEqual([item[2] for item in self.cli(*args)["plan"]], ["high"])
        plan = self.cli(*args, "--max-attempts", "2")["plan"]
        self.assertEqual([item[2] for item in plan], ["high", "xhigh"])

    def test_cross_provider_retry_gets_fresh_context(self) -> None:
        results = [
            (0, {"provider": prov, "model": model, "effort": "high", "duration_sec": 1,
                 "ok": True, "resumable": True, "session_id": "local", "cwd": str(self.repo)})
            for prov, model in [("claude", "claude-opus-5-6"), ("codex", "gpt-6.3-astra")]
        ]
        with patch.object(oj, "execute_single_run", side_effect=results) as run:
            self.cli("dispatch", "--allow-provider", "claude", "--allow-provider", "codex",
                     "--task-type", "architecture_refactor", "--max-attempts", "2",
                     "--prompt", "original-marker", "--cwd", str(self.repo),
                     "--verify-json", json.dumps([sys.executable, "-c", "raise SystemExit(1)"]), expected=1)
        second = run.call_args_list[1].kwargs
        self.assertIsNone(second["resume"])
        self.assertIn("original-marker", second["prompt"])
        self.assertIsNone(metrics_report(by_task=True)[0]["cost_usd"])

    def test_compact_route_and_full_output(self) -> None:
        route = self.cli("route", "--compact", "--task-type", "coding")
        self.assertEqual(route["selected"]["provider"], "claude")
        self.assertNotIn("fallback_chain", route)
        result = self.cli("dispatch", "--allow-provider", "claude", "--task-type", "coding",
                          "--prompt", "edit", "--full-output", "--no-record-metrics", "--cwd", str(self.repo),
                          "--verify-json", json.dumps([sys.executable, "-c", "print(42)"]))
        self.assertIn("stdout", result["worker"])
        self.assertEqual(result["verification"]["stdout"].strip(), "42")
        self.assertFalse(metrics_report())

    def test_parallel_compact_and_unknown_cost(self) -> None:
        jobs = [{"provider": "claude", "prompt": "edit", "cwd": str(self.repo), "worktree": name}
                for name in ("left", "right")]
        result = self.cli("parallel", "--compact", "--jobs-json", json.dumps(jobs))
        self.assertEqual(result["total_cost_usd"], 0.4)
        self.assertEqual(result["jobs_without_cost"], 0)
        self.assertTrue(all("stdout" not in job for job in result["jobs"]))
        self.assertEqual(metrics_report()[0]["attempts"], 2)
        entries = [(0, {"provider": "claude", "ok": True, "total_cost_usd": value, "usage": None,
                        "model": "claude-sonnet-5-6", "effort": "medium", "duration_sec": 0.1})
                   for value in (0.2, None)]
        with patch.object(oj, "execute_single_run", side_effect=entries):
            mixed = self.cli("parallel", "--jobs-json", json.dumps(jobs))
        self.assertIsNone(mixed["total_cost_usd"])
        self.assertEqual(mixed["jobs_without_cost"], 1)

    def test_invalid_provider_cost_is_unknown(self) -> None:
        for value in ("not a price", True, -1, float("inf")):
            diag = oj.extract_run_diagnostics({"total_cost_usd": value}, provider="claude",
                                              model="claude-sonnet-5-6", effort="medium", ok=True)
            self.assertIsNone(diag["total_cost_usd"])


def git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return proc.stdout


class SnapshotTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.repo = self.base / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "t@example.invalid")
        git(self.repo, "config", "user.name", "T")
        (self.repo / ".gitignore").write_text("ignored.log\n")
        (self.repo / "keep.txt").write_text("keep\n")
        (self.repo / "gone.txt").write_text("gone\n")
        self.commit_all("base")
        self.head = git(self.repo, "rev-parse", "HEAD").strip()
        self.ref = workflow_ref("a" * 32, "b" * 32)

    def commit_all(self, message: str) -> None:
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", message)

    def rejected(self, reason: str) -> None:
        with self.assertRaises(SnapshotRejected) as ctx:
            snapshot_worktree(self.repo, self.head, self.ref)
        self.assertEqual(ctx.exception.reason, reason)

    def test_snapshot_keeps_new_deleted_and_executable_files(self) -> None:
        (self.repo / "new.txt").write_text("new\n")
        (self.repo / "run.sh").write_text("#!/bin/sh\n")
        (self.repo / "run.sh").chmod(0o755)
        (self.repo / "gone.txt").unlink()
        commit = snapshot_worktree(self.repo, self.head, self.ref)
        tree = git(self.repo, "ls-tree", "-r", commit)
        self.assertIn("100644 blob", tree)
        self.assertIn("new.txt", tree)
        self.assertNotIn("gone.txt", tree)
        self.assertRegex(tree, r"100755 blob \w+\trun\.sh")
        self.assertEqual(git(self.repo, "rev-parse", self.ref).strip(), commit)

    def test_snapshot_leaves_real_index_and_head(self) -> None:
        (self.repo / "new.txt").write_text("new\n")
        (self.repo / "keep.txt").write_text("changed\n")
        git(self.repo, "add", "keep.txt")
        status = git(self.repo, "status", "--porcelain")
        snapshot_worktree(self.repo, self.head, self.ref)
        self.assertEqual(git(self.repo, "status", "--porcelain"), status)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD").strip(), self.head)

    def test_snapshot_skips_ignored_files(self) -> None:
        (self.repo / "ignored.log").write_text("noise\n")
        commit = snapshot_worktree(self.repo, self.head, self.ref)
        self.assertNotIn("ignored.log", git(self.repo, "ls-tree", "-r", commit))

    def test_snapshot_rejects_unignored_secret_file(self) -> None:
        (self.repo / ".env.example").write_text("A=\n")
        snapshot_worktree(self.repo, self.head, self.ref)
        (self.repo / ".env").write_text("A=1\n")
        self.rejected("secret_path")

    def test_secret_patterns_ignore_case(self) -> None:
        for name in (".ENV", ".Env.Example.bak", "KEY.PEM", "Key.P12", "App.KeyStore",
                     "ID_RSA", "ID_ED25519.pub", "SERVICEACCOUNT-test.JSON"):
            with self.subTest(name=name):
                self.assertTrue(_is_secret_path("dir/" + name))

    def test_secret_exceptions_ignore_case(self) -> None:
        for name in (".env.Example", ".env.AI", ".env.LOCAL", ".ENV.EXAMPLE", ".Env.Ai", ".ENV.LOCAL"):
            with self.subTest(name=name):
                self.assertFalse(_is_secret_path("dir/" + name))

    def test_snapshot_rejects_existing_conflict(self) -> None:
        git(self.repo, "checkout", "-q", "-b", "other")
        (self.repo / "keep.txt").write_text("other\n")
        self.commit_all("other")
        git(self.repo, "checkout", "-q", "-")
        (self.repo / "keep.txt").write_text("main\n")
        self.commit_all("main")
        self.head = git(self.repo, "rev-parse", "HEAD").strip()
        subprocess.run(["git", "merge", "other"], cwd=self.repo, capture_output=True, text=True)
        self.rejected("conflict")

    def test_snapshot_rejects_submodule_and_link_chain_outside(self) -> None:
        sub = self.base / "sub"
        sub.mkdir()
        git(sub, "init", "-q")
        git(sub, "config", "user.email", "t@example.invalid")
        git(sub, "config", "user.name", "T")
        (sub / "f").write_text("x\n")
        git(sub, "add", "-A")
        git(sub, "commit", "-q", "-m", "s")
        git(self.repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), "mod")
        self.rejected("submodule")
        git(self.repo, "rm", "-q", "-f", "--cached", "mod")
        shutil.rmtree(self.repo / "mod")
        (self.repo / ".gitmodules").unlink()
        git(self.repo, "rm", "-q", "-f", "--cached", "--ignore-unmatch", ".gitmodules")
        (self.repo / "hop").symlink_to(".")
        (self.repo / "link").symlink_to("hop/../outside")
        self.rejected("outside_link")

    def test_snapshot_rejects_link_through_case_variant_of_a_link(self) -> None:
        (self.repo / "hop").symlink_to(".")
        (self.repo / "link").symlink_to("HOP/../sibling")
        self.rejected("outside_link")

    def test_snapshot_rejects_absolute_link_into_producer_worktree(self) -> None:
        (self.repo / "inner").symlink_to(self.repo / "keep.txt")
        self.rejected("outside_link")

    def check_tree(self, files: dict[str, tuple[str, str]]) -> None:
        """Keep distinct Git names even if the host file system treats them as equal."""
        index = {"GIT_INDEX_FILE": str(self.base / "plumbing-index")}
        for path, (mode, content) in files.items():
            oid = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=self.repo,
                                 capture_output=True, text=True, input=content, check=True).stdout.strip()
            subprocess.run(["git", "-c", "core.precomposeunicode=false", "update-index",
                            "--add", "--cacheinfo", f"{mode},{oid},{path}"],
                           cwd=self.repo, check=True, env={**os.environ, **index})
        tree = subprocess.run(["git", "write-tree"], cwd=self.repo, capture_output=True, text=True,
                              check=True, env={**os.environ, **index}).stdout.strip()
        raw = git(self.repo, "ls-tree", "-r", "-z", "--full-tree", tree)
        entries = _tree_entries(raw)
        self.assertEqual(set(entries), set(files))
        with self.assertRaises(SnapshotRejected) as ctx:
            _reject_outside_links(self.repo, entries)
        self.assertEqual(ctx.exception.reason, "outside_link")

    def test_snapshot_rejects_link_through_decomposed_directory_name(self) -> None:
        self.check_tree({"caf\u00e9/l": ("120000", ".."), "x": ("120000", "cafe\u0301/l/..")})

    def test_snapshot_rejects_unicode_normalization_collision(self) -> None:
        self.check_tree({"caf\u00e9": ("100644", "a"), "cafe\u0301": ("100644", "b")})

    def test_snapshot_rejects_link_name_collision_that_hides_unsafe_link(self) -> None:
        self.check_tree({"HOP": ("120000", "../outside"), "hop": ("120000", ".")})

    def test_snapshot_rejects_directory_name_collision(self) -> None:
        self.check_tree({"A/leak": ("120000", "../../outside"), "a": ("120000", ".")})

    def test_snapshot_rejects_plain_file_case_collision(self) -> None:
        self.check_tree({"README": ("100644", "a\n"), "readme": ("100644", "b\n")})

    def test_snapshot_accepts_relative_link_inside(self) -> None:
        (self.repo / "d").mkdir()
        (self.repo / "d" / "in").symlink_to("../keep.txt")
        (self.repo / "link").symlink_to("d/in")
        snapshot_worktree(self.repo, self.head, self.ref)

    def commit_submodule(self) -> None:
        sub = self.base / "sub"
        sub.mkdir()
        git(sub, "init", "-q")
        git(sub, "config", "user.email", "t@example.invalid")
        git(sub, "config", "user.name", "T")
        (sub / "f").write_text("x\n")
        git(sub, "add", "-A")
        git(sub, "commit", "-q", "-m", "s")
        git(self.repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), "mod")
        self.commit_all("submodule")
        self.head = git(self.repo, "rev-parse", "HEAD").strip()

    def test_snapshot_rejects_deleted_submodule(self) -> None:
        self.commit_submodule()
        git(self.repo, "rm", "-q", "-f", "mod")
        self.rejected("submodule")

    def test_snapshot_rejects_submodule_replaced_by_file(self) -> None:
        self.commit_submodule()
        git(self.repo, "rm", "-q", "-f", "mod")
        (self.repo / "mod").write_text("plain\n")
        self.rejected("submodule")

    def test_snapshot_accepts_file_names_that_look_like_diff_records(self) -> None:
        (self.repo / ":note").write_text("a\n")
        (self.repo / ":note 160000").write_text("b\n")
        commit = snapshot_worktree(self.repo, self.head, self.ref)
        tree = git(self.repo, "ls-tree", "-r", "--name-only", commit)
        self.assertIn(":note 160000", tree)

    def test_snapshot_rejects_secret_removed_from_index_and_ignored(self) -> None:
        (self.repo / ".env").write_text("dummy=1\n")
        self.commit_all("tracked secret")
        self.head = git(self.repo, "rev-parse", "HEAD").strip()
        git(self.repo, "rm", "-q", "--cached", ".env")
        with (self.repo / ".gitignore").open("a") as handle:
            handle.write(".env\n")
        (self.repo / ".env").write_text("dummy=changed-after-commit\n")
        oid = subprocess.run(["git", "hash-object", "--stdin"], cwd=self.repo, capture_output=True,
                             text=True, input="dummy=changed-after-commit\n", check=True).stdout.strip()
        self.rejected("secret_path")
        stored = subprocess.run(["git", "cat-file", "-e", oid], cwd=self.repo, capture_output=True)
        self.assertNotEqual(stored.returncode, 0, "secret content must not reach the object store")

    def test_snapshot_rejects_unchanged_link_outside(self) -> None:
        (self.repo / "abs").symlink_to(self.base)
        self.commit_all("link")
        self.head = git(self.repo, "rev-parse", "HEAD").strip()
        self.rejected("outside_link")

    def test_snapshot_rejects_moved_head(self) -> None:
        (self.repo / "keep.txt").write_text("more\n")
        self.commit_all("moved")
        self.rejected("head_moved")

    def test_snapshot_parent_is_input_commit(self) -> None:
        (self.repo / "new.txt").write_text("new\n")
        commit = snapshot_worktree(self.repo, self.head, self.ref)
        self.assertEqual(git(self.repo, "rev-parse", f"{commit}^").strip(), self.head)
        self.assertEqual(git(self.repo, "log", "-1", "--format=%an <%ae>|%cn <%ce>", commit).strip(),
                         "Relay workflow <relay@localhost>|Relay workflow <relay@localhost>")

    def test_workflow_ref_rejects_unsafe_ids(self) -> None:
        for bad in ("a..b", "a.lock", "A" * 32, "a" * 31):
            with self.assertRaises(ValueError):
                workflow_ref(bad, "b" * 32)
            with self.assertRaises(ValueError):
                workflow_ref("a" * 32, bad)
        self.assertEqual(self.ref, f"refs/relay/workflows/{'a' * 32}/{'b' * 32}")

    def test_delete_workflow_refs_keeps_other_workflows(self) -> None:
        other = workflow_ref("c" * 32, "d" * 32)
        git(self.repo, "update-ref", self.ref, self.head)
        git(self.repo, "update-ref", other, self.head)
        delete_workflow_refs(self.repo, "a" * 32)
        refs = git(self.repo, "for-each-ref", "--format=%(refname)", "refs/relay/").split()
        self.assertEqual(refs, [other])

    def test_delete_workflow_refs_ignores_unicode_line_separators(self) -> None:
        git(self.repo, "update-ref", "refs/heads/main-keep", self.head)
        tricky = f"refs/relay/workflows/{'a' * 32}/x\u2028refs/heads/main-keep"
        git(self.repo, "update-ref", tricky, self.head)
        delete_workflow_refs(self.repo, "a" * 32)
        self.assertEqual(git(self.repo, "rev-parse", "refs/heads/main-keep").strip(), self.head)
        self.assertEqual(git(self.repo, "for-each-ref", "refs/relay/").strip(), "")


class WorkerStdinTests(unittest.TestCase):
    def test_worker_gets_no_stdin_from_the_runner(self):
        # A worker such as `codex exec` reads stdin when it is not a TTY. An open
        # pipe from the parent then blocks the worker until the timeout.
        import job_state
        read_fd, write_fd = os.pipe()
        saved = os.dup(0)
        try:
            os.dup2(read_fd, 0)
            result = job_state.run_process(
                [sys.executable, "-c", "import sys; sys.stdout.write(repr(sys.stdin.read()))"],
                Path.cwd(), None, 10, None)
        finally:
            os.dup2(saved, 0)
            for fd in (saved, read_fd, write_fd):
                os.close(fd)
        self.assertEqual(result["stdout"], "''")
        self.assertFalse(result.get("timed_out"))
