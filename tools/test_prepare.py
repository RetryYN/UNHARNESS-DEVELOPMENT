import hashlib
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from prepare import allocate, delta, prepare, projection, reference_queue
from readiness import HOOKS

SHA = "a" * 40
ROW = {"blob": "b" * 40, "mode": "100644"}
TABLE = {"schema_version": 1, "base_commit": SHA,
         "moves": [{"from": "src", "to": "dev/src", "kind": "dir"},
                   {"from": "unused", "to": "dev/unused", "kind": "file"}]}


class Preparation(unittest.TestCase):
    def test_forecast_not_a_move(self):
        paths = {"src/tools/one", "README", "src/two", "src-other/three"}
        forecast, stats = projection(paths, TABLE)
        self.assertEqual(forecast, {"src/tools/one": "dev/src/tools/one", "src/two": "dev/src/two"})
        self.assertEqual(stats["unmatched_sources"], ["unused"])
        self.assertEqual(stats["projected_files"], 2)
        self.assertIn("src/two", paths)

    def test_projection_rejects_collisions_and_wrong_kinds(self):
        for other in ("dev", "dev/src", "DEV/src/one", "dev/src/one/x", "unused/d"):
            with self.subTest(other), self.assertRaises(ValueError):
                projection({"src/one", other}, TABLE)
        with self.assertRaises(ValueError):
            projection({"src"}, TABLE)

    def test_delta_tracks_projection_and_modes(self):
        previous = {"schema": "demoapp.plan/v1", "source_sha": SHA,
                    "files": {"a": dict(ROW, projected="after/a"), "b": dict(ROW, projected="after/b"),
                              "same": ROW, "modified": ROW, "gone": ROW}}
        current = {"after/a": ROW, "after/b": dict(ROW, mode="100755"), "same": ROW,
                   "modified": dict(ROW, blob=SHA), "new": ROW}
        self.assertEqual(delta(previous, current)["counts"],
                         {"changed": 1, "moved": 1, "moved-changed": 1, "added": 1, "removed": 1})
        with self.assertRaises(ValueError):
            delta(previous, {**current, "a": ROW})
        with self.assertRaises(ValueError):
            delta(dict(previous, files={}), current)

    def test_delta_counts_original_moves_and_new_compatibility_hooks(self):
        executable = dict(ROW, mode="100755")
        first, second = HOOKS
        previous = {"schema": "demoapp.plan/v1", "source_sha": SHA,
                    "files": {p: dict(executable, projected="dev/" + p) for p in HOOKS}}
        current = {p: dict(executable, blob=oid) for p, oid in HOOKS.items()}
        current.update({"dev/" + first: executable, "dev/" + second: dict(executable, blob=SHA)})
        self.assertEqual(delta(previous, dict.fromkeys(HOOKS, executable))["changes"], [])
        moved = {p: row for p, row in current.items() if p not in HOOKS}
        self.assertEqual(delta(previous, moved)["counts"], {"moved": 1, "moved-changed": 1})
        self.assertCountEqual(delta(previous, current)["changes"], [
            {"kind": "moved", "path": first, "to": "dev/" + first},
            {"kind": "moved-changed", "path": second, "to": "dev/" + second},
            {"kind": "added", "path": first}, {"kind": "added", "path": second}])
        for path in (first, "dev/" + second):
            with self.subTest(path=path), self.assertRaises(ValueError):
                delta(previous, {p: row for p, row in current.items() if p != path})
        for path, value in (("scripts/extra", ROW), ("Scripts/extra", ROW), (first, executable),
                            (second, dict(current[second], mode="100644")), ("dev/" + first, ROW)):
            with self.subTest(path=path), self.assertRaises(ValueError):
                delta(previous, {**current, path: value})
        with self.assertRaises(ValueError):
            delta(previous, {p: current[p] for p in HOOKS})
        with self.assertRaises(ValueError):
            delta(dict(previous, files={**previous["files"], "other": dict(ROW, projected=first)}), current)
        with self.assertRaises(ValueError):
            delta(dict(previous, files={**previous["files"], "x": dict(ROW, projected="new/x")}),
                  {**current, "x": ROW, "new/x": ROW})
        previous["files"][first]["projected"] = "other"
        with self.assertRaises(ValueError):
            delta(previous, {**current, "other": executable})

    def test_single_edit_owner(self):
        files = {"package.json": {}, "src/distribution.ts": {}, "NOTICE": {}}
        inventory = {"findings": [{"path": k, "action": "convert", "owner": "#5"} for k in files]}
        references = {"findings": [{"path": k} for k in files]}
        edits = {"edits": [{"path": "package.json"}]}
        self.assertEqual(allocate(files, inventory, references, edits), {"#4": 1, "#5": 1, "#6": 1})
        self.assertEqual(files["package.json"]["owner"], "#5")
        self.assertEqual(files["src/distribution.ts"]["owner"], "#6")

    def test_reference_groups_prioritize_generated_references(self):
        row = {"category": "issue-reference", "path": "docs/doc.md", "number": "123", "role": "documentation"}
        result = reference_queue([row, row, dict(row, number="7", role="generator", path="template")])
        self.assertEqual([r["number"] for r in result], ["7", "123"])
        self.assertEqual(result[1]["mentions"], 2)
        self.assertEqual(result[1]["paths"], ["docs/doc.md"])

    def test_clean_output_and_repeatability(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            repo = base / "repo"
            repo.mkdir()
            env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
            env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

            def git(*args):
                return subprocess.check_output(
                    ["git", "-c", "user.name=test", "-c", "user.email=", *args],
                    env=env, cwd=repo).decode().strip()

            git("init", "-q", "--template=", "--object-format=sha1")
            (repo / "src").mkdir()
            (repo / "src/x.ts").write_text("test_SENTINEL demo-agent", encoding="utf-8")
            (repo / "README.md").write_text("see #42", encoding="utf-8")
            (repo / "moves.json").write_text(json.dumps(TABLE), encoding="utf-8")
            git("add", ".")
            git("commit", "-qm", "baseline")
            sha = git("rev-parse", "HEAD")
            self.assertRaises(ValueError, prepare, repo, sha, repo / "out")
            self.assertFalse((repo / "out").exists())
            self.assertRaises(ValueError, prepare, repo, sha, base / "bad", "../other")
            self.assertEqual(list(base.iterdir()), [repo])
            first = prepare(repo, sha, base / "one", "moves.json")
            self.assertEqual(first, prepare(repo, sha, base / "two", "moves.json"))
            self.assertEqual(first["identity"]["state"], "hold")
            self.assertEqual(first["state"], "review")
            self.assertEqual(first["reference_groups"]["total"], 1)
            self.assertEqual(first["projection"]["projected_files"], 1)
            self.assertEqual(first["layout"]["moved"], 1)
            self.assertEqual(first["layout"]["missing"], {"inventory_lines": 0, "destination_lines": 0})
            self.assertEqual(git("status", "--porcelain"), "")
            for f in (base / "one").iterdir():
                self.assertEqual(f.suffix, ".json")
                self.assertNotIn(b"test_SENTINEL", f.read_bytes())
                if f.name != "summary.json":
                    self.assertEqual(hashlib.sha256(f.read_bytes()).hexdigest(), first["sha256"][f.stem])
            self.assertRaises(ValueError, prepare, repo, sha, base / "one")
            git("mv", "src", "intermediate")
            (repo / "dev").mkdir()
            git("mv", "intermediate", "dev/src")
            git("commit", "-qm", "moved")
            rerun = prepare(repo, git("rev-parse", "HEAD"), base / "after", baseline=base / "one/plan.json")
            self.assertEqual(rerun["delta"]["counts"], {"moved": 1})
            self.assertEqual({f.name for f in base.iterdir()}, {"repo", "one", "two", "after"})


if __name__ == "__main__":
    unittest.main()
