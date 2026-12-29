"""Negative controls for the source / selection / execution comparison."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from check_registry import Batch, compare, declarations, python_events, registrations, selected


class Registry(unittest.TestCase):
    def setUp(self):
        self.run = Batch("tree", "one", "tools", "python-3.12", "full")
        self.ids = ["one", "two"]
        self.results = [(self.run, k, "pass") for k in self.ids]

    def test_runner_is_selected_and_other_empty_modules_still_fail(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tools").mkdir()
            helper, contract = "tools/test_workers.py", "tools/test_workers_contract.py"
            (root / helper).write_text("class WorkerSuite: pass\ndef in_workers(): pass\n", encoding="utf8")
            with self.assertRaises(ValueError):
                registrations(root, [helper])
            (root / contract).write_text("class Cases:\n    def test_one(self): pass\n", encoding="utf8")
            self.assertEqual(registrations(root, [helper, contract]), {helper: [], contract: ["Cases.test_one"]})
            (root / helper).write_text((root / contract).read_text(encoding="utf8"), encoding="utf8")
            self.assertEqual(registrations(root, [helper, contract])[helper], ["Cases.test_one"])
            (root / contract).write_text("", encoding="utf8")
            with self.assertRaises(ValueError):
                registrations(root, [helper, contract])

    def test_docstrings_and_skip_do_not_hide_actual_events(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            suite = path / "test_registry_events.py"
            suite.write_text('''import unittest

class Cases(unittest.TestCase):
    def test_success(self):
        "a separate line in verbose output"
        pass

    def test_failure(self):
        self.fail()

    def test_skipped(self):
        self.skipTest("control")
''', encoding="utf8")
            out = path / "events.json"
            # Reproduce a previous discovery that retained its import root.
            with patch.object(unittest.defaultTestLoader, "_top_level_dir", str(Path(__file__).parent.resolve()),
                              create=True):
                self.assertEqual(python_events(str(path), suite.name, out), 1)
            self.assertEqual([row[1:] for row in json.loads(out.read_bytes())],
                             [["Cases.test_failure", "fail"], ["Cases.test_skipped", "skip"],
                              ["Cases.test_success", "pass"]])

    def test_common_omission_is_not_success(self):
        self.assertEqual(compare(self.run, self.ids, self.ids, self.results), "observed")
        self.assertEqual(compare(self.run, self.ids, ["one"], self.results[:1]), "selection_gap")
        self.assertEqual(compare(self.run, [], [], []), "no_source")
        self.assertEqual(compare(self.run, self.ids, self.ids, []), "event_gap")

    def test_equal_counts_and_stale_results(self):
        for key in ("other", "two"):
            actual = [(self.run, key, "pass"), self.results[1]]
            self.assertEqual(compare(self.run, self.ids, self.ids, actual), "event_gap")
        for attr in ("tree", "attempt", "suite", "runtime", "shard"):
            prior = replace(self.run, **{attr: "other"})
            actual = [(prior, "one", "pass"), self.results[1]]
            self.assertEqual(compare(self.run, self.ids, self.ids, actual), "wrong_run")

    def test_reuse_and_skips_not_new_success(self):
        for status in ("skip", "reuse", "todo", "cancelled"):
            actual = [(self.run, "one", status), self.results[1]]
            self.assertEqual(compare(self.run, self.ids, self.ids, actual), "incomplete")
        failure = [(self.run, "one", "fail"), self.results[1]]
        self.assertEqual(compare(self.run, self.ids, self.ids, failure), "defect")
        self.assertEqual(compare(self.run, self.ids, self.ids, self.results, 1), "interrupted")

    def test_source_must_be_independent_of_index(self):
        paths = ["tools/test_a.py", "tools/test_b.py", "tools/runner.py", "tools/sub/test_c.py"]
        self.assertEqual(selected(paths, "tools/test_a.py"), paths[:1])
        self.assertEqual(selected(paths, "tools/test_*.py"), paths[:2])
        name = Path("mod.test.ts")
        self.assertEqual(declarations(name, 'test("my case", () => {})'), ["my case"])
        with self.assertRaises(ValueError):
            declarations(name, "test(dynamic, body)")
        with self.assertRaises(ValueError):
            declarations(name, "")
        with self.assertRaises(ValueError):
            declarations(name, "test('xx', f)\ntest('xx', g)")
