"""Usage report, cost rules, quota history, open decisions and the dashboard requests that show them."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
import io
import json
import os
from pathlib import Path
import tempfile
from threading import Event, Thread
from typing import Any
import unittest
from unittest.mock import patch

from attention import RECOVER_DAYS, attention_by_job
from costs import MODEL_CATALOG, cache_savings, cost_estimate
import dashboard
from job_state import Job
import orchestrator_job as oj
import orchestrator_settings
from provider_quota import ProviderQuota, QuotaWindow
import quota_history
from session_usage import run_usage, with_run_usage
from quota_history import (check_due, check_lock, history_path, last_check, latest_quota, mark_checked, pace,
                           read_history, record_quota)
from usage_stats import compact_usage, forecast, job_totals, project_root, quota_checks, usage_report
from verification import require_check_command
from worker_output import parse_agy_json

NOW = datetime(2026, 5, 20, 12, tzinfo=timezone.utc)
ids = iter(f"{number:032x}" for number in range(1, 1_000_000))


def attempt(**fields: Any) -> dict[str, Any]:
    return {"provider": "claude", "model": "claude-sonnet-5-6", "effort": "medium", "cost_usd": 1.0,
            "input_tokens": 1000, "cache_read_tokens": 800, "output_tokens": 100, "seconds": 60,
            "verification_expected": True, "verified": True, **fields}


def job(*attempts: Any, days_ago: float = 0, **fields: Any) -> dict[str, Any]:
    at = (NOW - timedelta(days=days_ago)).isoformat()
    last = attempts[-1] if attempts and attempts[-1] else {}
    return {"job_id": next(ids), "task": "coding", "status": "completed", "started_at": at, "updated_at": at,
            "provider": last.get("provider"), "model": last.get("model"), "cwd": "/none/repo",
            "attempts": list(attempts), **fields}


class CacheTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        env = patch.dict(os.environ, {"AGY_ORCHESTRATOR_CACHE_DIR": str(self.base / "cache"), "CODEX_HOME": str(self.base / "codex"),
                                      "CLAUDE_CONFIG_DIR": str(self.base / "claude")})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(oj.WORKER_ENV_FLAG, None)


class CachedInputCostTests(unittest.TestCase):
    ASTRA = {"provider": "codex", "model": "gpt-6.3-astra", "cost_usd": None,
             "input_tokens": 1_000_000, "cache_read_tokens": 900_000, "output_tokens": 10_000}

    def test_cached_input_uses_its_own_rate(self) -> None:
        estimate = cost_estimate(self.ASTRA)
        self.assertAlmostEqual(estimate["estimated_cost_usd"], .1 * 8 + .9 * .4 + .01 * 40)
        self.assertEqual(estimate["estimate_rates"], {"input_per_1m": 8.0, "output_per_1m": 40.0, "cached_input_per_1m": .4})
        self.assertAlmostEqual(cache_savings(self.ASTRA) or 0, .9 * 7.6)

    def test_cached_count_cannot_exceed_the_input(self) -> None:
        estimate = cost_estimate({**self.ASTRA, "cache_read_tokens": 5_000_000})
        self.assertAlmostEqual(estimate["estimated_cost_usd"], .4 + .4)

    def test_model_without_a_cached_rate_uses_the_input_rate(self) -> None:
        row = {**self.ASTRA, "provider": "claude", "model": "claude-sonnet-5-6"}
        rates = MODEL_CATALOG["claude-sonnet-5-6"]
        self.assertNotIn("cached_input_per_1m", rates)
        self.assertAlmostEqual(cost_estimate(row)["estimated_cost_usd"], rates["input_per_1m"] + .01 * rates["output_per_1m"])
        self.assertIsNone(cache_savings(row))

    def test_older_estimate_gets_the_discount_but_keeps_its_prices(self) -> None:
        old = {**self.ASTRA, "estimated_cost_usd": 8.4, "estimate_rates": {"input_per_1m": 8.0, "output_per_1m": 40.0}}
        self.assertAlmostEqual(cost_estimate(old)["estimated_cost_usd"], .8 + .36 + .4)
        # The catalog price changed after this estimate, so its discount does not belong to the old price.
        other = {**old, "estimated_cost_usd": 5.2, "estimate_rates": {"input_per_1m": 5.0, "output_per_1m": 20.0}}
        self.assertEqual(cost_estimate(other)["estimated_cost_usd"], 5.2)
        new = {**old, **cost_estimate(self.ASTRA)}
        self.assertEqual(cost_estimate(new), cost_estimate(self.ASTRA))
        self.assertIsNone(cost_estimate({**old, "estimated_cost_usd": None})["estimated_cost_usd"])

    def test_agy_input_count_excludes_the_cached_part(self) -> None:
        parsed = parse_agy_json(json.dumps({"status": "SUCCESS", "response": "ok", "usage": {
            "input_tokens": 1000, "output_tokens": 50, "cache_read_tokens": 9000}}))
        self.assertEqual(parsed["usage"]["total_input_tokens"], 10_000)


class SessionUsageTests(unittest.TestCase):
    """A CLI counts from the start of the session, so each run must get only its own part (ADR-0048)."""

    def costs(self, *jobs: dict[str, Any]) -> list[float | None]:
        rows = with_run_usage(list(jobs))
        return [job_totals(row)["cost_usd"] for row in rows]

    def test_resumed_claude_runs_share_one_running_cost(self) -> None:
        runs = [job(attempt(cost_usd=cost, resumed=index > 0), days_ago=3 - index, session_id="s")
                for index, cost in enumerate((6.5, 11.75, 15.0))]
        self.assertEqual(self.costs(*reversed(runs)), [3.25, 5.25, 6.5])
        # Claude counts the tokens for each run, so they stay.
        self.assertEqual({row["attempts"][0]["input_tokens"] for row in with_run_usage(runs)}, {1000})
        self.assertEqual(runs[2]["attempts"][0]["cost_usd"], 15.0)

    def test_resumed_codex_and_gemini_runs_share_running_token_counts(self) -> None:
        for provider, model in (("codex", "gpt-6.3-astra"), ("gemini", "gemini-4-neon")):
            with self.subTest(provider=provider):
                def run(scale: int, provider: str = provider, model: str = model, **fields: Any) -> dict[str, Any]:
                    row = attempt(provider=provider, model=model, cost_usd=None, input_tokens=1000 * scale,
                                  cache_read_tokens=900 * scale, output_tokens=10 * scale, thinking_tokens=scale, **fields)
                    return {**row, **cost_estimate(row)}
                first, second = with_run_usage([job(run(1), days_ago=1, session_id="s"),
                                                job(run(4, resumed=True), session_id="s")])
                self.assertEqual([second["attempts"][0][key] for key in ("input_tokens", "cache_read_tokens", "output_tokens",
                                                                        "thinking_tokens")], [3000, 2700, 30, 3])
                self.assertAlmostEqual(job_totals(second)["cost_usd"], 3 * job_totals(first)["cost_usd"])

    def test_retries_in_one_job_and_other_sessions(self) -> None:
        retried = job(attempt(cost_usd=2.0), attempt(cost_usd=3.0, resumed=True), session_id="a")
        other = job(attempt(cost_usd=4.0), session_id="b")
        fresh = job(attempt(cost_usd=1.0), attempt(cost_usd=2.0, resumed=False), days_ago=1, session_id="c")
        self.assertEqual(self.costs(retried, other, fresh), [3.0, 4.0, 3.0])

    def test_new_records_stay_and_help_to_correct_an_old_one(self) -> None:
        jobs = [job(attempt(cost_usd=2.0), days_ago=2, session_id="s"),
                job(attempt(cost_usd=1.0, resumed=True, usage_scope="run"), days_ago=1, session_id="s"),
                job(attempt(cost_usd=3.5, resumed=True), session_id="s")]
        self.assertEqual(self.costs(*jobs), [2.0, 1.0, 0.5])

    def test_missing_earlier_run_makes_the_cost_unknown(self) -> None:
        self.assertEqual(self.costs(job(attempt(cost_usd=9.0, resumed=True), session_id="s")), [None])

    def test_lower_total_starts_a_new_count(self) -> None:
        self.assertEqual(run_usage("claude", None, 0.5, {"cost_usd": 2.0}), (None, 0.5, {"cost_usd": 0.5}))

    def test_run_without_a_count_keeps_the_session_totals(self) -> None:
        before = {"input_tokens": 100, "output_tokens": 10}
        self.assertEqual(run_usage("codex", None, None, before), (None, None, before))
        usage, _, totals = run_usage("codex", {"input_tokens": 150, "output_tokens": 30}, None, before)
        self.assertEqual((usage, totals), ({"input_tokens": 50, "output_tokens": 20},
                                           {"input_tokens": 150, "output_tokens": 30}))


class UsageReportTests(CacheTestCase):
    def report(self, jobs: list[dict[str, Any]], **options: Any) -> dict[str, Any]:
        return usage_report(jobs, now=NOW, **options)

    def test_totals_name_unknown_costs_and_split_estimates(self) -> None:
        estimated = attempt(provider="codex", model="gpt-6.2-sol", cost_usd=None, input_tokens=1_000_000,
                            cache_read_tokens=0, output_tokens=100_000)
        report = self.report([job(attempt()), job(estimated), job(attempt(cost_usd=None, input_tokens=None, output_tokens=None))])
        totals = report["totals"]
        self.assertAlmostEqual(totals["cost_usd"], 4.0)
        self.assertAlmostEqual(totals["reported_cost_usd"], 1.0)
        self.assertAlmostEqual(totals["estimated_cost_usd"], 3.0)
        self.assertEqual(totals["unknown_cost_attempts"], 1)
        self.assertEqual(totals["fresh_input_tokens"], 1_000_200)
        self.assertEqual(sum(row["unknown_cost_attempts"] for row in report["outcomes"]), 1)

    def test_every_view_adds_up_to_the_totals(self) -> None:
        jobs = [job(attempt(cost_usd=index), days_ago=index, task=f"task_{index % 2}") for index in range(5)]
        jobs.append(job(attempt(verified=False), attempt(provider="codex", model="gpt-6.2-sol", cost_usd=2.0)))
        report = self.report(jobs)
        total = report["totals"]["cost_usd"]
        self.assertAlmostEqual(total, 13)
        for name, rows in report["groups"].items():
            self.assertAlmostEqual(sum(row["cost_usd"] for row in rows), total, msg=name)
        self.assertAlmostEqual(sum(point["cost_usd"] for point in report["series"]["points"]), total)
        self.assertAlmostEqual(sum(cell["cost_usd"] for cell in report["matrix"]), total)
        self.assertEqual(sum(cell["jobs"] for cell in report["hours"]), len(jobs))
        # The second model did not get the first try, so its success is not a first pass.
        sol = next(row for row in report["groups"]["model"] if row["key"] == "gpt-6.2-sol")
        self.assertEqual((sol["checked"], sol["verified"], sol["first_pass"]), (1, 1, 0))

    def test_range_compares_with_the_period_before(self) -> None:
        report = self.report([job(attempt()), job(attempt(cost_usd=3.0), days_ago=8), job(attempt(), days_ago=30)], days=7)
        self.assertEqual((report["totals"]["jobs"], report["previous"]["cost_usd"]), (1, 3.0))
        self.assertEqual(len(report["series"]["points"]), 7)
        self.assertEqual(self.report([job(attempt(), days_ago=200)], days=None)["series"]["bucket"], "week")
        for days in (0, -1, True, 4000):
            with self.subTest(days=days), self.assertRaises(ValueError):
                self.report([], days=days)

    def test_filters(self) -> None:
        jobs = [job(attempt(), attempt(provider="codex", model="gpt-6.2-sol", cost_usd=5.0)),
                job(attempt(), task="review", host_provider="gemini"), job(attempt(), role="planner")]
        self.assertEqual(self.report(jobs, filters={"provider": "codex"})["totals"]["cost_usd"], 5.0)
        self.assertEqual(self.report(jobs, filters={"host": "none"})["totals"]["jobs"], 2)
        self.assertEqual(self.report(jobs, filters={"task": "planner"})["totals"]["jobs"], 1)
        self.assertEqual(self.report(jobs, filters={"task": "review"})["options"]["task"], ["coding", "planner", "review"])
        with self.assertRaises(ValueError):
            self.report(jobs, filters={"prompt": "x"})

    def test_private_and_reused_records(self) -> None:
        report = self.report([job(attempt(), record_metrics=False),
                              job(attempt(), record_metrics=False, timeout_source="diagnosis"),
                              job(attempt(), reused_from_job="a" * 32)])
        self.assertEqual(report["excluded_jobs"], 1)
        self.assertEqual((report["totals"]["jobs"], report["totals"]["cost_usd"]), (2, 1.0))

    def test_damaged_values_do_not_stop_the_report(self) -> None:
        bad = attempt(cost_usd="1", input_tokens=-5, cache_read_tokens="x", output_tokens=True, seconds=None, model=None)
        report = self.report([job(bad, None), job(attempt(), task=None, cwd=None, stop_reason=["x"], workflow_id=4, depends_on=3)])
        self.assertEqual(report["totals"]["unknown_cost_attempts"], 1)
        json.dumps(report, allow_nan=False)

    def test_report_holds_no_private_text(self) -> None:
        private = "fixture-private-text"
        report = self.report([job(attempt(), session_id=private, saved_text=private, changed_files=[private], error=private)])
        self.assertNotIn(private, json.dumps(report))

    def test_worktree_counts_for_its_repository(self) -> None:
        repo, tree = self.base / "repo", self.base / "tree"
        (repo / ".git" / "worktrees" / "tree").mkdir(parents=True)
        (tree / "src").mkdir(parents=True)
        (tree / ".git").write_text(f"gitdir: {repo}/.git/worktrees/tree\n")
        self.assertEqual(project_root(str(tree / "src")), str(repo))
        self.assertEqual(project_root("/none/folder"), "/none/folder")

    def test_job_totals(self) -> None:
        self.assertEqual(job_totals(job(attempt(), attempt(cost_usd=.5))), {"cost_usd": 1.5, "tokens": 2200, "seconds": 120})
        self.assertIsNone(job_totals(job(attempt(), attempt(cost_usd=None, output_tokens=None)))["cost_usd"])
        self.assertEqual(job_totals({"attempts": "damaged"}), {"cost_usd": None, "tokens": 0, "seconds": 0})

    def test_compact_report_is_small(self) -> None:
        report = self.report([job(attempt()) for _ in range(30)])
        small = compact_usage(report)
        self.assertEqual(small["totals"], report["totals"])
        self.assertLess(len(json.dumps(small)), len(json.dumps(report)) / 3)


class InsightTests(CacheTestCase):
    def tips(self, jobs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        return {tip["id"]: tip for tip in usage_report(jobs, now=NOW)["insights"]}

    def test_cheaper_model_needs_enough_equal_results(self) -> None:
        def group(model: str, cost: float, passed: int, count: int = 6) -> list[dict[str, Any]]:
            return [job(attempt(model=model, cost_usd=cost, verified=index < passed), days_ago=count - index)
                    for index in range(count)]

        key = "cheaper_model:coding:claude-opus-5-6"
        dear = group("claude-opus-5-6", 2.0, 6)
        tip = self.tips(dear + group("claude-sonnet-5-6", .5, 6))[key]
        self.assertEqual((tip["level"], tip["amount_usd"], len(tip["job_ids"])), ("save", 9.0, 6))
        self.assertNotIn(key, self.tips(dear + group("claude-sonnet-5-6", .5, 4)))
        self.assertNotIn(key, self.tips(dear + group("claude-sonnet-5-6", .5, 4, count=4)))
        self.assertNotIn(key, self.tips(dear + group("claude-sonnet-5-6", 1.8, 6)))

    def test_no_advice_about_a_model_that_the_user_already_left(self) -> None:
        old = [job(attempt(model="claude-sonnet-5-5", cost_usd=2.0), days_ago=9) for _ in range(6)]
        new = [job(attempt(cost_usd=.5)) for _ in range(6)]
        self.assertEqual(self.tips(old + new), {})

    def test_losses_and_unchecked_spend(self) -> None:
        tips = self.tips([job(attempt(cost_usd=2.0, verification_expected=False), status="failed", stop_reason="blocked"),
                          *(job(attempt(verification_expected=False), status="awaiting_acceptance") for _ in range(5))])
        self.assertEqual(tips["stopped_jobs"]["amount_usd"], 2.0)
        self.assertIn("blocked", tips["stopped_jobs"]["detail"])
        self.assertEqual(tips["unchecked_spend"]["amount_usd"], 7.0)
        self.assertEqual(len(tips["waiting_reviews"]["job_ids"]), 5)
        reviews = [job(attempt(verification_expected=False), task="review") for _ in range(9)]
        self.assertEqual(self.tips(reviews), {})


class ForecastTests(CacheTestCase):
    def test_forecast_prefers_the_same_task_and_admits_a_small_sample(self) -> None:
        plan = [("claude", "claude-sonnet-5-6", "medium"), ("codex", "gpt-6.2-sol", "medium")]
        jobs = [job(attempt(cost_usd=cost)) for cost in (1.0, 2.0, 9.0)] + [job(attempt(cost_usd=50.0), task="review")]
        first, second = forecast(jobs, "coding", plan)
        self.assertEqual((first["basis"], first["jobs"], first["median_cost_usd"], first["p90_cost_usd"]), ("task", 3, 2.0, 9.0))
        self.assertEqual((second["basis"], second["jobs"]), (None, 0))
        self.assertNotIn("median_cost_usd", second)
        self.assertEqual(forecast(jobs, "tests_fast", plan)[0]["basis"], "model")


class AttentionTests(unittest.TestCase):
    def test_order_and_kinds(self) -> None:
        workflow = {"workflow_id": "w"}
        step = job(status="awaiting_step_approval", step_id="b", **workflow,
                   approval={"requested_at": NOW.isoformat(), "timeout_minutes": 30})
        later = [job(status="planned", step_id="c", depends_on=["b"], **workflow),
                 job(status="planned", step_id="d", depends_on=["c"], **workflow)]
        review, failed = job(attempt(), status="awaiting_acceptance"), job(attempt(), status="failed", days_ago=1)
        recent = job(attempt(), status="timed_out")
        quiet = [job(attempt(), status="failed", days_ago=RECOVER_DAYS + 1), job(attempt()), job(status="skipped"),
                 job(status="cancelled"), job(status="failed", timeout_source="diagnosis")]
        found = attention_by_job([review, failed, *quiet, *later, step, recent], NOW)
        self.assertEqual(sorted(found, key=lambda key: found[key]["order"]),
                         [row["job_id"] for row in (step, recent, failed, review)])
        self.assertEqual(found[step["job_id"]]["waiting_steps"], ["c", "d"])
        self.assertEqual(found[step["job_id"]]["expires_at"], (NOW + timedelta(minutes=30)).isoformat())

    def test_a_follow_up_closes_the_decision(self) -> None:
        for field in ("parent_job", "parent_job_id"):
            failed = job(attempt(), status="failed")
            follow = job(attempt(), **{field: failed["job_id"]})
            self.assertEqual(attention_by_job([failed, follow], NOW), {})
        failed = job(attempt(), status="failed")
        review = job(attempt(), parent_job=failed["job_id"], timeout_source="diagnosis")
        self.assertIn(failed["job_id"], attention_by_job([failed, review], NOW))


class QuotaHistoryTests(CacheTestCase):
    def quota(self, left: float, reset: datetime | None = None) -> ProviderQuota:
        return ProviderQuota((QuotaWindow("5-hour window", left, reset),))

    def test_readings_round_trip_and_stay_bounded(self) -> None:
        record_quota("codex", ProviderQuota(), now=NOW)
        record_quota("claude", self.quota(5), now=NOW)
        self.assertEqual(read_history("codex"), [])
        self.assertEqual(read_history("claude")[0]["windows"][0]["remaining_percent"], 5)
        with patch.multiple(quota_history, MAX_READINGS=5, KEEP_READINGS=3):
            for index in range(7):
                record_quota("codex", self.quota(90 - index), now=NOW + timedelta(minutes=index))
        history = read_history("codex")
        self.assertLessEqual(len(history), 5)
        self.assertEqual(history[-1]["windows"][0]["remaining_percent"], 84)
        with history_path("codex").open("a") as handle:
            handle.write('{"at": "2026-05-20T12:0')
        self.assertEqual(len(read_history("codex")), len(history))

    def test_repeated_balances_keep_the_first_and_the_last_reading(self) -> None:
        for index, left in enumerate((80, 80, 80, 80, 70, 80)):
            record_quota("codex", self.quota(left), now=NOW + timedelta(minutes=3 * index))
        found = [(datetime.fromisoformat(row["at"]) - NOW, row["windows"][0]["remaining_percent"])
                 for row in read_history("codex")]
        self.assertEqual(found, [(timedelta(minutes=minutes), left)
                                 for minutes, left in ((0, 80), (9, 80), (12, 70), (15, 80))])

    def test_old_codex_readings_continue_under_the_new_names(self) -> None:
        old = ("300-minute window", "10080-minute window", "60-minute window", "spend limit")
        record_quota("codex", ProviderQuota(tuple(QuotaWindow(name, 50, None) for name in old)), now=NOW)
        self.assertEqual([window["name"] for window in read_history("codex")[0]["windows"]],
                         ["5-hour window", "weekly window", "60-minute window", "spend limit"])

    def test_a_failed_save_only_warns(self) -> None:
        folder = self.base / "cache"
        folder.mkdir()
        (folder / "quota").write_text("not a folder")
        errors = io.StringIO()
        with redirect_stderr(errors):
            record_quota("codex", self.quota(50), now=NOW)
        self.assertIn("cannot save the quota reading", errors.getvalue())

    def test_pace(self) -> None:
        def window(left: float, hours: float) -> dict[str, Any]:
            return {"name": "5-hour window", "remaining_percent": left, "resets_at": (NOW + timedelta(hours=hours)).isoformat()}

        fast = pace(window(40, 4), NOW)
        self.assertEqual((fast["used_percent"], fast["elapsed_percent"]), (60, 20))
        self.assertEqual(datetime.fromisoformat(fast["runs_out_at"]), NOW + timedelta(minutes=40))
        self.assertIsNone(pace(window(90, 2.5), NOW)["runs_out_at"])
        self.assertIsNone(pace(window(80, 4.9), NOW)["runs_out_at"], "Too early to give a rate.")
        self.assertIsNone(pace({"name": "spend limit", "remaining_percent": 10, "resets_at": None}, NOW)["elapsed_percent"])

    def test_a_window_that_reset_has_no_balance(self) -> None:
        record_quota("codex", self.quota(3, NOW + timedelta(hours=1)), now=NOW)
        for later, outdated in ((0, False), (2, True)):
            latest = latest_quota("codex", NOW + timedelta(hours=later))
            assert latest is not None
            self.assertEqual(latest["windows"][0]["outdated"], outdated)

    def test_quota_command_reports_each_provider(self) -> None:
        with patch.object(oj, "resolve_claude_bin", return_value="claude"), \
                patch.object(oj, "resolve_codex_bin", return_value="codex"), \
                patch.object(oj, "select_gemini_backend", side_effect=FileNotFoundError("agy is not installed.")), \
                patch.object(oj, "read_provider_quota", return_value=self.quota(70)), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(oj.main(["quota"]), 0)
        report = json.loads(output.getvalue())
        self.assertEqual([(entry["provider"], entry["windows"][0]["remaining_percent"]) for entry in report["quota"]],
                         [("claude", 70), ("codex", 70)])
        self.assertEqual(report["problems"], {"gemini": "agy is not installed."})


class QuotaCheckTests(CacheTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.reads: list[str] = []

        def read(provider: str, *_args: Any, **_options: Any) -> ProviderQuota:
            self.reads.append(provider)
            return ProviderQuota((QuotaWindow("5-hour window", 70, None),))

        for name, value in (("resolve_claude_bin", "claude"), ("resolve_codex_bin", "codex"),
                            ("select_gemini_backend", ("agy", "agy"))):
            patcher = patch.object(oj, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(oj, "read_provider_quota", side_effect=read)
        patcher.start()
        self.addCleanup(patcher.stop)

    def quota(self, *argv: str) -> tuple[int, dict[str, Any], str]:
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            code = oj.main(["quota", *argv])
        return code, json.loads(output.getvalue() or "{}"), errors.getvalue()

    def test_a_check_is_due_after_the_interval(self) -> None:
        self.assertTrue(check_due(3, NOW), "No check ran before.")
        mark_checked(NOW)
        self.assertEqual(last_check(), NOW)
        for seconds, minutes, due in ((0, 3, False), (179, 3, False), (180, 3, True), (180, 5, False), (9999, 0, False),
                                      (-60, 3, True)):
            with self.subTest(seconds=seconds, minutes=minutes):
                self.assertEqual(check_due(minutes, NOW + timedelta(seconds=seconds)), due)
        (self.base / "cache" / "quota" / "checked.json").write_text("{")
        self.assertTrue(check_due(3, NOW), "A damaged file must not stop the checks.")

    def test_regular_checks_share_one_schedule(self) -> None:
        self.assertEqual(self.quota("--if-due")[:2], (0, {"checked": True, "problems": {}}))
        self.assertEqual(self.reads, ["claude", "codex", "gemini"])
        self.assertFalse(self.quota("--if-due")[1]["checked"])
        mark_checked(datetime.now(timezone.utc) - timedelta(minutes=4))
        self.assertFalse(self.quota("--if-due", "--interval=5")[1]["checked"])
        with check_lock(blocking=False):
            self.assertFalse(self.quota("--if-due")[1]["checked"], "Another process checks now.")
        self.assertEqual(len(self.reads), 3)
        self.assertTrue(self.quota("--if-due")[1]["checked"])
        self.assertEqual(self.quota()[0], 0)
        self.assertEqual(len(self.reads), 9, "The user can always check now.")
        self.assertFalse(self.quota("--if-due")[1]["checked"], "A check by the user also counts for the schedule.")

    def test_zero_minutes_turns_regular_checks_off(self) -> None:
        self.assertEqual(quota_checks(), {"minutes": 3, "checked_at": None})
        orchestrator_settings.save({"--max-workers": 4})
        self.assertEqual(self.quota("--save-interval=0")[:2], (0, {"quota_check_minutes": 0}))
        self.assertEqual(orchestrator_settings.load(), {"--max-workers": 4, "--quota-check-minutes": 0})
        self.assertFalse(self.quota("--if-due")[1]["checked"])
        self.assertEqual(self.reads, [])
        self.assertEqual(usage_report([], now=NOW)["quota_checks"]["minutes"], 0)

    def test_invalid_intervals_change_nothing(self) -> None:
        for argv in (["--save-interval=-1"], ["--save-interval=1441"], ["--interval=5"], ["--if-due", "--save-interval=5"]):
            with self.subTest(argv=argv):
                self.assertEqual(self.quota(*argv)[0], 2)
        self.assertEqual((self.reads, orchestrator_settings.load()), ([], {}))
        orchestrator_settings.save({})
        (self.base / "cache" / "settings.json").write_text("{")
        self.assertIsNone(quota_checks()["minutes"])

    def test_dashboard_timer_continues_after_a_problem_and_stops(self) -> None:
        stop, calls = Event(), []

        def check() -> None:
            calls.append(1)
            if len(calls) == 4:
                stop.set()
            if len(calls) < 3:
                raise ValueError("Local settings are invalid.")

        errors = io.StringIO()
        with patch.object(dashboard, "QUOTA_TIMER_SECONDS", 0.001), redirect_stderr(errors):
            timer = Thread(target=dashboard.quota_timer, args=(stop, check), daemon=True)
            timer.start()
            timer.join(5)
        self.assertFalse(timer.is_alive())
        self.assertEqual(len(calls), 4)
        self.assertEqual(errors.getvalue().count("Local settings are invalid."), 1)


class CheckCommandTests(CacheTestCase):
    def test_a_missing_program_stops_before_the_worker(self) -> None:
        with self.assertRaisesRegex(ValueError, "not on PATH. No worker started"):
            require_check_command(["relay-no-such-program"], self.base, field="--verify-json")
        # A worker can create this script.
        require_check_command(["./check.sh"], self.base, field="--verify-json")

    def test_a_missing_manifest_warns(self) -> None:
        def warning(*argv: str) -> str:
            errors = io.StringIO()
            with patch("verification.shutil.which", return_value="/bin/true"), redirect_stderr(errors):
                require_check_command(list(argv), self.base / "app", field="verify of a")
            return errors.getvalue()

        self.assertIn("has no package.json", warning("npm", "test"))
        self.assertEqual(warning("npm", "--prefix", "web", "test"), "")
        self.assertEqual(warning("python3", "-m", "unittest"), "")
        (self.base / "package.json").write_text("{}")
        self.assertEqual(warning("npm", "test"), "")

    def test_dispatch_stops_and_leaves_no_job(self) -> None:
        errors = io.StringIO()
        with redirect_stderr(errors), redirect_stdout(io.StringIO()):
            code = oj.main(["dispatch", "--task-type", "coding", "--allow-provider", "claude", "--prompt", "x",
                            "--cwd", str(self.base), "--verify-json", '["relay-no-such-program"]'])
        self.assertEqual(code, 2)
        self.assertIn("not on PATH", errors.getvalue())
        self.assertFalse((self.base / "cache" / "jobs").exists())


class UsageRequestTests(CacheTestCase):
    def test_usage_query_accepts_only_known_values(self) -> None:
        self.assertEqual(dashboard.usage_query("/api/usage"), {"days": 30, "filters": {}})
        self.assertEqual(dashboard.usage_query("/api/usage?days=all&project=%2Fa%20b"),
                         {"days": None, "filters": {"project": "/a b"}})
        for path in ("/api/usage/", "/api/usage?days=0", "/api/usage?days=9999", "/api/usage?days=7&days=8", "/api/usage?x=1",
                     "/api/usage?task=%00", "/api/usage?task", "//api/usage", "http://x/api/usage",
                     "/api/usage?task=" + "a" * 5000):
            with self.subTest(path=path[:40]):
                self.assertIsNone(dashboard.usage_query(path))

    def test_live_server_reports_usage_and_checks_quota(self) -> None:
        saved = Job(task="coding", cwd="/none/repo")
        saved.update("awaiting_acceptance", attempts=[attempt()])
        calls: list[int] = []

        def refresh() -> dict[str, Any]:
            calls.append(1)
            return {"quota": [], "problems": {}}

        with dashboard.live_server(5, dict, None, refresh) as server:
            serving = Thread(target=server.serve_forever)
            serving.start()
            try:
                origin = f"http://127.0.0.1:{server.server_port}"

                def send(method: str, path: str, body: str | None = None, **headers: str) -> tuple[int, str]:
                    connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                    try:
                        connection.request(method, path, body, headers)
                        response = connection.getresponse()
                        return response.status, response.read().decode()
                    finally:
                        connection.close()

                page = send("GET", "/")[1]
                self.assertIn("const RelayUsage", page)
                self.assertNotIn("__USAGE_", page)
                status, body = send("GET", "/api/usage?days=7")
                self.assertEqual((status, json.loads(body)["totals"]["cost_usd"]), (200, 1.0))
                self.assertEqual(send("GET", "/api/usage?days=x")[0], 404)
                self.assertEqual(send("GET", "/api/usage", **{"Sec-Fetch-Site": "cross-site"})[0], 403)
                history = json.loads(send("GET", "/api/dashboard")[1])["history"]
                self.assertEqual(history[0]["attention"]["kind"], "review")
                token = page.split('name="dashboard-token" content="')[1].split('"')[0]
                headers = {"Origin": origin, "Content-Type": "application/json", "X-Dashboard-Token": token}
                self.assertEqual(send("POST", "/api/quota", "{}", **{**headers, "X-Dashboard-Token": "x"})[0], 403)
                self.assertEqual(calls, [])
                self.assertEqual(send("POST", "/api/quota", "{}", **headers)[0], 200)
                self.assertEqual(calls, [1])
                self.assertEqual(send("POST", "/api/quota-interval", '{"minutes": 10}',
                                      **{**headers, "X-Dashboard-Token": "x"})[0], 403)
                for body in ("{}", '{"minutes": "5"}', '{"minutes": true}', '{"minutes": 1441}'):
                    self.assertEqual(send("POST", "/api/quota-interval", body, **headers)[0], 400)
                self.assertEqual(json.loads(send("GET", "/api/usage")[1])["quota_checks"]["minutes"], 3)
                self.assertEqual(send("POST", "/api/quota-interval", '{"minutes": 10}', **headers)[0], 200)
                self.assertEqual(json.loads(send("GET", "/api/usage")[1])["quota_checks"]["minutes"], 10)
                self.assertEqual(calls, [1], "A new interval does not start a check.")
            finally:
                server.shutdown()
                serving.join()


if __name__ == "__main__":
    unittest.main()
