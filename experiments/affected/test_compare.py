"""Replay synthetic selector outputs through compare.py without running Nx. No recorded run is included."""
from collections import Counter
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import compare


class SyntheticComparison(unittest.TestCase):
    def setUp(self):
        self.rows = json.loads(Path(__file__).with_name("results.json").read_bytes())
        self.assertIs(self.rows.pop("synthetic"), True)
        del self.rows["note"]
        self.control = dict.fromkeys(self.rows.pop("control")["tests"], "ok")
        self.assertEqual(Counter(key.split("::")[0] for key in self.control),
                         dict(zip(compare.SUITES, (4, 3, 5), strict=True)))

    def replay(self, row):
        # Supply only raw inputs to the calculation. Suites outside the
        # control contribute no IDs, but can still own an affected project.
        ids = {suite: [] for record in self.rows.values() for suite in record["needed"]}
        for key in self.control:
            ids.setdefault(key.split("::")[0], []).append(key)
        observed = self.control | row["changed"]
        projects = row["projects"]
        outputs = ([(ids, [])] * 2 + [row["needed"]] * 2 + [observed]
                   + [projects["nx"]] * 2 + [projects["missing"]] * 2)
        with TemporaryDirectory() as folder, patch.object(
                compare, "measure", side_effect=[(value, None) for value in outputs]):
            return compare.compare(Path(folder), "library", "nx", row["base"], row["head"], self.control)

    def test_six_mutations(self):
        changed = 0
        counts, missed, extra = Counter(), Counter(), Counter()
        cases = {k: v for k, v in self.rows.items() if k in compare.MUTATIONS}
        self.assertEqual(set(cases), set(compare.MUTATIONS))
        self.assertEqual(len(cases), 6)
        for name, row in cases.items():
            with self.subTest(case=name):
                self.assertNotEqual(row["base"], row["head"])
                self.assertTrue(set(row["changed"].values()) <= {"fail", "error"})
                result = self.replay(row)
                for field in ("changed", "counts", "missing", "extra", "nx_only", "needed_only", "fallback"):
                    self.assertEqual(result[field], row[field], field)
                changed += len(result["changed"])
                counts.update(result["counts"])
                missed.update({k: len(v) for k, v in result["missing"].items()})
                extra.update(result["extra"])
        self.assertEqual(changed, 15)
        self.assertEqual(counts, dict(full=72, needed=23, nx=60, missing=7))
        self.assertEqual(missed, dict(full=0, needed=7, nx=2, missing=14))
        self.assertEqual(extra, dict(full=57, needed=15, nx=47, missing=6))

    def test_selection_miss_and_document_detection(self):
        for name, total in zip(compare.DOC_CASES, (4, 2), strict=True):
            with self.subTest(case=name):
                row = self.rows[name]
                self.assertEqual(row["needed"], [compare.DOC_CHECK])
                self.assertEqual(row["docs_check"], dict(command=compare.DOC_CHECK, selected=True,
                                                         clean_exit=0, mutated_exit=1))
                result = self.replay(row)
                self.assertEqual(len(result["changed"]), total)
                self.assertEqual(result["missing"]["needed"], sorted(result["changed"]))
                self.assertEqual(result["missing"]["nx"], [])

    def test_each_mutation_changes_only_its_file(self):
        # The published files must still hold every marker that the live comparison edits.
        with TemporaryDirectory() as folder:
            root = Path(folder)
            compare.git(root, "init", "-q", "--template=")
            for name in compare.MUTATIONS:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(compare.REPO / name, root / name)
            compare.git(root, "add", "-A")
            tree = compare.git(root, "write-tree").decode().strip()
            base = compare.git(root, "commit-tree", tree, "-m", "synthetic").decode().strip()
            for name in compare.MUTATIONS:
                with self.subTest(case=name):
                    compare.git(root, "read-tree", "-u", "--reset", base)
                    head = compare.mutate(root, name, base)
                    changed = compare.git(root, "diff", "--name-only", base, head).decode().splitlines()
                    self.assertEqual(changed, [name])
                    self.assertEqual(compare.git(root, "rev-parse", head + "^").decode().strip(), base)


if __name__ == "__main__":
    unittest.main()
