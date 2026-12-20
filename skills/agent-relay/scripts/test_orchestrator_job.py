#!/usr/bin/env python3
"""Unit tests for orchestrator_job.py."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import orchestrator_job as oj  # noqa: E402
from workflow_results import PRODUCER_INSTRUCTION, RESULT_SCHEMA  # noqa: E402
from workflow import base_chain, gate_mode, has_worktree_label, schedule, ungated_steps  # noqa: E402


class EffortAndCommandTests(unittest.TestCase):
    def test_provider_help_names_gemini_cli_backend(self) -> None:
        from dashboard_commands import CommandPanel, FormParser
        result = subprocess.run([sys.executable, str(SCRIPT_DIR / "orchestrator_job.py"), "run", "--help"],
                                check=True, capture_output=True, text=True)
        help_text = " ".join(result.stdout.split())
        self.assertIn("claude, codex, or gemini", help_text)
        self.assertIn("Outside Antigravity, Gemini uses agy.", help_text)
        panel = CommandPanel(oj.build_parser(FormParser))
        run = next(command for command in panel.catalogue() if command["name"] == "run")
        field = next(field for field in run["fields"] if field["name"] == "--provider")
        self.assertIn("claude, codex, or gemini", field["help"])
        self.assertIn("Outside Antigravity, Gemini uses agy.", field["help"])

    def test_low_effort_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            oj.validate_effort("low")
        with self.assertRaises(ValueError):
            oj.build_claude_command(
                claude_bin="/usr/bin/claude",
                mode="print",
                prompt="hi",
                effort="low",
            )
        with self.assertRaises(ValueError):
            oj.build_codex_command(
                codex_bin="/usr/bin/codex",
                prompt="hi",
                effort="low",
            )

    def test_claude_lean_defaults(self) -> None:
        cmd = oj.build_claude_command(
            claude_bin="/usr/bin/claude",
            mode="print",
            prompt="Fix tests",
            model="claude-sonnet-5-5",
            effort="medium",
            output_format="json",
            lean=True,
        )
        self.assertIn("--model", cmd)
        self.assertIn("claude-sonnet-5-5", cmd)
        self.assertIn("--effort", cmd)
        self.assertIn("medium", cmd)
        self.assertIn("--strict-mcp-config", cmd)
        self.assertIn("--disable-slash-commands", cmd)
        self.assertIn("--setting-sources", cmd)
        self.assertIn("project,local", cmd)
        self.assertIn("--exclude-dynamic-system-prompt-sections", cmd)

    def test_codex_lean_defaults_and_effort_override(self) -> None:
        cmd = oj.build_codex_command(
            codex_bin="/usr/bin/codex",
            prompt="Fix tests",
            model="gpt-6.2-sol",
            effort="medium",
            cwd=Path("/tmp"),
            lean=True,
        )
        self.assertEqual(cmd[:2], ["/usr/bin/codex", "exec"])
        self.assertIn("-m", cmd)
        self.assertIn("gpt-6.2-sol", cmd)
        self.assertIn('model_reasoning_effort="medium"', cmd)
        self.assertIn("--ignore-user-config", cmd)
        self.assertIn("--disable", cmd)
        self.assertIn("plugins", cmd)
        self.assertIn("apps", cmd)
        self.assertIn("--approve-for-me", cmd)
        self.assertIn("--json", cmd)

    def test_codex_full_context_and_restricted(self) -> None:
        cmd = oj.build_codex_command(
            codex_bin="/usr/bin/codex",
            prompt="Audit code",
            model="gpt-6.3-astra",
            effort="high",
            lean=False,
            restricted=True,
        )
        self.assertNotIn("--ignore-user-config", cmd)
        self.assertNotIn("--approve-for-me", cmd)
        self.assertIn("-s", cmd)
        self.assertIn("read-only", cmd)
        self.assertIn('approval_policy="never"', cmd)
        self.assertIn('model_reasoning_effort="high"', cmd)

    def test_codex_resume_omits_exec_only_flags(self) -> None:
        cmd = oj.build_codex_command(
            codex_bin="/usr/bin/codex",
            prompt="Continue",
            model="gpt-6.2-sol",
            effort="high",
            cwd=Path("/tmp"),
            resume="01a27445-0508-7a91-bfb4-83aec416b533",
            lean=True,
        )
        self.assertEqual(cmd[:3], ["/usr/bin/codex", "exec", "resume"])
        self.assertNotIn("-C", cmd)
        self.assertNotIn("-s", cmd)
        self.assertNotIn("--approve-for-me", cmd)
        self.assertIn('approvals_reviewer="auto_review"', cmd)
        self.assertIn('model_reasoning_effort="high"', cmd)
        self.assertEqual(cmd[-2:], ["01a27445-0508-7a91-bfb4-83aec416b533", "Continue"])


class CodexJsonlAndDiagnosticsTests(unittest.TestCase):
    def test_parse_codex_jsonl_ignores_nonfatal_skill_budget_warning(self) -> None:
        sample = "\n".join(
            [
                '{"type":"thread.started","thread_id":"01a27445-0508-7a91-bfb4-83aec416b533"}',
                '{"type":"turn.started"}',
                '{"type":"item.completed","item":{"id":"item_0","type":"error","message":"Exceeded skills context budget. All skill descriptions were removed."}}',
                '{"type":"item.completed","item":{"id":"item_1","type":"agent_message","text":"OK","phase":"final_answer"}}',
                '{"type":"turn.completed","usage":{"input_tokens":19167,"cached_input_tokens":9472,"cache_write_input_tokens":0,"output_tokens":5,"reasoning_output_tokens":12}}',
            ]
        )
        parsed = oj.parse_codex_jsonl(sample)
        assert parsed is not None
        self.assertEqual(parsed["session_id"], "01a27445-0508-7a91-bfb4-83aec416b533")
        self.assertEqual(parsed["result"], "OK")
        self.assertFalse(parsed["is_error"])
        self.assertEqual(parsed["usage"]["input_tokens"], 19167)
        self.assertEqual(parsed["usage"]["cache_read_input_tokens"], 9472)
        self.assertEqual(parsed["usage"]["thinking_tokens"], 12)

        diag = oj.extract_run_diagnostics(
            parsed,
            provider="codex",
            model="gpt-6-luna",
            effort="medium",
            ok=True,
            stdout=sample,
            persist_state=False,
        )
        self.assertTrue(diag["effective_ok"])
        self.assertFalse(diag["rate_limited"])
        self.assertFalse(diag["auth_error"])

    def test_reset_time_parsing_and_30min_policy(self) -> None:
        now = datetime(2026, 12, 14, 12, 0, 0, tzinfo=timezone.utc)
        reset_at, mins = oj.parse_reset_time("Usage limit reached. Resets in 18m.", now=now)
        self.assertIsNotNone(reset_at)
        self.assertAlmostEqual(mins or 0.0, 18.0, places=1)
        self.assertEqual(
            oj.recommend_limit_action(failure_stage="mid_task", reset_in_minutes=mins),
            "wait_and_resume",
        )

        _, mins_long = oj.parse_reset_time("Try again in 1h 15m.", now=now)
        self.assertAlmostEqual(mins_long or 0.0, 75.0, places=1)
        self.assertEqual(
            oj.recommend_limit_action(failure_stage="mid_task", reset_in_minutes=mins_long),
            "handoff_fallback",
        )
        self.assertEqual(
            oj.recommend_limit_action(failure_stage="before_start", reset_in_minutes=5.0),
            "fallback_now",
        )
        self.assertEqual(
            oj.recommend_limit_action(failure_stage="mid_task", reset_in_minutes=None),
            "handoff_fallback",
        )


@mock.patch.object(oj, "read_provider_quota", new=lambda *args, **kwargs: oj.ProviderQuota())
class CooldownRoutingAndHandoffTests(unittest.TestCase):
    def test_cooldown_persistence_and_route_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"AGY_ORCHESTRATOR_CACHE_DIR": tmp}):
                now = datetime(2026, 12, 14, 12, 0, 0, tzinfo=timezone.utc)
                reset_at = (now + timedelta(minutes=20)).isoformat()
                oj.record_cooldown(
                    "claude",
                    reason="5-hour usage limit reached",
                    reset_at=reset_at,
                    reset_in_minutes=20.0,
                    now=now,
                )
                active = oj.load_active_cooldowns(now=now + timedelta(minutes=5))
                self.assertIn("claude", active)
                self.assertAlmostEqual(active["claude"]["reset_in_minutes"], 15.0, places=1)

                # Expired after 25 min
                expired = oj.load_active_cooldowns(now=now + timedelta(minutes=25))
                self.assertNotIn("claude", expired)

    @mock.patch.object(oj, "resolve_claude_bin", new=lambda: "claude")
    @mock.patch.object(oj, "resolve_codex_bin", new=lambda: "codex")
    def test_route_skips_cooled_provider_and_review_uses_opposite_family(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_cache = Path(tmp) / "models_cache.json"
            fake_cache.write_text(
                json.dumps(
                    {
                        "fetched_at": "2026-12-14T10:00:00Z",
                        "models": [
                            {"slug": "gpt-6.3-astra", "visibility": "list"},
                            {"slug": "gpt-6.2-sol", "visibility": "list"},
                            {"slug": "gpt-6-luna", "visibility": "list"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"AGY_ORCHESTRATOR_CACHE_DIR": tmp}), mock.patch.object(
                oj, "read_codex_models_cache", return_value=oj.read_codex_models_cache(fake_cache)
            ):
                # Cool down Claude -> coding should route to gpt-6.2-sol
                future = (datetime.now(timezone.utc) + timedelta(minutes=40)).isoformat()
                oj.record_cooldown("claude", reason="limit", reset_at=future, reset_in_minutes=40.0)
                buf = io.StringIO()
                with mock.patch("sys.stdout", buf):
                    rc = oj.main(["route", "--task-type", "coding"])
                self.assertEqual(rc, 0)
                report = json.loads(buf.getvalue())
                self.assertEqual(report["selected"]["model"], "gpt-6.2-sol")
                self.assertEqual(report["selected"]["effort"], "medium")

                # Clear cooldown -> review with author codex picks claude-opus-5-5
                oj.clear_cooldowns()
                buf2 = io.StringIO()
                with mock.patch("sys.stdout", buf2):
                    rc2 = oj.main(["route", "--task-type", "review", "--author-provider", "codex"])
                self.assertEqual(rc2, 0)
                report2 = json.loads(buf2.getvalue())
                self.assertEqual(report2["selected"]["model"], "claude-opus-5-5")
                self.assertEqual(report2["selected"]["effort"], "high")

    def test_mid_task_handoff_packet_and_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            cache = Path(tmp) / "cache"
            repo.mkdir()
            subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
            f = repo / "app.py"
            f.write_text("x = 1\n", encoding="utf-8")
            subprocess.run(["git", "add", "app.py"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
            # Simulate partial work left on disk when rate limit hits
            f.write_text("x = 2\n", encoding="utf-8")

            with mock.patch.dict(os.environ, {"AGY_ORCHESTRATOR_CACHE_DIR": str(cache)}):
                diag = oj.extract_run_diagnostics(
                    {"is_error": True, "session_id": "sess-123", "num_turns": 3, "error": "rate_limit_error"},
                    provider="claude",
                    model="claude-sonnet-5-5",
                    effort="medium",
                    ok=False,
                    stderr="You've hit your usage limit. Resets in 45m.",
                    cwd=repo,
                    original_prompt="Update app.py and add tests.",
                    skills=[],
                    persist_state=True,
                )
                self.assertTrue(diag["rate_limited"])
                self.assertEqual(diag["failure_stage"], "mid_task")
                self.assertTrue(diag["partial_work"])
                self.assertEqual(diag["recommended_action"], "handoff_fallback")
                self.assertIsNotNone(diag["handoff_file"])

                packet = json.loads(Path(diag["handoff_file"]).read_text(encoding="utf-8"))
                self.assertIn("app.py", "\n".join(packet["dirty_files"]))
                self.assertIn("+x = 2", packet["git_diff"])

                # Run handoff --dry-run on Codex
                buf = io.StringIO()
                with mock.patch("sys.stdout", buf), mock.patch.object(
                    oj, "resolve_codex_bin", return_value="/usr/bin/codex"
                ):
                    rc = oj.main(
                        [
                            "handoff",
                            diag["handoff_file"],
                            "--provider",
                            "codex",
                            "--model",
                            "gpt-6.2-sol",
                            "--effort",
                            "medium",
                            "--dry-run",
                        ]
                    )
                self.assertEqual(rc, 0)
                out = json.loads(buf.getvalue())
                self.assertEqual(out["provider"], "codex")
                self.assertIn("MID-TASK HANDOFF", out["cmd"][-1])
                self.assertIn("+x = 2", out["cmd"][-1])


class SharedSkillInjectionTests(unittest.TestCase):
    def test_skill_discovery_and_compatibility_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "skills"
            portable = root / "investigate"
            portable.mkdir(parents=True)
            (portable / "SKILL.md").write_text(
                "---\nname: investigate\ndescription: Systematic root-cause debugging.\n---\nAlways reproduce first.",
                encoding="utf-8",
            )
            claude_only = root / "claude-settings-audit"
            claude_only.mkdir(parents=True)
            (claude_only / "SKILL.md").write_text(
                "---\nname: claude-settings-audit\ndescription: Audit ~/.claude/settings.json.\n---\nInspect settings.",
                encoding="utf-8",
            )
            # Broken symlink must not crash discovery
            os.symlink(root / "nonexistent-target", root / "broken-skill")

            with mock.patch.dict(os.environ, {"AGY_ORCHESTRATOR_SKILL_ROOTS": str(root)}):
                skills = oj.discover_skills()
                names = {s["name"]: s["compatibility"] for s in skills}
                self.assertEqual(names["investigate"], "all")
                self.assertEqual(names["claude-settings-audit"], "claude-only")

                block, attached, warnings = oj.resolve_skills_for_injection(
                    ["investigate"], provider="codex"
                )
                self.assertIn("Always reproduce first.", block)
                self.assertEqual(len(attached), 1)
                self.assertEqual(warnings, [])

                with self.assertRaises(ValueError):
                    oj.resolve_skills_for_injection(["claude-settings-audit"], provider="codex")

                block2, _, warnings2 = oj.resolve_skills_for_injection(
                    ["claude-settings-audit"], provider="codex", allow_claude_only=True
                )
                self.assertIn("Inspect settings.", block2)
                self.assertEqual(len(warnings2), 1)


class ParallelPerProviderCircuitBreakerTests(unittest.TestCase):
    def test_claude_rate_limit_does_not_abort_codex_jobs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            calls: list[tuple[str, str]] = []

            def fake_execute_single_run(**kwargs: object) -> tuple[int, dict[str, object]]:
                prov = str(kwargs["provider"])
                prompt = str(kwargs["prompt"])
                calls.append((prov, prompt))
                if prov == "claude":
                    return 1, {
                        "ok": False,
                        "provider": "claude",
                        "model": "claude-sonnet-5-5",
                        "effort": "medium",
                        "returncode": 1,
                        "timed_out": False,
                        "duration_sec": 0.1,
                        "cwd": tmp,
                        "session_id": None,
                        "resumable": False,
                        "blocked": False,
                        "permission_denials": [],
                        "budget_exceeded": False,
                        "rate_limited": True,
                        "rate_limit_reason": "5-hour usage limit reached",
                        "auth_error": False,
                        "auth_error_reason": None,
                        "failure_stage": "before_start",
                        "partial_work": False,
                        "usage": None,
                    }
                return 0, {
                    "ok": True,
                    "provider": "codex",
                    "model": "gpt-6.2-sol",
                    "effort": "medium",
                    "returncode": 0,
                    "timed_out": False,
                    "duration_sec": 0.1,
                    "cwd": tmp,
                    "session_id": "thread-1",
                    "resumable": True,
                    "blocked": False,
                    "permission_denials": [],
                    "budget_exceeded": False,
                    "rate_limited": False,
                    "rate_limit_reason": None,
                    "auth_error": False,
                    "auth_error_reason": None,
                    "failure_stage": None,
                    "partial_work": False,
                    "usage": {
                        "input_tokens": 100,
                        "cache_creation_input_tokens": 0,
                        "cache_read_input_tokens": 50,
                        "total_input_tokens": 100,
                        "output_tokens": 20,
                        "thinking_tokens": 5,
                    },
                }

            jobs = [
                {"name": "c1", "provider": "claude", "cwd": tmp, "prompt": "c1"},
                {"name": "c2", "provider": "claude", "cwd": tmp, "prompt": "c2"},
                {"name": "x1", "provider": "codex", "cwd": tmp, "prompt": "x1"},
            ]
            buf = io.StringIO()
            with mock.patch.object(oj, "execute_single_run", side_effect=fake_execute_single_run), \
                    mock.patch("sys.stdout", buf), \
                    mock.patch.dict(os.environ, {"AGY_ORCHESTRATOR_CACHE_DIR": str(Path(tmp) / "cache")}):
                rc = oj.main(["parallel", "--max-workers", "1", "--jobs-json", json.dumps(jobs)])
                summary = json.loads(buf.getvalue())
                skipped = oj.load_job(summary["jobs"][1]["job_id"])
                self.assertEqual(skipped["stop_reason"], "provider_stopped")
            self.assertEqual(rc, 1)
            self.assertTrue(summary["by_provider"]["claude"]["circuit_broken"])
            self.assertEqual(summary["by_provider"]["claude"]["skipped"], 1)
            self.assertFalse(summary["by_provider"]["codex"]["circuit_broken"])
            self.assertEqual(summary["by_provider"]["codex"]["succeeded"], 1)
            self.assertEqual(len(calls), 2)  # c1 ran, c2 skipped, x1 ran


@mock.patch.object(oj, "read_provider_quota", new=lambda *args, **kwargs: oj.ProviderQuota())
@mock.patch.object(oj, "read_codex_models_cache", new=lambda: {"exists": False})
@mock.patch.object(oj, "resolve_claude_bin", new=lambda: "claude")
@mock.patch.object(oj, "resolve_codex_bin", new=lambda: "codex")
@mock.patch.object(oj, "select_gemini_backend", new=lambda *args, **kwargs: ("agy", "agy"))
class ProducerCommandTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name) / "work"
        self.work.mkdir()
        self.cache = Path(tmp.name) / "cache"
        env = mock.patch.dict(os.environ, {"AGY_ORCHESTRATOR_CACHE_DIR": str(self.cache),
                                           "AGY_ORCHESTRATOR_HOST_PROVIDER": "",
                                           oj.WORKER_ENV_FLAG: ""})
        env.start()
        self.addCleanup(env.stop)

    def run_producer(self, provider: str, **options: object) -> tuple[int, dict[str, object]]:
        return oj.execute_single_run(
            provider=provider, cwd=self.work, prompt="Plan the API.", model=None, effort="medium",
            skills=[], allow_claude_only_skill=False, lean=True, include_default_guardrails=False,
            result_schema=True, **options)

    def test_producer_command_has_schema_flag(self) -> None:
        for provider in ("claude", "codex", "gemini"):
            with self.subTest(provider=provider):
                seen: dict[str, object] = {}

                def fake_subprocess(cmd: list[str], cwd: Path, **kwargs: object) -> dict[str, object]:
                    seen["cmd"] = cmd
                    if "--output-schema" in cmd:
                        path = Path(cmd[cmd.index("--output-schema") + 1])
                        seen["path"] = path
                        seen["mode"] = path.stat().st_mode & 0o777
                        seen["schema"] = json.loads(path.read_text(encoding="utf-8"))
                    return {"ok": False, "returncode": 1, "timed_out": False, "cancelled": False,
                            "duration_sec": 0.1, "cwd": str(cwd), "stdout": "", "stderr": "boom"}

                with mock.patch.object(oj, "execute_subprocess", side_effect=fake_subprocess):
                    self.run_producer(provider)
                cmd = seen["cmd"]
                assert isinstance(cmd, list)
                self.assertTrue(any(arg.endswith("\n\n" + PRODUCER_INSTRUCTION) for arg in cmd))
                if provider == "codex":
                    path = seen["path"]
                    assert isinstance(path, Path)
                    self.assertEqual(path.parent, self.cache.resolve() / "tmp")
                    self.assertEqual(seen["mode"], 0o600)
                    self.assertEqual(seen["schema"], RESULT_SCHEMA)
                    self.assertFalse(path.exists())
                else:
                    self.assertEqual(json.loads(cmd[cmd.index("--json-schema") + 1]), RESULT_SCHEMA)
                if provider != "codex":
                    self.assertEqual(cmd[cmd.index("--output-format") + 1], "json")

    def test_codex_schema_file_is_deleted_when_the_worker_raises(self) -> None:
        with mock.patch.object(oj, "execute_subprocess", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.run_producer("codex")
        self.assertEqual(list((self.cache / "tmp").iterdir()), [])

    def test_dry_run_writes_no_schema_file(self) -> None:
        _, preview = self.run_producer("codex", dry_run=True)
        cmd = preview["cmd"]
        assert isinstance(cmd, list)
        self.assertEqual(cmd[cmd.index("--output-schema") + 1], "<result-schema-file>")
        self.assertFalse((self.cache / "tmp").exists())

    def test_producer_rejects_its_own_schema_or_output_format(self) -> None:
        for option in ({"json_schema": "{}"}, {"output_schema": "x.json"}, {"output_format": "text"}):
            with self.subTest(option=option), self.assertRaises(ValueError):
                self.run_producer("claude", dry_run=True, **option)


class OutsideAntigravityGeminiAndGuardTests(unittest.TestCase):
    def test_agy_model_slug_mapping_and_command(self) -> None:
        self.assertEqual(oj.resolve_agy_model_slug("gemini-4-neon", "medium"), "gemini-4-neon-medium")
        self.assertEqual(oj.resolve_agy_model_slug("gemini-4-neon", "max"), "gemini-4-neon-xhigh")
        self.assertEqual(oj.resolve_agy_model_slug("gemini-4-carbon", "xhigh"), "gemini-4-carbon-high")
        self.assertEqual(oj.resolve_agy_model_slug("gemini-4-hydrogen", "high"), "gemini-4-hydrogen-high")

        cmd = oj.build_agy_command(
            agy_bin="/usr/local/bin/agy",
            prompt="Check auth",
            model="gemini-4-neon",
            effort="high",
            lean=True,
        )
        self.assertEqual(cmd[:5], ["/usr/local/bin/agy", "--model", "gemini-4-neon-high", "--output-format", "json"])
        self.assertIn("--disable-slash-commands", cmd)
        self.assertEqual(cmd[-2:], ["-p", "Check auth"])

        with self.assertRaises(ValueError):
            oj.build_agy_command(agy_bin="/usr/local/bin/agy", prompt="hi", effort="low")

    def test_parse_agy_json_normalizes_conversation_and_usage(self) -> None:
        sample = json.dumps(
            {
                "conversation_id": "e8165671-f990-4a38-9249-bc010135c1d4",
                "status": "SUCCESS",
                "response": "OK\n",
                "num_turns": 1,
                "usage": {
                    "input_tokens": 35216,
                    "output_tokens": 25,
                    "thinking_tokens": 23,
                    "cache_read_tokens": 1000,
                },
            }
        )
        parsed = oj.parse_agy_json(sample)
        assert parsed is not None
        self.assertEqual(parsed["session_id"], "e8165671-f990-4a38-9249-bc010135c1d4")
        self.assertEqual(parsed["result"], "OK\n")
        self.assertFalse(parsed["is_error"])
        self.assertEqual(parsed["usage"]["cache_read_input_tokens"], 1000)
        self.assertEqual(parsed["usage"]["thinking_tokens"], 23)

    def test_select_gemini_backend_auto_and_api_key_guard(self) -> None:
        with mock.patch.object(oj, "resolve_agy_bin", return_value="/usr/local/bin/agy"), mock.patch.object(
            oj, "resolve_gemini_bin", return_value="/usr/local/bin/gemini"
        ):
            # Default: agy when not cooled down
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("GEMINI_API_KEY", None)
                os.environ.pop("GOOGLE_API_KEY", None)
                backend, path = oj.select_gemini_backend("auto", cooldowns={})
                self.assertEqual((backend, path), ("agy", "/usr/local/bin/agy"))

                # Explicit gemini-cli without API key must raise
                with self.assertRaises(RuntimeError):
                    oj.select_gemini_backend("gemini-cli", cooldowns={})

            # When agy is cooled down AND GEMINI_API_KEY is set -> auto switches to gemini-cli
            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test-placeholder"}):
                backend2, path2 = oj.select_gemini_backend(
                    "auto", cooldowns={"gemini": {"provider": "gemini"}}
                )
                self.assertEqual((backend2, path2), ("gemini-cli", "/usr/local/bin/gemini"))

    def test_recursion_guard_blocks_nested_worker_by_default(self) -> None:
        with mock.patch.dict(os.environ, {oj.WORKER_ENV_FLAG: "1"}):
            with self.assertRaises(RuntimeError):
                oj.enforce_not_nested_worker(allow_nested=False)
            # Explicit override allowed
            oj.enforce_not_nested_worker(allow_nested=True)

    @mock.patch.object(oj, "read_provider_quota", new=lambda *args, **kwargs: oj.ProviderQuota())
    @mock.patch.object(oj, "resolve_claude_bin", new=lambda: "claude")
    def test_route_outside_antigravity_skips_cooled_gemini_without_api_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"AGY_ORCHESTRATOR_CACHE_DIR": tmp}, clear=False), mock.patch.object(
                oj, "resolve_agy_bin", return_value="/usr/local/bin/agy"
            ), mock.patch.object(oj, "has_gemini_api_key_auth", return_value=False):
                # Without cooldown -> selects gemini-4-neon via agy CLI
                buf = io.StringIO()
                with mock.patch("sys.stdout", buf):
                    rc = oj.main(["route", "--outside-antigravity", "--task-type", "ui_prototype"])
                self.assertEqual(rc, 0)
                rep = json.loads(buf.getvalue())
                self.assertEqual(rep["environment"], "outside_antigravity")
                self.assertEqual(rep["selected"]["model"], "gemini-4-neon")
                self.assertEqual(rep["selected"]["execution"], "cli")
                self.assertEqual(rep["selected"]["gemini_backend"], "agy")

                # With Gemini/Antigravity on cooldown and no GEMINI_API_KEY -> falls back to claude-sonnet-5-5
                future = (datetime.now(timezone.utc) + timedelta(minutes=60)).isoformat()
                oj.record_cooldown("gemini", reason="Antigravity quota 0", reset_at=future, reset_in_minutes=60.0)
                buf2 = io.StringIO()
                with mock.patch("sys.stdout", buf2):
                    rc2 = oj.main(["route", "--outside-antigravity", "--task-type", "ui_prototype"])
                self.assertEqual(rc2, 0)
                rep2 = json.loads(buf2.getvalue())
                self.assertEqual(rep2["selected"]["model"], "claude-sonnet-5-5")


class DispatchTimeoutDefaultTests(unittest.TestCase):
    # A plan of several tasks needs more than the old 15 minutes for one attempt.
    def test_dispatch_attempt_gets_two_hours_by_default(self) -> None:
        for command in ("dispatch", "plan"):
            args = oj.build_parser().parse_args([command, "--task-type", "coding", "--allow-provider", "claude",
                                                 "--verify-json", '["true"]', "--prompt", "x"])
            self.assertEqual(args.timeout, 7200, command)

    def test_dashboard_shows_the_default_and_accepts_a_change(self) -> None:
        import orchestrator_settings
        field = next(item for item in orchestrator_settings.view()["fields"] if item["name"] == "--timeout")
        self.assertEqual(field["default_label"], "7200 (2 hours)")
        self.assertEqual(orchestrator_settings.validate({"--timeout": 10800}), {"--timeout": 10800})
        with self.assertRaises(ValueError):
            orchestrator_settings.validate({"--timeout": 0})



class WorkflowGateTests(unittest.TestCase):
    GRAPH = {"a": [], "b": ["a"], "c": ["a", "b"], "d": []}

    def test_ungated_steps_lists_editing_steps_with_dependents(self):
        self.assertEqual(ungated_steps(self.GRAPH, {"a", "b", "d"}, set()),
                         [{"id": "a", "dependents": ["b", "c"]}, {"id": "b", "dependents": ["c"]}])

    def test_verified_and_leaf_and_read_only_steps_are_not_listed(self):
        self.assertEqual(ungated_steps(self.GRAPH, {"a", "d"}, {"a"}), [])
        self.assertEqual(ungated_steps(self.GRAPH, set(), set()), [])

    def test_worktree_label_rule(self):
        for value, expected in ((True, True), ("x", True), ("  ", False), ("", False),
                                (False, False), (None, False), (1, False)):
            self.assertIs(has_worktree_label(value), expected, value)

    def test_gate_mode_precedence(self):
        cases = [((None, None, None), (False, "default")), ((None, None, True), (True, "settings")),
                 ((None, False, True), (False, "jobs_file")), ((False, True, True), (False, "flag")),
                 ((True, None, False), (True, "flag")), ((None, True, None), (True, "jobs_file"))]
        for args, expected in cases:
            self.assertEqual(gate_mode(*args), expected, args)

    def test_base_chain_lists_earlier_steps_root_first(self):
        bases = {"b": "a", "c": "b", "e": "d"}
        for key, expected in (("c", ["a", "b"]), ("b", ["a"]), ("a", []), ("e", ["d"]), ("x", [])):
            self.assertEqual(base_chain(bases, key), expected, key)

    def test_cancelled_base_source_cancels_its_consumer(self):
        skipped = []

        def on_skip(plan, reason, blocked_by):
            skipped.append((reason, blocked_by))
            return {"ok": False, "stop_reason": reason}

        def run(plan, results):
            return {"ok": False, "stop_reason": "cancelled", "verified": False}

        schedule([{"index": 0}, {"index": 1, "base_from": "a"}], {"a": [], "b": ["a"]}, 1, run, on_skip,
                 {"a": [], "b": []})
        self.assertEqual(skipped, [("prerequisite_cancelled", ["a"])])


if __name__ == "__main__":
    unittest.main()
