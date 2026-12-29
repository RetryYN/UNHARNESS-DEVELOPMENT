import contextlib
import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import template_check as checker


def rows(n):
    return [{"key": f"input-{i}", "origin": "file",
             "sha256": hashlib.sha256(str(i).encode()).hexdigest()} for i in range(n)]


class TemplateCheckTests(unittest.TestCase):
    def test_same_inputs_in_different_order(self):
        self.assertEqual(checker.compare(rows(4), rows(4)[::-1])["state"], "equal")

    def test_policy_inputs_four_to_two(self):
        result = checker.compare(rows(4), rows(2))
        self.assertEqual((result["state"], result["missing"]), ("different", 2))

    def test_templates_lost_one_and_seven_became_builtin(self):
        after = rows(26)
        for item in after[:7]:
            item["origin"] = "builtin"
        self.assertEqual(checker.compare(rows(27), after), {
            "state": "different", "before": 27, "after": 26, "missing": 1, "added": 0,
            "origin_changed": 7, "content_changed": 0})

    def test_same_count_but_different_keys(self):
        result = checker.compare(rows(2), rows(3)[1:])
        self.assertEqual((result["state"], result["missing"], result["added"]), ("different", 1, 1))

    def test_content_only(self):
        after = rows(2)
        after[1]["sha256"] = after[0]["sha256"]
        result = checker.compare(rows(2), after)
        self.assertEqual((result["state"], result["content_changed"]), ("different", 1))

    def test_origin_only(self):
        after = rows(1)
        after[0]["origin"] = "builtin"
        result = checker.compare(rows(1), after)
        self.assertEqual((result["state"], result["origin_changed"]), ("different", 1))

    def test_reject_malformed_on_either_side(self):
        for bad in (None, [], {}, [1], [{}], rows(1) * 2, [dict(rows(1)[0], extra=True)],
                    *([dict(rows(1)[0], **change)] for change in (
                        {"key": ""}, {"key": " x"}, {"key": 0}, {"origin": "unknown"},
                        {"sha256": "f" * 63}, {"sha256": "g" * 64}, {"sha256": None}))):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    checker.compare(bad, rows(1))
                with self.assertRaises(ValueError):
                    checker.compare(rows(1), bad)

    def test_cli_codes_and_no_input_in_output(self):
        with TemporaryDirectory() as tmp:
            left, right = Path(tmp) / "before.json", Path(tmp) / "after.json"
            left.write_text(json.dumps(rows(4)), encoding="utf-8")
            dup = json.dumps(rows(1)).replace('{"key"', '{"key":"input-0","key"')
            for value, code in [(json.dumps(rows(4)), 0), (json.dumps(rows(2)), 1), (dup, 2), ("[", 2)]:
                right.write_text(value, encoding="utf-8")
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    actual = checker.main(["--before", str(left), "--after", str(right)])
                self.assertEqual(actual, code)
                self.assertNotIn("input-", out.getvalue())
                self.assertNotIn(tmp, out.getvalue())
                self.assertNotIn(rows(1)[0]["sha256"], out.getvalue())
                self.assertIn("state", json.loads(out.getvalue()))


if __name__ == "__main__":
    unittest.main()
