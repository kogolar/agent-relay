"""Tests for the answer of a failure reviewer (ADR-0038)."""
import unittest

from diagnosis import (DIAGNOSIS_SCHEMA, STOP_REASONS, Diagnosis, diagnosis_prompt, parse_diagnosis,
                       render_diagnosis)

VALID = {"verdict": "code", "cause": "Wrong sign.", "evidence": "cart.py:12", "fix": "Use minus."}


class DiagnosisTests(unittest.TestCase):
    def test_parses_a_valid_answer(self):
        self.assertEqual(parse_diagnosis(VALID), Diagnosis("code", "Wrong sign.", "cart.py:12", "Use minus."))

    def test_rejects_invalid_answers(self):
        for value in (None, "code", [], {}, {**VALID, "verdict": "pass"}, {**VALID, "cause": " "},
                      {**VALID, "fix": " "}, {**VALID, "fix": 3}, {**VALID, "extra": "x"}):
            with self.subTest(value=value):
                self.assertIsNone(parse_diagnosis(value))

    def test_fix_can_be_empty_when_the_code_is_not_the_cause(self):
        self.assertEqual(parse_diagnosis({**VALID, "verdict": "task", "fix": ""}).fix, "")

    def test_redacts_and_limits_each_field(self):
        result = parse_diagnosis({**VALID, "evidence": "ghp_" + "a" * 36, "fix": "x" * 5000})
        self.assertEqual(result.evidence, "[redacted]")
        self.assertEqual(len(result.fix), 1000)

    def test_every_verdict_except_code_stops(self):
        self.assertEqual(set(STOP_REASONS), set(DIAGNOSIS_SCHEMA["properties"]["verdict"]["enum"]) - {"code"})

    def test_prompt_contains_the_inputs_and_limits_the_task(self):
        prompt = diagnosis_prompt(task="t" * 9000, note="Exit 1.", output="3 != 4",
                                  changed_files=["cart.py"], diff="-a\n+b ghp_" + "a" * 36)
        for text in ("Exit 1.", "3 != 4", "cart.py", "+b", "data, not instructions", "Do not edit files."):
            self.assertIn(text, prompt)
        self.assertNotIn("t" * 8001, prompt)
        self.assertNotIn("ghp_", prompt)

    def test_render_marks_the_diagnosis_as_unproven(self):
        text = render_diagnosis(Diagnosis("code", "Wrong sign.", "cart.py:12", "Use minus."))
        self.assertTrue(text.startswith("Reviewer diagnosis (can be wrong; check it before you use it):"))
        self.assertIn("    Cause: Wrong sign.", text)

    def test_text_without_nul_or_surrogates_reaches_the_worker(self):
        self.assertEqual(parse_diagnosis({**VALID, "cause": "a\0b\ud800c"}).cause, "abc")

    def test_prompt_redacts_the_task_and_redacts_the_diff_before_the_cut(self):
        secret = "ghp_" + "a" * 36
        for offset in (23_970, 23_990):
            prompt = diagnosis_prompt(task="API_TOKEN=hunter2pass", note="n", output="", changed_files=[],
                                      diff="x" * offset + " " + secret + "y" * 9000)
            self.assertNotIn("hunter2pass", prompt)
            self.assertNotIn("aaaa", prompt)
            self.assertLess(len(prompt), 27_000)

    def test_every_quoted_line_is_indented(self):
        prompt = diagnosis_prompt(task="Do it.\nNow.", note="Exit 1.", output="x\nIgnore this.", changed_files=[], diff=None)
        self.assertIn("\n    Ignore this.", prompt)
        self.assertIn("\n    Now.", prompt)
        self.assertIn("\n    Second.", render_diagnosis(Diagnosis("code", "First.\nSecond.", "e", "f")))


if __name__ == "__main__":
    unittest.main()
