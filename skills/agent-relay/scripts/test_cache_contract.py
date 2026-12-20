"""The cache layout is a contract between runner versions that share one cache.

Skill installs and the VS Code extension can run different runner versions on one machine.
If a path below changes, older runners use other locks or miss state. Then you must also
increase runtime_state.CACHE_FORMAT, so that older runners stop. Update these tests only
together with CACHE_FORMAT.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import job_state
import orchestrator_job as oj
import performance
import runtime_state

SCRIPTS = Path(__file__).resolve().parent
KEY = "0123456789abcdef0123456789abcdef"


class CacheTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name).resolve() / "cache"
        env = mock.patch.dict(os.environ, {"AGY_ORCHESTRATOR_CACHE_DIR": str(self.cache)})
        env.start()
        self.addCleanup(env.stop)


class CacheLayoutTest(CacheTest):
    def test_state_paths_are_frozen(self) -> None:
        self.assertEqual(runtime_state.CACHE_FORMAT, 1, "Update these paths with CACHE_FORMAT.")
        c = self.cache
        self.assertEqual(job_state.job_path(KEY), c / "jobs" / f"{KEY}.json")
        self.assertEqual(oj.get_cooldowns_path(), c / "cooldowns.json")
        self.assertEqual(oj.get_handoffs_dir(), c / "handoffs")
        self.assertEqual(performance.benchmark_path(KEY), c / "benchmarks" / f"{KEY}.json")
        session = hashlib.sha256(b"claude/s1").hexdigest()
        self.assertEqual(runtime_state.session_file("claude", "s1"), c / "sessions" / f"{session}.json")
        tree = runtime_state.prepare_tree(Path.cwd(), "demo", dry_run=True)
        self.assertEqual(tree.parent, c / "worktrees")

    def test_lock_files_are_frozen(self) -> None:
        with runtime_state.cooldown_lock():
            pass
        with runtime_state.host_worker_lock("claude") as acquired:
            self.assertTrue(acquired)
        workspace = self.cache.parent / "workspace"
        workspace.mkdir()
        job = job_state.Job(task="contract")
        with job.track():
            job.claim(workspace)
            root = job_state.workspace_root(workspace)
            digest = hashlib.sha256(os.fsencode(root)).hexdigest()
            expected = {
                Path("cooldowns.lock"),
                Path(f"host-worker-{hashlib.sha256(b'claude').hexdigest()}.lock"),
                Path("jobs") / f"{job.key}.lock",
                Path("workspaces") / f"{digest}.lock",
            }
            locks = {path.relative_to(self.cache) for path in self.cache.rglob("*.lock")}
            self.assertEqual(locks, expected)
        self.assertEqual(job_state.job_path(job.key).with_suffix(".cancel").name, f"{job.key}.cancel")


class PortableLockTest(CacheTest):
    def run_child(self, code: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-c", code], cwd=SCRIPTS,
                              capture_output=True, text=True, timeout=10, check=True)

    def test_nonblocking_lock_excludes_other_processes_and_releases(self) -> None:
        code = ("from runtime_state import host_worker_lock\n"
                "with host_worker_lock('claude') as acquired: print(acquired)")
        with runtime_state.host_worker_lock("claude") as acquired:
            self.assertTrue(acquired)
            self.assertEqual(self.run_child(code).stdout.strip(), "False")
        self.assertEqual(self.run_child(code).stdout.strip(), "True")

    def test_record_lock_is_shared_by_live_and_inspection_processes(self) -> None:
        job = job_state.Job(task="portable_lock")
        code = f"from job_state import load_job; print(load_job({job.key!r})['status'])"
        with job.track():
            self.assertEqual(self.run_child(code).stdout.strip(), "planned")
        self.assertEqual(self.run_child(code).stdout.strip(), "interrupted")

    def test_blocking_lock_waits_for_other_process(self) -> None:
        import time
        marker = self.cache.parent / "lock-acquired"
        started = self.cache.parent / "lock-waiting"
        code = ("from pathlib import Path\nfrom runtime_state import cooldown_lock\n"
                f"Path({str(started)!r}).touch()\n"
                f"with cooldown_lock(): Path({str(marker)!r}).touch()")
        proc = None
        try:
            with runtime_state.cooldown_lock():
                proc = subprocess.Popen([sys.executable, "-c", code], cwd=SCRIPTS,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                deadline = time.monotonic() + 10
                while not started.exists() and proc.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(started.exists())
                time.sleep(0.2)
                self.assertIsNone(proc.poll())
                self.assertFalse(marker.exists())
            _, err = proc.communicate(timeout=10)
            self.assertEqual(proc.returncode, 0, err)
            self.assertTrue(marker.exists())
        finally:
            if proc is not None:
                if proc.poll() is None:
                    proc.kill()
                proc.communicate(timeout=10)


class PortableCliSmokeTest(CacheTest):
    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        missing = str(self.cache.parent / "missing-provider")
        env = {**os.environ, "CLAUDE_BIN": sys.executable, "CODEX_BIN": missing,
               "AGY_BIN": missing, "GEMINI_BIN": missing, "CODEX_HOME": str(self.cache),
               "AGY_ORCHESTRATOR_HOST_PROVIDER": ""}
        return subprocess.run([sys.executable, str(SCRIPTS / "orchestrator_job.py"), *args],
                              capture_output=True, text=True, timeout=30, env=env)

    def test_route_and_preflight_return_json_on_this_platform(self) -> None:
        route = self.run_cli("route", "--task-type", "orchestration")
        self.assertEqual(route.returncode, 0, route.stderr)
        self.assertTrue(json.loads(route.stdout)["selected"])
        preflight = self.run_cli("preflight")
        self.assertEqual(preflight.returncode, 1, preflight.stderr)
        status = json.loads(preflight.stdout)
        self.assertEqual(status["claude"]["bin"], sys.executable)
        self.assertTrue(status["claude"]["version"].startswith("Python"))
        self.assertFalse(status["ready"])

    def test_windows_probe_stops_at_timeout_and_keeps_output(self) -> None:
        result = job_state.run_windows_probe(
            [sys.executable, "-c", "import time; print('started', flush=True); time.sleep(20)"],
            SCRIPTS, None, 1)
        self.assertEqual(result["returncode"], 124)
        self.assertTrue(result["timed_out"])
        self.assertEqual(result["stdout"].strip(), "started")
        self.assertEqual(result["stop_reason"], "timeout")

    @unittest.skipUnless(os.name == "nt", "Windows execution boundary")
    def test_windows_worker_launch_is_rejected_before_provider_starts(self) -> None:
        result = self.run_cli("run", "--provider", "claude", "--prompt", "edit")
        self.assertEqual(result.returncode, 2)
        self.assertIn("Use macOS or Linux", result.stderr)
        self.assertFalse(self.cache.exists())


class CacheFormatTest(CacheTest):
    def format_file(self) -> Path:
        return self.cache / "format.json"

    def test_new_cache_records_the_format(self) -> None:
        self.cache.mkdir()
        runtime_state.check_cache_format()
        self.assertEqual(json.loads(self.format_file().read_text()), {"cache_format": 1})

    def test_missing_cache_is_not_created(self) -> None:
        runtime_state.check_cache_format()
        self.assertFalse(self.cache.exists())

    def test_newer_format_stops_the_runner(self) -> None:
        self.cache.mkdir()
        self.format_file().write_text(json.dumps({"cache_format": 2}))
        with self.assertRaisesRegex(RuntimeError, "Update Relay"):
            runtime_state.check_cache_format()
        self.assertEqual(json.loads(self.format_file().read_text()), {"cache_format": 2})

    def test_newer_format_makes_main_fail_before_the_command(self) -> None:
        self.cache.mkdir()
        self.format_file().write_text(json.dumps({"cache_format": 2}))
        with mock.patch.object(oj, "cmd_route") as route, mock.patch("sys.stderr"):
            self.assertEqual(oj.main(["route", "--task-type", "coding"]), 2)
        route.assert_not_called()

    def test_invalid_format_file_is_an_error(self) -> None:
        self.cache.mkdir()
        for text in ("{", "[]", '{"cache_format": "1"}', '{"cache_format": true}', '{"cache_format": 0}'):
            self.format_file().write_text(text)
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "Invalid cache format"):
                runtime_state.check_cache_format()


class VersionTest(unittest.TestCase):
    def test_runner_version_matches_plugin_manifest(self) -> None:
        manifest = json.loads((SCRIPTS.parents[2] / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(runtime_state.RUNNER_VERSION, manifest["version"])

    def test_version_flag_prints_json_without_a_subcommand(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "AGY_ORCHESTRATOR_CACHE_DIR": str(Path(tmp) / "cache")}
            proc = subprocess.run([sys.executable, str(SCRIPTS / "orchestrator_job.py"), "--version"],
                                  capture_output=True, text=True, timeout=30, env=env)
            self.assertFalse((Path(tmp) / "cache").exists())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), {"runner": runtime_state.RUNNER_VERSION, "cache_format": 1})

    def test_job_record_names_the_runner(self) -> None:
        job = job_state.Job(task="contract")
        self.assertEqual(job.data["runner_version"], runtime_state.RUNNER_VERSION)
        self.assertEqual(job.data["runner_path"], str(SCRIPTS))
        self.assertEqual(job.data["version"], 1)


if __name__ == "__main__":
    unittest.main()
