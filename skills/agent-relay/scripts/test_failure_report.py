"""Tests for the redacted check output that a retry gets."""
import time
import unittest

from failure_report import EXCERPT_LIMIT, check_excerpt, redact


class FailureReportTests(unittest.TestCase):
    def test_redacts_secret_formats(self):
        for secret, text in (
            ("ghp_" + "a" * 36, "token was {}"),
            ("AKIA" + "B" * 16, "key {}"),
            ("sk-" + "c" * 40, "using {}"),
            ("hunter2pass", "postgres://app:{}@db/x"),
            ("hunter2pass", "DB_PASSWORD={}"),
            ("hunter2pass", '"api_key": "{}"'),
            ("abc.def.ghi", "Authorization: Bearer {}"),
        ):
            with self.subTest(text=text):
                result = redact(text.format(secret), env={})
                self.assertNotIn(secret, result)
                self.assertIn("[redacted]", result)

    def test_redacts_private_key_block(self):
        block = "-----BEGIN RSA PRIVATE " + "KEY-----\nabc\n-----END RSA PRIVATE " + "KEY-----"
        self.assertEqual(redact(f"a\n{block}\nb", env={}), "a\n[redacted]\nb")

    def test_redacts_values_of_secret_environment_variables(self):
        env = {"STRIPE_SECRET": "plain-value-123", "HOME_COLOR": "blue-value-123", "API_TOKEN": "1"}
        self.assertEqual(redact("plain-value-123 blue-value-123 1", env=env), "[redacted] blue-value-123 1")

    def test_keeps_a_normal_failure(self):
        text = "FAIL: test_total\nAssertionError: 3 != 4\n  File \"cart.py\", line 12"
        self.assertEqual(redact(text, env={}), text)

    def test_excerpt_keeps_both_ends_in_the_limit(self):
        check = {"stderr": "START" + "x" * 9000, "stdout": "y" * 9000 + "END"}
        result = check_excerpt(check, env={})
        self.assertLessEqual(len(result), EXCERPT_LIMIT)
        self.assertTrue(result.startswith("START") and result.endswith("END"))
        self.assertIn("[... cut ...]", result)

    def test_excerpt_redacts_before_it_cuts(self):
        secret = "s" * 40
        for offset in range(960, 1001, 8):
            text = "a" * offset + secret + "b" * 5000
            self.assertNotIn("ssss", check_excerpt({"stderr": text, "stdout": ""}, env={"X_TOKEN": secret}))

    def test_excerpt_removes_control_codes(self):
        self.assertEqual(check_excerpt({"stderr": "\x1b[31mred\x1b[0m\0\n", "stdout": ""}, env={}), "red")

    def test_empty_output_gives_empty_excerpt(self):
        self.assertEqual(check_excerpt({"stderr": " \n", "stdout": ""}, env={}), "")

    def test_redacts_a_secret_in_a_comparison(self):
        self.assertNotIn("hunter2pass", redact("assert token == 'hunter2pass'", env={}))

    def test_keeps_test_names_and_locations_that_contain_a_secret_word(self):
        for text in ("FAILED tests/test_token.py::test_expired", "tests/test_token.py:12: AssertionError",
                     "FAIL: test_password (accounts.PasswordTest)"):
            with self.subTest(text=text):
                self.assertEqual(redact(text, env={}), text)

    def test_redacts_the_value_of_a_key_variable_in_the_environment(self):
        self.assertEqual(redact("got plain-value-123", env={"ENCRYPTION_KEY": "plain-value-123"}), "got [redacted]")

    def test_redacts_common_forms_of_a_named_secret(self):
        for text in (
            r'{\"password\": \"hunter2pass\"}', "token === 'hunter2pass'", "password !== 'hunter2pass'",
            'password := "hunter2pass"', 'api_key: str = "hunter2pass"', "const token: string = 'hunter2pass'",
            "token: str | None = 'hunter2pass'", 'password = """hunter2pass"""', "os.environ['API_TOKEN'] = 'hunter2pass'",
            "ENCRYPTION_KEY=hunter2pass", "DB_PASS=hunter2pass", "SMTP_PASS: hunter2pass", "PASSPHRASE=hunter2pass",
            "MYSQL_PWD=hunter2pass", "--password hunter2pass", "['--db-token', 'hunter2pass']",
            r'{\"Authorization\": \"Basic hunter2pass\"}', "('Authorization', 'Basic hunter2pass')",
            '> Authorization: Digest username="app", response="hunter2pass"', "< Set-Cookie: sid=1; auth=hunter2pass",
            "{'Cookie': 'sid=hunter2pass'}", "PASS=hunter2pass", "Server=db;Uid=a;Pwd=hunter2pass;",
            "AccountKey=hunter2pass==;EndpointSuffix=x", "https://hooks.slack.com/services/T0/B0/hunter2pass", "postgres://u:p@hunter2pass@h/db",
        ):
            with self.subTest(text=text):
                result = redact(text, env={})
                self.assertNotIn("hunter2pass", result)
                self.assertIn("[redacted]", result)

    def test_redacts_known_tokens_in_a_repr_and_by_prefix(self):
        for token in ("ghp_" + "a" * 36, "ASIA" + "B" * 16, "npm_" + "c" * 36, "hf_" + "d" * 34,
                      "whsec_" + "e" * 32, "dop_v1_" + "1" * 64, "SG." + "f" * 22 + "." + "g" * 43, "ya29." + "h" * 40):
            with self.subTest(token=token):
                self.assertEqual(redact(rf"'x\n{token}'", env={}), r"'x\n[redacted]'")

    def test_keeps_simple_values_that_are_not_secrets(self):
        for text in ("assert usage.input_tokens == 120", "{'input_tokens': 120} != {'input_tokens': 121}",
                     "token: None", "assert token === undefined", "SyntaxError: Unexpected token: }",
                     "assert cache_key == 'user:3'", "--- PASS: TestTotal (0.00s)", "PWD=/w/app", "npm_config_registry_and_a_long_name_here"):
            with self.subTest(text=text):
                self.assertEqual(redact(text, env={}), text)
        self.assertNotIn("120-hunter2", redact("token=120-hunter2", env={}))

    def test_large_output_is_fast(self):
        for unit in ("token", "x", "-eyJ", r"\neyJ", "://", "-----BEGIN PRIVATE KEY-----", 'token="', "--token ",
                     "token=\"\"\"", "authorization:", "cookie:", "token: str | a", "a-token-"):
            with self.subTest(unit=unit):
                start = time.monotonic()
                check_excerpt({"stderr": unit * (400_000 // len(unit)), "stdout": ""}, env={})
                self.assertLess(time.monotonic() - start, 3)


if __name__ == "__main__":
    unittest.main()
