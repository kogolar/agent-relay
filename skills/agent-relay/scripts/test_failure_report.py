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

    def test_redacts_a_secret_in_markup_lists_logins_and_urls(self):
        for text, expected in (
            ("<password>hunter2pass</password>", "<password>[redacted]</password>"),
            ('<db:apiKey id="1">hunter2 pass</db:apiKey>', '<db:apiKey id="1">[redacted]</db:apiKey>'),
            ("<token><![CDATA[hunter2<pass]]></token>", "<token>[redacted]</token>"),
            ("['password', 'hunter2pass']", "['password', [redacted]]"),
            ('("X-Api-Key", b"hunter2pass")', '("X-Api-Key", [redacted])'),
            ("curl -u user:hunter2pass http://h", "curl -u user:[redacted] http://h"),
            ("curl -su 'user:hunter2 pass' http://h", "curl -su 'user:[redacted]' http://h"),
            ("curl --proxy-user=user:hunter2pass", "curl --proxy-user=user:[redacted]"),
            ("['curl', '-u', 'user:hunter2pass']", "['curl', '-u', 'user:[redacted]']"),
            ("GET /x?key=hunter2pass&page=2", "GET /x?key=[redacted]&page=2"),
            ("https://h/x?a=1&sig=hunter2pass#top", "https://h/x?a=1&sig=[redacted]#top"),
            ("https://h/x?X-Amz-Signature=hunter2pass", "https://h/x?X-Amz-Signature=[redacted]"),
            ("postgres://u:ab/hunter2pass@h/db", "postgres://[redacted]@h/db"),
            ("postgres://u:ab?hunter2#pass@h/db", "postgres://[redacted]@h/db"),
        ):
            with self.subTest(text=text):
                self.assertEqual(redact(text, env={}), expected)

    def test_redacts_a_yaml_block_and_keeps_its_neighbors(self):
        for text, expected in (
            ("password: |\n  hunter2\n\n  pass\nuser: a", "password: |\n  [redacted]\nuser: a"),
            ("db:\n  api_token: >-  # note\n    hunter2\n    pass\n  user: a", "db:\n  api_token: >-  # note\n    [redacted]\n  user: a"),
            ("- password: |\n    hunter2pass\n  user: a", "- password: |\n    [redacted]\n  user: a"),
            ("E   password: |\nE     hunter2pass\nE   user: a", "E   password: |\nE     [redacted]\nE   user: a"),
        ):
            with self.subTest(text=text):
                self.assertEqual(redact(text, env={}), expected)

    def test_redacts_all_words_of_an_unquoted_value_at_the_start_of_a_line(self):
        for name in ("password: ", "DB_PASSWORD=", "export API_TOKEN=", "  smtp.password = ", "E   password: "):
            with self.subTest(name=name):
                self.assertEqual(redact(f"a\n{name}my hunter2 pass\nb", env={}), f"a\n{name}[redacted]\nb")
        self.assertEqual(redact("bad token=hunter2 in line 3", env={}), "bad token=[redacted] in line 3")
        self.assertEqual(redact('password = "hunter2" if a else b', env={}), "password = [redacted] if a else b")
        # A quoted name is a part of JSON or of a printed dictionary, where more items can follow.
        self.assertEqual(redact("'read_tokens': 900000, 'seconds': 60}", env={}), "'read_tokens': [redacted] 'seconds': 60}")

    def test_keeps_paths_in_variables_that_name_a_file(self):
        env = {"APP_SECRET_FILE": "/run/secrets/app", "TOKEN_DIR": "~/tokens/app", "PRIVATE_KEY_PATH": "./keys/app.pem"}
        for text in ("cannot open /run/secrets/app", "APP_SECRET_FILE=/run/secrets/app", "PRIVATE_KEY_PATH: './keys/app.pem'",
                     "login --token-file /run/secrets/app", "in ~/tokens/app and ./keys/app.pem"):
            with self.subTest(text=text):
                self.assertEqual(redact(text, env=env), text)
        # The name alone is no proof, because the value can be the secret itself.
        for text in ("got hunter2pass", "APP_SECRET_FILE=hunter2pass", "--token-file hunter2pass"):
            with self.subTest(text=text):
                self.assertNotIn("hunter2pass", redact(text, env={"APP_SECRET_FILE": "hunter2pass"}))

    def test_keeps_the_message_after_a_test_name(self):
        for text in ("test_password_reset: AssertionError here", "FAILED test_password_reset: expected 3, got 4",
                     "test_reset_password: ValueError: bad input", "TestPasswordReset: expected 3",
                     "test_token.py:12: in test_expired"):
            with self.subTest(text=text):
                self.assertEqual(redact(text, env={}), text)
        for text in ("test_password: hunter2pass", "test_password=hunterpass", "test_secret_key: hunter2pass", "test_password: hunterpass"):
            with self.subTest(text=text):
                self.assertNotIn("hunter", redact(text, env={}))

    def test_keeps_text_that_only_resembles_the_new_formats(self):
        for text in ("usage: login <token> <user>", "fields ['user', 'password', 'email']", "docker run -u 1000:1000 app",
                     "python -u tests/run.py:12", "GET /x?key=12&page=2", "http://localhost:8080/users/a@example.com",
                     "https://h/@scope/pkg", "<max_tokens>120</max_tokens>", "password: |\nuser: a"):
            with self.subTest(text=text):
                self.assertEqual(redact(text, env={}), text)

    def test_large_output_is_fast(self):
        for unit in ("token", "x", "-eyJ", r"\neyJ", "://", "-----BEGIN PRIVATE KEY-----", 'token="', "--token ",
                     "token=\"\"\"", "authorization:", "cookie:", "token: str | a", "a-token-", "<token>", "<token ", "<token>a</", "['token', ",
                     "['token', 'a", "-u ", "-u a:", "--user a", "?key=", "?a-", "://a:", "://a:b/", "token: |\n", "token: |\n a\n", "\n  token: ",
                     "token_file=", "TOKEN_FILE=/", "test_token_", "test_token: ", "\n" + " " * 60, "password: |\n" + " " * 300):
            with self.subTest(unit=unit):
                start = time.monotonic()
                check_excerpt({"stderr": unit * (400_000 // len(unit)), "stdout": ""}, env={})
                self.assertLess(time.monotonic() - start, 3)


if __name__ == "__main__":
    unittest.main()
