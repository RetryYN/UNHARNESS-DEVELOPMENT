"""Exercise the recording gate against disposable local commits only."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from check_d4 import FROZEN
from readiness import RETIRED, assess, main, missing, parse_moves, template
from test_check_d4 import BASE, TABLE, fixture, origin_pin


def move_table(old="src", new="dev/src", kind="dir"):
    return {"schema_version": 1, "base_commit": BASE, "moves": [{"from": old, "to": new, "kind": kind}]}


class Readiness(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.repo = Path(temp.name) / "repo"
        cls.repo.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

        def git(*args):
            return subprocess.check_output(
                ["git", "-c", "user.name=test", "-c", "user.email=",
                 "-c", "core.hooksPath=" + os.devnull, *args], cwd=cls.repo, env=env).decode().strip()

        git("init", "-q", "-b", "main", "--object-format=sha1")
        tables = cls.repo / "docs/example/changes"
        tables.mkdir(parents=True)
        table = cls.repo / TABLE
        spec = cls.repo / "dev/docs/example/placement.md"
        spec.parent.mkdir(parents=True)
        pins = cls.repo / "dev/tests/fixtures/release-upgrade"
        pins.mkdir(parents=True)
        for name in ("canary14", "canary15"):
            (pins / f"{name}-pin.json").write_text(json.dumps(origin_pin(name)), encoding="utf-8")
        cls.pins = {}
        revised = tables / "issue1-move-table-production-r2.json"
        (cls.repo / "dev/src").mkdir(parents=True)
        (cls.repo / "dev/src/main.ts").touch()

        def save(value, *, change="", executable=()):
            raw = (json.dumps(value) + "\n").encode()
            digest = hashlib.sha256(raw).hexdigest()
            table.write_bytes(raw.rstrip() if change == "trimmed" else raw)
            row = f"| `{TABLE}` | `{digest}` | `{BASE}` | current | frozen |\n"
            if change == "ambiguous":
                row += row
            spec.write_bytes(("**凍結した表の一覧**\n\n"
                              "| 版 (表の file) | digest (git blob の sha256) | `base_commit` | 用途 | 凍結 |\n"
                              "|---|---|---|---|---|\n" + row).encode())
            git("add", "-A")
            for path in executable:
                git("update-index", "--chmod=+x", path)
            git("commit", "-qm", "state")
            sha = git("rev-parse", "HEAD")
            cls.pins[sha] = digest
            return sha

        (cls.repo / "src").mkdir()
        old = cls.repo / "src/main.ts"
        old.touch()
        cls.remaining_dir = save(move_table())
        cls.remaining_file = save(move_table("src/main.ts", "dev/src/main.ts", "file"))
        old.unlink()
        cls.retired = save(move_table("src/main.ts", "dev/unused.ts", "file"))
        cls.empty = save(dict(move_table(), moves=[]))
        cls.no_target = save(move_table(new="dev/absent"))
        cls.wrong_kind = save(move_table(kind="file"))
        revised.write_text(json.dumps(move_table(new="dev/legacy")), encoding="utf-8")
        cls.trimmed = save(move_table(), change="trimmed")
        cls.ambiguous = save(move_table(), change="ambiguous")
        cls.wrong_base = save(dict(move_table(), base_commit="f" * 40))
        cls.source = save(move_table())
        hooks = ["scripts/git-hooks/commit-msg", "scripts/git-hooks/pre-push"]
        targets = ["dev/" + path for path in hooks]
        for path in hooks + targets:
            file = cls.repo / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(path.encode())
        moves = move_table("scripts", "dev/scripts")
        cls.good_hooks = save(moves, executable=hooks + targets)
        cls.hook_ids = {path: git("rev-parse", "HEAD:" + path) for path in hooks}
        git("update-index", "--chmod=-x", hooks[0])
        cls.mode = save(moves, executable=hooks[1:] + targets)
        git("update-index", "--chmod=-x", targets[1])
        cls.target_mode = save(moves, executable=hooks + targets[:1])
        (cls.repo / "scripts/extra").touch()
        cls.extra = save(moves, executable=hooks + targets)
        (cls.repo / "scripts/extra").unlink()
        (cls.repo / targets[1]).unlink()
        cls.no_forward = save(moves, executable=hooks + targets[:1])
        (cls.repo / targets[1]).write_bytes(targets[1].encode())
        (cls.repo / hooks[0]).write_bytes(b"modified")
        cls.altered = save(moves, executable=hooks + targets)
        (cls.repo / hooks[0]).unlink()
        cls.partial = save(moves, executable=hooks[1:] + targets)
        git("commit", "-q", "--allow-empty", "-m", "later")
        cls.head = git("rev-parse", "HEAD")
        cls.outside = git("commit-tree", "HEAD^{tree}", "-m", "unrelated")

    def setUp(self):
        pin = patch.dict(FROZEN, sha256=self.pins[self.source])
        pin.start()
        self.addCleanup(pin.stop)
        self.evidence = fixture(self.pins[self.source])
        self.evidence["post"]["sourceSha"] = self.source
        self.record = template()
        self.record.update(
            source_sha=self.source, main_sha=self.head,
            upstream_url="https://github.com/example-source/DEMO_AGENT-HARNESS/issues/19#issuecomment-1",
            pack_url="https://github.com/example-source/DEMO_AGENT-HARNESS-Pack/releases/tag/v0.3.0",
            pack_source_sha=self.source, pack_published=True,
            rehearsal_url="https://github.com/example-owner/DEMOAPP-MIGRATION/issues/8",
            rehearsal_sha="d" * 40, rehearsal_passed=True, links_and_sources_verified=True,
        )
        checks = "AC-079 AC-082a AC-082b AC-082c AC-082d AC-083a AC-083b AC-083c AC-083d AC-083e AC-083f AC-083g AT-RMAP-S04-001"
        self.record["accepted"] = dict.fromkeys(checks.split(), True)

    def check_source(self, sha):
        evidence = fixture(self.pins[sha])
        evidence["post"]["sourceSha"] = sha
        record = dict(self.record, source_sha=sha, pack_source_sha=sha)
        with patch.dict(FROZEN, sha256=self.pins[sha]):
            return assess(self.repo, evidence, record)

    def test_accepted_commit_behind_main(self):
        result = assess(self.repo, self.evidence, self.record)
        self.assertEqual(result["status"], "records_consistent")
        self.assertEqual(result["source_sha"], self.source)
        self.assertNotEqual(result["source_sha"], self.head)

    def test_precondition_is_checked_in_the_pinned_commit(self):
        for label, sha in (("directory still present", self.remaining_dir), ("old file present", self.remaining_file),
                           ("empty", self.empty), ("no destination", self.no_target), ("type mismatch", self.wrong_kind)):
            with self.subTest(label):
                result = self.check_source(sha)
                self.assertEqual(result["status"], "hold")
                self.assertIn("移動", result["missing_or_invalid"][0])

    def test_legacy_cannot_pass(self):
        del self.evidence["frozenMoveTable"]
        self.evidence["precondition"] = {"ok": True, "present": True, "remainingFrom": [],
                                         "tables": [TABLE.split("/")[-1]]}
        self.assertEqual(assess(self.repo, self.evidence, self.record)["status"], "hold")

    def test_git_blob_and_placement(self):
        for sha in (self.trimmed, self.ambiguous, self.wrong_base):
            with self.subTest(sha):
                self.assertEqual(self.check_source(sha)["status"], "hold")

    def test_only_the_exact_hook_pair_can_remain(self):
        self.assertEqual(self.check_source(self.good_hooks)["status"], "hold")
        with patch.dict("readiness.HOOKS", self.hook_ids, clear=True):
            self.assertEqual(self.check_source(self.good_hooks)["status"], "records_consistent")
            for sha in (self.mode, self.target_mode, self.extra, self.no_forward, self.altered, self.partial):
                with self.subTest(sha):
                    self.assertEqual(self.check_source(sha)["status"], "hold")

    def test_retired_entry_requires_exact_deletion_history(self):
        for commit, state in ((self.remaining_file, "hold"), (self.retired, "records_consistent")):
            with patch.dict(RETIRED, {"src/main.ts": commit}):
                self.assertEqual(self.check_source(self.retired)["status"], state)

    def test_invalid_move_tables(self):
        same_to = [move_table(old="a")["moves"][0], move_table(old="b")["moves"][0]]
        cases = [{}, dict(move_table(), moves=[]), dict(move_table(), schema_version=True),
                 dict(move_table(), base_commit="HEAD"), dict(move_table(), moves=same_to),
                 dict(move_table(), moves=[{"from": "src", "to": "dev/src"}]), move_table(kind="blob"),
                 move_table(old="/src"), move_table(old="../src"), move_table(old=".github/job"),
                 move_table(new="C:/src"), move_table(new="a//b"), move_table(new="./dev"),
                 move_table(new="SRC/child"), move_table(new="foo\\bar"), move_table(new="dev/.git/a")]
        for case in cases:
            with self.subTest(case), self.assertRaises(ValueError):
                parse_moves(json.dumps(case))
        raw = json.dumps(move_table()).replace('"from":', '"from":"other","from":')
        with self.assertRaises(ValueError):
            parse_moves(raw)

    def test_holds(self):
        cases = [
            ("one origin", lambda d, r: d["results"].pop()),
            ("rehearsal only", lambda d, r: d.update(rehearsal=True)),
            ("step failed", lambda d, r: d["results"][1]["steps"][5].update(ok=False)),
            ("different source", lambda d, r: d["post"].update(sourceSha=self.head)),
            ("wrong origin asset", lambda d, r: d["results"][1]["pin"]["assets"][0].update(sha256="sha256:" + "2" * 64)),
            ("Pack unpublished", lambda d, r: r.update(pack_published=False)),
            ("Pack from another commit", lambda d, r: r.update(pack_source_sha=self.head)),
            ("temporary Pack", lambda d, r: r.update(pack_source_sha=d["post"]["c1"])),
            ("untested", lambda d, r: r.update(rehearsal_passed=False)),
            ("unverified", lambda d, r: r.update(links_and_sources_verified=False)),
            ("bad link", lambda d, r: r.update(pack_url="https://github.com.invalid/releases/tag/1")),
            ("wrong issue", lambda d, r: r.update(rehearsal_url=r["rehearsal_url"] + "0")),
            ("stale mirror", lambda d, r: r.update(main_sha=self.source)),
            ("extra table", lambda d, r: d["precondition"]["tables"].append("issue3-move-table-production.json")),
        ]
        for label, change in cases:
            with self.subTest(label):
                self.setUp()
                change(self.evidence, self.record)
                result = assess(self.repo, self.evidence, self.record)
                self.assertEqual(result["status"], "hold")
                self.assertTrue(result["missing_or_invalid"])

    def test_missing_each_acceptance(self):
        for key in self.record["accepted"]:
            with self.subTest(key):
                record = dict(self.record, accepted={**self.record["accepted"], key: 1})
                self.assertIn(key, missing(record))

    def test_nonancestor(self):
        self.evidence["post"]["sourceSha"] = self.outside
        self.record.update(source_sha=self.outside, pack_source_sha=self.outside)
        result = assess(self.repo, self.evidence, self.record)
        self.assertEqual(result["status"], "hold")
        self.assertIn("main", result["missing_or_invalid"][0])

    def test_cli_blank_record_and_overwrite(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "record.json"
            evidence = Path(folder) / "evidence.json"
            self.assertEqual(main(["--template", str(file)]), 0)
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                main(["--template", str(file)])
            args = ["--record", str(file), "--evidence", str(evidence), "--repo", str(self.repo)]
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(args), 1)
            self.assertIn("pack_published", json.loads(output.getvalue())["missing_or_invalid"])
            file.write_text(json.dumps(self.record), encoding="utf-8")
            evidence.write_text(json.dumps(self.evidence), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(args), 0)
            self.assertEqual(json.loads(output.getvalue())["source_sha"], self.source)
            evidence.write_text('{"exit":1,"exit":0}', encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(args), 1)


if __name__ == "__main__":
    unittest.main()
