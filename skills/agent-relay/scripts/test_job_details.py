"""Saved prompts and answers, work traces and handoff packets in the dashboard (ADR-0022)."""
from __future__ import annotations

from http.client import HTTPConnection
import json
import os
from pathlib import Path
import sys
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

import dashboard
import dashboard_data
from host_session import host_chat_key, host_session_id, without_host_session
from job_state import Job
import job_text
from job_text import load_job_text, save_job_text, text_path
from job_trace import read_trace
import orchestrator_job as oj
import orchestrator_settings
from runtime_state import atomic_json
import test_execution
import test_workflows

CLAUDE_SESSION = "11111111-2222-4333-8444-555555555555"
GEMINI_SESSION = "22222222-3333-4444-8555-666666666666"
CODEX_SESSION = "01a283af-1bf1-76b2-92fb-8430afb1d261"


def write_lines(path: Path, records: list[object], tail: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(record) + "\n" for record in records) + tail, encoding="utf-8")


def claude_transcript(home: Path) -> None:
    write_lines(home / "projects" / "-repo" / f"{CLAUDE_SESSION}.jsonl", [
        {"type": "user", "message": {"role": "user", "content": "the task"}},
        {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "", "signature": "x"}]}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "I will run the tests."}]}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "pytest", "timeout": 5}},
            {"type": "tool_use", "id": "t2", "name": "Read", "input": {"file_path": "/repo/app.py"}}]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": "1 failed", "is_error": True},
            {"type": "tool_result", "tool_use_id": "t2", "content": [{"type": "text", "text": "print(1)"}]}]}},
        {"type": "assistant", "isSidechain": True, "message": {"content": [{"type": "text", "text": "subagent"}]}},
    ], tail='{"type": "assistant", "mess')


def gemini_transcript(home: Path, folder: str = "antigravity-cli") -> None:
    logs = home / ".gemini" / folder / "brain" / GEMINI_SESSION / ".system_generated" / "logs"
    header = "Created At: 2026-12-24T10:00:00Z\nCompleted At: 2026-12-24T10:00:01Z\n"
    write_lines(logs / "transcript.jsonl", [
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "status": "DONE", "content": "user text"},
        {"type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE", "thinking": "secret reasoning",
         "content": "I will look.", "tool_calls": [
             {"name": "run_command", "args": {"CommandLine": "\"rg -n \\\"x\\\"\"", "WaitMsBeforeAsync": "1"}},
             {"name": "read_file", "args": {"Path": "/repo/app.py"}}]},
        {"type": "GENERIC", "source": "MODEL", "status": "DONE", "exit_code": 1, "content": header + "no match"},
        {"type": "GENERIC", "source": "MODEL", "status": "DONE", "content": header + "print(1)"},
    ])


def codex_transcript(home: Path) -> None:
    write_lines(home / "sessions" / "2026" / "12" / "17" / f"rollout-2026-12-17T12-07-01-{CODEX_SESSION}.jsonl", [
        {"type": "session_meta", "payload": {"id": CODEX_SESSION}},
        {"type": "response_item", "payload": {"type": "message", "role": "user",
                                              "content": [{"type": "input_text", "text": "the task"}]}},
        {"type": "response_item", "payload": {"type": "reasoning", "summary": [], "encrypted_content": "x"}},
        {"type": "response_item", "payload": {"type": "message", "role": "assistant",
                                              "content": [{"type": "output_text", "text": "Reading files."}]}},
        {"type": "response_item", "payload": {"type": "custom_tool_call", "call_id": "c1", "name": "exec",
                                              "input": "cat app.py"}},
        {"type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": "c1",
                                              "output": [{"type": "input_text", "text": "print(1)"}]}},
        {"type": "response_item", "payload": {"type": "function_call", "call_id": "c2", "name": "shell",
                                              "arguments": "{\"cmd\": \"ls\"}"}},
        {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c2", "output": "app.py"}},
    ])


class SavedTextStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"AGY_ORCHESTRATOR_CACHE_DIR": tmp.name})
        env.start()
        self.addCleanup(env.stop)

    def test_parts_merge_and_long_text_is_cut(self) -> None:
        key = "a" * 32
        self.assertIsNone(load_job_text(key))
        save_job_text(key, prompt="p" * (job_text.TEXT_LIMIT + 5))
        save_job_text(key, answer={"status": "done"}, attempt=2)
        save_job_text(key, answer=None, attempt=3)
        saved = load_job_text(key)
        self.assertEqual(len(saved["prompt"]), job_text.TEXT_LIMIT)
        self.assertTrue(saved["prompt_truncated"])
        self.assertEqual(json.loads(saved["answer"]), {"status": "done"})
        self.assertFalse(saved["answer_truncated"])
        self.assertEqual(saved["answer_attempt"], 2)

    def test_invalid_key_and_file_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            text_path("../" + "a" * 29)
        path = text_path("b" * 32)
        path.parent.mkdir(parents=True)
        path.write_text("[]", encoding="utf-8")
        with self.assertRaises(ValueError):
            load_job_text("b" * 32)
        self.assertEqual(dashboard_data.saved_text("b" * 32),
                         {"error": "The saved prompt and answer could not be read."})


class SavedTextRunnerTests(test_execution.ExecutionFixture):
    def run_job(self, *flags: str) -> str:
        report = self.cli("run", "--provider", "claude", "--cwd", str(self.repo), "--compact",
                          "--prompt", "fixture-task-prompt", *flags)
        return report["job_id"]

    def test_run_saves_prompt_and_answer_outside_the_job_record(self) -> None:
        key = self.run_job()
        saved = load_job_text(key)
        self.assertEqual(saved["prompt"], "fixture-task-prompt")
        self.assertEqual(saved["answer"], "done")
        self.assertEqual(saved["answer_attempt"], 1)
        record = oj.load_job(key)
        self.assertTrue(record["record_job_text"])
        self.assertNotIn("fixture-task-prompt", json.dumps(record))
        self.assertNotIn("fixture-task-prompt", json.dumps(self.cli("jobs")))
        detail = dashboard_data.job_details(record)
        self.assertEqual(detail["saved_text"]["prompt"], "fixture-task-prompt")

    def test_planner_role_reaches_the_record_and_the_job_list(self) -> None:
        planner = self.run_job("--restricted", "--role", "planner")
        plain = self.run_job()
        record = oj.load_job(planner)
        self.assertEqual((record["task"], record["role"]), ("run", "planner"))
        self.assertNotIn("role", oj.load_job(plain))
        self.assertEqual(dashboard_data.job_details(record)["role"], "planner")
        history = {row["id"]: row for row in dashboard.snapshot(10, {}, live=True)["history"]}
        self.assertEqual(history[planner]["role"], "planner")
        self.assertNotIn("role", history[plain])

    def test_failure_review_verdict_reaches_the_details(self) -> None:
        record = oj.load_job(self.run_job())
        self.assertNotIn("failure_review", dashboard_data.job_details(record))
        record["diagnosis"] = {"status": "completed", "verdict": "test", "model": "gpt-6.2-sol", "provider": 5,
                               "usage": {"cost_usd": 1}, "cause": "private-cause"}
        self.assertEqual(dashboard_data.job_details(record)["failure_review"],
                         {"status": "completed", "verdict": "test", "model": "gpt-6.2-sol"})
        for damaged in ("code", ["code"], {"verdict": "code"}, {"status": 1}):
            record["diagnosis"] = damaged
            self.assertNotIn("failure_review", dashboard_data.job_details(record))

    def test_background_resume_rejects_a_role(self) -> None:
        self.cli("resume", "11111111-1111-4111-8111-111111111111", "--provider", "claude", "--bg",
                 "--role", "planner", "--prompt", "x", expected=2)

    def test_flag_and_saved_setting_turn_saving_off(self) -> None:
        key = self.run_job("--no-record-job-text")
        self.assertFalse(text_path(key).exists())
        self.assertFalse(oj.load_job(key)["record_job_text"])
        orchestrator_settings.save({"--record-job-text": "off"})
        self.assertFalse(orchestrator_settings.saved_record_job_text())
        key = self.run_job()
        self.assertFalse(text_path(key).exists())
        self.assertTrue(text_path(self.run_job("--record-job-text")).exists())

    def test_dispatch_retry_keeps_the_task_prompt(self) -> None:
        args = test_workflows.WorkflowTests.dispatch(self, "raise SystemExit(1)")
        report = self.cli("dispatch", *args, "--max-attempts", "2", expected=1)
        saved = load_job_text(report["job_id"])
        self.assertEqual(saved["prompt"], "fixture")
        self.assertEqual(saved["answer_attempt"], 2)

    def test_producer_answer_is_withheld(self) -> None:
        marker = "private-answer-5c1d"
        result = dict(test_execution.ProducerResultTests.RESULT, decisions=[marker])
        test_workflows.WorkflowTests.install_workflow_worker(self, {"a": {"structured_output": result}})
        specs = [{"id": "a"}, {"id": "b", "depends_on": ["a"], "results_from": ["a"]}]
        producer, consumer = test_workflows.WorkflowTests.parallel(self, specs, "--compact")["jobs"]
        saved = load_job_text(producer["job_id"])
        self.assertEqual(saved["prompt"], "a")
        self.assertEqual(saved["answer_withheld"], job_text.PRODUCER_ANSWER)
        self.assertNotIn("answer", saved)
        # The consumer's saved prompt is its own task, without the upstream block.
        self.assertEqual(load_job_text(consumer["job_id"])["prompt"], "b")
        for path in (self.cache / "job-text").glob("*.json"):
            self.assertNotIn(marker, path.read_text())

    def test_out_dir_paths_reach_the_record(self) -> None:
        out = self.repo.parent / "streams"
        report = self.cli("parallel", "--provider", "claude", "--default-cwd", str(self.repo), "--out-dir", str(out),
                          "--jobs-json", json.dumps([{"id": "only", "prompt": "only"}]), "--compact")
        detail = dashboard_data.job_details(oj.load_job(report["jobs"][0]["job_id"]))
        self.assertEqual([(item["stream"], item["exists"]) for item in detail["output_files"]],
                         [("stdout", True), ("stderr", True)])


class WorkTraceTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        env = patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.base / "claude"),
                                      "CODEX_HOME": str(self.base / "codex"), "HOME": str(self.base)})
        env.start()
        self.addCleanup(env.stop)

    def test_claude_trace_pairs_calls_with_results(self) -> None:
        claude_transcript(self.base / "claude")
        trace = read_trace("claude", CLAUDE_SESSION)
        self.assertEqual(trace["hidden_reasoning"], 1)
        self.assertEqual(trace["steps"], [
            {"kind": "message", "text": "I will run the tests."},
            {"kind": "tool", "name": "Bash", "input": "pytest", "output": "1 failed", "error": True},
            {"kind": "tool", "name": "Read", "input": "/repo/app.py", "output": "print(1)", "error": False},
        ])

    def test_codex_trace_reads_custom_and_function_calls(self) -> None:
        codex_transcript(self.base / "codex")
        trace = read_trace("codex", CODEX_SESSION)
        self.assertEqual(trace["hidden_reasoning"], 1)
        self.assertEqual([(step["kind"], step.get("name"), step.get("output")) for step in trace["steps"]],
                         [("message", None, None), ("tool", "exec", "print(1)"), ("tool", "shell", "app.py")])

    def test_gemini_trace_pairs_results_by_order_and_hides_reasoning(self) -> None:
        gemini_transcript(self.base)
        trace = read_trace("gemini", GEMINI_SESSION)
        self.assertEqual(trace["steps"], [
            {"kind": "message", "text": "I will look."},
            {"kind": "tool", "name": "run_command", "input": 'rg -n "x"', "output": "no match", "error": True},
            {"kind": "tool", "name": "read_file", "input": "/repo/app.py", "output": "print(1)", "error": False},
        ])
        self.assertEqual(trace["hidden_reasoning"], 1)
        self.assertNotIn("secret reasoning", json.dumps(trace))

    def test_latest_keeps_the_last_steps(self) -> None:
        claude_transcript(self.base / "claude")
        with patch("job_trace.MAX_STEPS", 1):
            first = read_trace("claude", CLAUDE_SESSION)
            last = read_trace("claude", CLAUDE_SESSION, latest=True)
        self.assertEqual(first["steps"][0]["kind"], "message")
        self.assertEqual(last["steps"][0]["name"], "Read")
        self.assertTrue(first["truncated"] and last["truncated"])

    def test_unreadable_cases_give_a_reason(self) -> None:
        self.assertIn("not on this computer", read_trace("gemini", GEMINI_SESSION)["reason"])
        self.assertFalse(read_trace("gemini", "*")["available"])
        self.assertFalse(read_trace("claude", None)["available"])
        self.assertFalse(read_trace("claude", "*")["available"])
        self.assertIn("not on this computer", read_trace("claude", CLAUDE_SESSION)["reason"])


class HostSessionTests(unittest.TestCase):
    def test_only_the_variable_of_the_host_counts(self) -> None:
        env = {"CLAUDE_CODE_SESSION_ID": CLAUDE_SESSION, "CODEX_THREAD_ID": CODEX_SESSION,
               "ANTIGRAVITY_CONVERSATION_ID": CLAUDE_SESSION, "ANTIGRAVITY_ROOT_CONVERSATION_ID": GEMINI_SESSION}
        self.assertEqual(host_session_id("claude", env), CLAUDE_SESSION)
        self.assertEqual(host_session_id("codex", env), CODEX_SESSION)
        self.assertEqual(host_session_id("gemini", env), GEMINI_SESSION)
        self.assertIsNone(host_session_id(None, env))
        self.assertIsNone(host_session_id("claude", {"CLAUDE_CODE_SESSION_ID": "../*"}))
        self.assertEqual(without_host_session({**env, "PATH": "/bin"}), {"PATH": "/bin"})

    def test_chat_key_ignores_hand_edited_values(self) -> None:
        job = {"host_provider": "claude", "host_session_id": CLAUDE_SESSION}
        self.assertRegex(host_chat_key(job) or "", r"^[a-f0-9]{16}$")
        self.assertNotEqual(host_chat_key(job), host_chat_key({**job, "host_provider": "codex"}))
        for change in ({"host_provider": []}, {"host_provider": "other"}, {"host_session_id": 7},
                       {"host_session_id": "*"}):
            self.assertIsNone(host_chat_key({**job, **change}))


class DashboardExtraTests(test_execution.ExecutionFixture):
    def setUp(self) -> None:
        super().setUp()
        env = patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.repo.parent / "claude-home"),
                                      "CLAUDE_CODE_SESSION_ID": CLAUDE_SESSION})
        env.start()
        self.addCleanup(env.stop)

    def test_a_run_saves_the_chat_of_its_host(self) -> None:
        args = ("run", "--provider", "claude", "--cwd", str(self.repo), "--compact", "--prompt", "x")
        with patch.dict(os.environ, {"CODEX_THREAD_ID": CODEX_SESSION}):
            linked = self.cli(*args, "--host-provider", "codex")["job_id"]
        self.assertEqual(oj.load_job(linked)["host_session_id"], CODEX_SESSION)
        self.assertNotIn("host_session_id", oj.load_job(self.cli(*args)["job_id"]))

    def finished_job(self, **fields: object) -> Job:
        job = Job(task="coding", host_provider="claude")
        with job.track():
            job.update("awaiting_acceptance", provider="claude", **fields)
        return job

    def test_handoff_is_read_only_from_the_handoffs_folder(self) -> None:
        packet = self.cache / "handoffs" / "fixture.json"
        atomic_json(packet, {"original_prompt": "the task", "git_diff": "d" * (dashboard_data.DIFF_LIMIT + 1),
                             "dirty_files": [" M app.py"], "failure_reason": "timed_out",
                             "suggested_fallbacks": [{"provider": "codex", "model": "m", "input_per_1m": 1}]})
        handoff = dashboard_data.job_handoff({"handoff_file": str(packet)})
        self.assertEqual(handoff["original_prompt"], "the task")
        self.assertTrue(handoff["diff_truncated"])
        self.assertEqual(handoff["suggested_fallbacks"], [{"provider": "codex", "model": "m"}])
        outside = self.repo.parent / "outside.json"
        outside.write_text("{}", encoding="utf-8")
        for name in (str(outside), str(self.cache / "handoffs" / ".." / "outside.json"), None):
            self.assertFalse(dashboard_data.job_handoff({"handoff_file": name})["available"])

    def test_live_server_loads_sections_on_request(self) -> None:
        claude_transcript(self.repo.parent / "claude-home")
        packet = self.cache / "handoffs" / "fixture.json"
        atomic_json(packet, {"original_prompt": "handoff task"})
        job = self.finished_job(session_id=CLAUDE_SESSION, handoff_file=str(packet), record_job_text=True)
        save_job_text(job.key, prompt="saved task", answer="saved answer", attempt=1)
        with dashboard.live_server(5, dict) as server:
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

                detail = json.loads(get(f"/api/dashboard?job={job.key}")[1])["detail"]
                self.assertEqual(detail["saved_text"]["answer"], "saved answer")
                self.assertTrue(detail["handoff_available"])
                self.assertNotIn(CLAUDE_SESSION, json.dumps(detail))
                status, body = get(f"/api/job-extra?job={job.key}&part=trace")
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body)["steps"][1]["name"], "Bash")
                status, body = get(f"/api/job-extra?job={job.key}&part=host-trace")
                self.assertEqual((status, json.loads(body)["latest"]), (200, True))
                self.assertEqual(get(f"/api/job-extra?job={job.key}&part=host-trace",
                                     **{"Sec-Fetch-Site": "cross-site"})[0], 403)
                listing = get("/api/dashboard")[1]
                self.assertRegex(json.loads(listing)["history"][0]["host_chat"], r"^[a-f0-9]{16}$")
                self.assertNotIn(CLAUDE_SESSION, listing)
                status, body = get(f"/api/job-extra?job={job.key}&part=handoff")
                self.assertEqual(json.loads(body)["original_prompt"], "handoff task")
                self.assertEqual(get(f"/api/job-extra?job={job.key}&part=prompt")[0], 404)
                self.assertEqual(get(f"/api/job-extra?job={'c' * 32}&part=trace")[0], 404)
                self.assertEqual(get(f"/api/job-extra?job={job.key}&part=trace",
                                     **{"Sec-Fetch-Site": "cross-site"})[0], 403)
            finally:
                server.shutdown()
                serving.join()


if __name__ == "__main__":
    sys.exit(unittest.main())
