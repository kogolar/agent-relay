"""Quota response validation and timeout tests."""
from datetime import datetime, timezone
import json
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from provider_quota import (
    ProviderQuota, parse_agy_quota, parse_claude_quota, parse_codex_quota, read_provider_quota,
)


class ProviderQuotaTests(unittest.TestCase):
    def test_codex_uses_ordinary_bucket_and_keeps_both_windows(self) -> None:
        quota = parse_codex_quota({
            "rateLimitsByLimitId": {
                "other": {"primary": {"usedPercent": 100}},
                "codex": {
                    "primary": {"usedPercent": 44},
                    "secondary": {"usedPercent": 75, "resetsAt": 1800000000},
                },
            },
            "rateLimits": {"primary": {"usedPercent": 100}},
        })
        self.assertEqual(quota.status, "reported")
        self.assertEqual([window.remaining_percent for window in quota.windows], [56, 25])
        self.assertEqual(quota.windows[1].resets_at, datetime.fromtimestamp(1800000000, timezone.utc))

    def test_codex_windows_have_the_names_that_the_other_providers_use(self) -> None:
        def names(primary: int, secondary: int) -> list[str]:
            quota = parse_codex_quota({"rateLimits": {
                "primary": {"usedPercent": 10, "windowDurationMins": primary},
                "secondary": {"usedPercent": 10, "windowDurationMins": secondary},
            }})
            return [window.name for window in quota.windows]

        self.assertEqual(names(300, 10080), ["5-hour window", "weekly window"])
        self.assertEqual(names(60, 0), ["60-minute window", "secondary"])

    def test_codex_backend_denial_blocks_even_with_nonzero_usage_left(self) -> None:
        quota = parse_codex_quota({
            "ordinaryUsageAllowed": False,
            "rateLimits": {"primary": {"usedPercent": 45}},
        })
        self.assertEqual(quota.status, "exhausted")

    def test_invalid_quota_data_is_unknown(self) -> None:
        codex = parse_codex_quota({"rateLimits": {"primary": {"usedPercent": True},
                                                  "secondary": {"usedPercent": 101}}})
        self.assertEqual(codex.status, "unknown")
        self.assertEqual(parse_agy_quota({"status": "ERROR", "command": {"name": "usage"}}).status,
                         "unknown")

    def test_agy_ignores_hosted_third_party_pool_and_preserves_small_fractions(self) -> None:
        quota = parse_agy_quota({"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": [
            {"buckets": [{"id": "gemini-weekly", "remaining_fraction": 0.00001,
                          "reset_time": "2027-01-15T00:00:00Z"}]},
            {"buckets": [{"id": "3p-weekly", "remaining_fraction": 0}]},
        ]}}})
        self.assertEqual(quota.status, "reported")
        self.assertAlmostEqual(quota.windows[0].remaining_percent, 0.001)
        self.assertEqual(quota.windows[0].resets_at, datetime(2027, 1, 15, tzinfo=timezone.utc))

    @staticmethod
    def claude_report(*limits: dict[str, object]) -> dict[str, object]:
        return {"rate_limits": {"limits": list(limits)}}

    def test_claude_keeps_account_windows_and_ignores_windows_for_one_model(self) -> None:
        quota = parse_claude_quota(self.claude_report(
            {"kind": "session", "percent": 11, "resets_at": "2026-12-25T03:10:00+00:00", "scope": None},
            {"kind": "weekly_all", "percent": 36, "resets_at": None, "scope": None},
            {"kind": "weekly_scoped", "percent": 100, "scope": {"model": {"display_name": "Opus"}}},
            {"kind": "weekly_all", "percent": 100, "scope": {"model": {"display_name": "Opus"}}},
        ))
        self.assertEqual(quota.status, "reported")
        self.assertEqual([(window.name, window.remaining_percent) for window in quota.windows],
                         [("5-hour window", 89), ("weekly window", 64)])
        self.assertEqual(quota.windows[0].resets_at, datetime(2026, 12, 25, 3, 10, tzinfo=timezone.utc))

    def test_claude_used_up_window_is_exhausted(self) -> None:
        self.assertEqual(parse_claude_quota(self.claude_report({"kind": "session", "percent": 100})).status,
                         "exhausted")

    def test_invalid_claude_data_is_unknown(self) -> None:
        for report in (None, {}, {"rate_limits": None}, {"rate_limits": {"limits": {}}},
                       self.claude_report({"kind": "session", "percent": "11"}),
                       self.claude_report({"kind": ["session"], "percent": 11})):
            self.assertEqual(parse_claude_quota(report).status, "unknown", report)

    def read_claude(self, body: str, *, lean: bool = True) -> tuple[ProviderQuota, list[str]]:
        """Run a fake CLI. Return the quota and the arguments that the CLI received."""
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            cli = directory / "claude"
            cli.write_text(f"#!{sys.executable}\nimport json, sys, time\nfrom pathlib import Path\n"
                           "Path('argv.json').write_text(json.dumps(sys.argv[1:]))\n" + body, encoding="utf-8")
            cli.chmod(0o700)
            quota = read_provider_quota("claude", str(cli), directory, lean=lean)
            return quota, json.loads((directory / "argv.json").read_text(encoding="utf-8"))

    def test_claude_quota_comes_from_the_usage_command(self) -> None:
        event = json.dumps({"type": "assistant", "usage_report": self.claude_report(
            {"kind": "session", "percent": 25})})
        body = f"print('a warning')\nprint({json.dumps({'type': 'system'})!r})\nprint({event!r})\n"
        quota, argv = self.read_claude(body)
        self.assertEqual(quota.windows[0].remaining_percent, 75)
        self.assertEqual(argv[:2], ["-p", "/usage"])
        # A read must not start the hooks of the user, and it needs slash commands.
        self.assertIn('{"disableAllHooks":true}', argv)
        self.assertNotIn("--disable-slash-commands", argv)
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "project,local")
        self.assertNotIn("--setting-sources", self.read_claude(body, lean=False)[1])

    def test_claude_read_failures_are_unknown(self) -> None:
        for body in ("sys.exit(1)\n", "print('{\"type\":\"result\"}')\n", "print('not json')\n"):
            self.assertEqual(self.read_claude(body)[0].status, "unknown", body)
        with patch("provider_quota.CLAUDE_QUOTA_TIMEOUT", 1):
            self.assertEqual(self.read_claude("time.sleep(30)\n")[0].status, "unknown")

    def test_silent_app_server_times_out_as_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            cli = directory / "codex"
            cli.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(30)\n", encoding="utf-8")
            cli.chmod(0o700)
            with patch("provider_quota.CODEX_QUOTA_TIMEOUT", 0.2):
                quota = read_provider_quota("codex", str(cli), directory)
        self.assertEqual(quota.status, "unknown")
