"""The chats outside Relay: the log readers, the prices, the index and their part of the usage report."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
from typing import Any
import unittest
from unittest.mock import patch

import chat_usage
from chat_usage import read_chats
import orchestrator_job as oj
import orchestrator_settings
from runtime_state import atomic_json, get_cache_dir, session_file
from usage_stats import compact_usage, usage_report

NOW = datetime(2026, 5, 20, 12, tzinfo=timezone.utc)
MILLION = 1_000_000


def stamp(hours: float = 0) -> str:
    return (NOW + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def claude_line(message: str, *, model: str = "claude-opus-5-6", session: str = "chat", hours: float = 0, cwd: str = "/work",
                entrypoint: str = "cli", speed: str = "standard", hour_write: int = 0, **usage: int) -> dict[str, Any]:
    return {"type": "assistant", "sessionId": session, "cwd": cwd, "entrypoint": entrypoint, "timestamp": stamp(hours),
            "message": {"id": message, "model": model, "content": [{"type": "text", "text": "private-answer"}],
                        "usage": {**usage, "speed": speed, "cache_creation": {"ephemeral_1h_input_tokens": hour_write}}}}


def codex_lines(session: str, *requests: tuple[int, int, int], originator: str = "Codex Desktop", cwd: str = "/work",
                parent: str | None = None, model: str = "gpt-6.2-sol") -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = [
        {"type": "session_meta", "timestamp": stamp(), "payload": {
            "id": session, "cwd": cwd, "originator": originator, "parent_thread_id": parent}},
        {"type": "turn_context", "timestamp": stamp(), "payload": {"model": model}}]
    total = 0
    for into, cached, out in requests:
        total += into + out
        lines.append({"type": "event_msg", "timestamp": stamp(), "payload": {"type": "token_count", "info": {
            "total_token_usage": {"total_tokens": total},
            "last_token_usage": {"input_tokens": into, "cached_input_tokens": cached, "output_tokens": out}}}})
    return lines


class ChatUsageTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        env = patch.dict(os.environ, {"AGY_ORCHESTRATOR_CACHE_DIR": str(self.base / "cache"),
                                      "CLAUDE_CONFIG_DIR": str(self.base / "claude"), "CODEX_HOME": str(self.base / "codex")})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(oj.WORKER_ENV_FLAG, None)

    def write(self, name: str, *lines: dict[str, Any], mode: str = "a") -> Path:
        path = self.base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open(mode, encoding="utf-8") as handle:
            handle.writelines(json.dumps(line) + "\n" for line in lines)
        return path

    def claude(self, *lines: dict[str, Any], name: str = "chat") -> Path:
        return self.write(f"claude/projects/work/{name}.jsonl", *lines)

    def codex(self, name: str, *lines: dict[str, Any]) -> Path:
        return self.write(f"codex/sessions/2026/05/20/rollout-{name}.jsonl", *lines)

    def rows(self, *jobs: dict[str, Any]) -> list[chat_usage.ChatRow]:
        chats = read_chats(list(jobs))
        assert chats is not None
        return chats.rows

    def cost(self, *jobs: dict[str, Any]) -> float:
        return sum(row.cost or 0 for row in self.rows(*jobs))

    def test_claude_request_counts_once_with_each_cache_price(self) -> None:
        line = claude_line("m1", input_tokens=MILLION, cache_read_input_tokens=MILLION, cache_creation_input_tokens=2 * MILLION,
                           hour_write=MILLION, output_tokens=MILLION)
        self.claude(line, line, claude_line("m2", output_tokens=MILLION))
        self.assertAlmostEqual(self.cost(), 4 + .2 + 5 + 8 + 20 + 20)
        self.assertEqual([(row.requests, row.input, row.cached) for row in self.rows()], [(2, 4 * MILLION, MILLION)])

    def test_claude_fast_and_long_requests_have_their_own_price(self) -> None:
        self.claude(claude_line("m1", speed="fast", output_tokens=MILLION),
                    claude_line("m2", model="claude-haiku-5-5", input_tokens=100_000, output_tokens=1),
                    claude_line("m3", model="claude-haiku-5-5", input_tokens=200_000, output_tokens=1))
        self.assertAlmostEqual(self.cost(), 40 + .01 + .1, places=4)

    def test_codex_repeats_and_long_requests(self) -> None:
        lines = codex_lines("s", (200_000, 100_000, 1000), (300_000, 100_000, 1000))
        empty = codex_lines("empty", (0, 0, 0))
        self.codex("s", *lines[:3], lines[2], *lines[3:])
        self.codex("empty", *empty)
        self.assertAlmostEqual(self.cost(), (.2 + .01 + .01) + 2 * (.4 + .01) + 1.5 * .01)
        self.assertEqual(sum(row.requests for row in self.rows()), 2)

    def test_unknown_model_has_no_cost(self) -> None:
        self.claude(claude_line("m1", model="claude-next", output_tokens=5), claude_line("m2", model="<synthetic>", output_tokens=5),
                    claude_line("m3", model="claude-fable-5-2", output_tokens=5))
        self.assertEqual({row.model: row.cost for row in self.rows()}, {"claude-next": None, "claude-fable-5-2": None})

    def test_relay_workers_are_not_chats(self) -> None:
        job = {"provider": "claude", "session_id": "known", "cwd": "/work", "attempts": [],
               "started_at": (NOW - timedelta(hours=1)).isoformat(), "updated_at": (NOW + timedelta(hours=1)).isoformat()}
        codex = {**job, "provider": "codex", "session_id": "parent"}
        self.claude(claude_line("m1", session="known", output_tokens=1), name="known")
        # A stopped worker has no session in its record. Only the folder and the time show what it was.
        self.claude(claude_line("m2", session="stopped", entrypoint="sdk-cli", output_tokens=1), name="stopped")
        self.claude(claude_line("m3", session="tree", entrypoint="sdk-cli", cwd=str(get_cache_dir() / "worktrees/x"), hours=9,
                                output_tokens=1), name="tree")
        self.claude(claude_line("m4", session="saved", hours=9, output_tokens=1), name="saved")
        atomic_json(session_file("claude", "saved"), {})
        self.codex("child", *codex_lines("child", (10, 0, 1), parent="parent"))
        self.assertEqual(self.rows(job, codex), [])
        # The user works in the same folder at the same time, or another tool runs Claude later.
        self.claude(claude_line("m5", session="mine", output_tokens=1), name="mine")
        self.claude(claude_line("m6", session="later", entrypoint="sdk-cli", hours=2, output_tokens=1), name="later")
        self.assertEqual(sum(row.requests for row in self.rows(job, codex)), 2)

    def test_index_reads_only_new_lines_and_keeps_deleted_logs(self) -> None:
        path = self.claude(claude_line("m1", output_tokens=MILLION))
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(claude_line("m2", output_tokens=MILLION))[:50])
        self.assertAlmostEqual(self.cost(), 20)
        text = path.read_text(encoding="utf-8")
        path.write_text(text[:-50] + json.dumps(claude_line("m2", output_tokens=MILLION)) + "\n", encoding="utf-8")
        self.assertAlmostEqual(self.cost(), 40)
        with patch.object(chat_usage.json, "loads", wraps=json.loads) as loads:
            self.assertAlmostEqual(self.cost(), 40)
            self.assertEqual(loads.call_count, 1, "Only the index is read again.")
        path.unlink()
        self.assertAlmostEqual(self.cost(), 40)

    def test_replaced_or_archived_log_is_not_counted_twice(self) -> None:
        path = self.claude(claude_line("m1", output_tokens=MILLION), claude_line("m2", output_tokens=MILLION))
        log = self.codex("s", *codex_lines("s", (0, 0, MILLION)))
        self.assertAlmostEqual(self.cost(), 50)
        other = path.with_suffix(".new")
        other.write_text(json.dumps(claude_line("m3", output_tokens=MILLION)) + "\n", encoding="utf-8")
        other.replace(path)
        archive = self.base / "codex/archived_sessions" / log.name
        archive.parent.mkdir()
        log.rename(archive)
        self.assertAlmostEqual(self.cost(), 30)

    def test_index_holds_no_text_and_recovers_from_damage(self) -> None:
        self.claude(claude_line("m1", output_tokens=MILLION))
        self.cost()
        index = get_cache_dir() / "chat-usage.json"
        self.assertNotIn("private-answer", index.read_text(encoding="utf-8"))
        index.write_text("{", encoding="utf-8")
        self.assertAlmostEqual(self.cost(), 20)

    def test_setting_turns_the_logs_off(self) -> None:
        self.claude(claude_line("m1", output_tokens=1))
        orchestrator_settings.save({"--count-chats": "off"})
        self.assertIsNone(read_chats([]))
        self.assertFalse((get_cache_dir() / "chat-usage.json").exists())
        (get_cache_dir() / "settings.json").write_text("{", encoding="utf-8")
        with redirect_stderr(io.StringIO()) as err:
            self.assertIsNone(read_chats([]))
        self.assertIn("cannot count the chats", err.getvalue())

    def test_report_keeps_chats_apart_from_jobs(self) -> None:
        self.claude(claude_line("m1", output_tokens=MILLION), claude_line("m2", hours=-48, output_tokens=MILLION),
                    claude_line("m3", hours=-24 * 9, output_tokens=MILLION), claude_line("m4", model="claude-next", output_tokens=1))
        self.codex("s", *codex_lines("s", (0, 0, MILLION)))
        chats = read_chats([])
        report = usage_report([], days=7, now=NOW, chats=chats)
        found = report["chats"]
        self.assertEqual((report["totals"]["cost_usd"], found["today"]["cost_usd"], found["totals"]["cost_usd"]), (0, 30, 50))
        self.assertEqual((found["totals"]["unpriced_requests"], found["not_counted"]), (1, ["gemini"]))
        self.assertEqual([point["start"] for point in found["points"]], [point["start"] for point in report["series"]["points"]])
        self.assertAlmostEqual(sum(point["cost_usd"] for point in found["points"]), 50)
        self.assertEqual(found["points"][-1]["providers"], {"claude": 20, "codex": 10})
        self.assertAlmostEqual(sum(row["cost_usd"] for row in found["models"]), 50)
        weekly = usage_report([], days=200, now=NOW, chats=chats)["chats"]
        self.assertAlmostEqual(sum(point["cost_usd"] for point in weekly["points"]), 70)
        self.assertEqual(usage_report([], days=7, now=NOW, chats=chats, filters={"provider": "codex"})["chats"]["totals"]["cost_usd"], 10)
        self.assertIsNone(usage_report([], days=7, now=NOW, chats=chats, filters={"task": "coding"})["chats"])
        compact = compact_usage(report)
        self.assertIn("API prices", compact["scope"])
        self.assertEqual(compact["chats_outside_relay"]["today"]["cost_usd"], 30)

    def test_usage_command_includes_the_chats(self) -> None:
        self.claude({**claude_line("m1", output_tokens=MILLION), "timestamp": datetime.now(timezone.utc).isoformat()})
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(oj.main(["usage", "--days", "1", "--compact"]), 0)
        self.assertEqual(json.loads(out.getvalue())["chats_outside_relay"]["today"]["cost_usd"], 20)


if __name__ == "__main__":
    unittest.main()
