"""Quota response validation and timeout tests."""
from datetime import datetime, timezone
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from provider_quota import parse_agy_quota, parse_codex_quota, read_provider_quota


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

    def test_silent_app_server_times_out_as_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            cli = directory / "codex"
            cli.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(30)\n", encoding="utf-8")
            cli.chmod(0o700)
            with patch("provider_quota.CODEX_QUOTA_TIMEOUT", 0.2):
                quota = read_provider_quota("codex", str(cli), directory)
        self.assertEqual(quota.status, "unknown")
