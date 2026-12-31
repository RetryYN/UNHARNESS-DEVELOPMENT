"""Synthetic inventory checks; no production input or network."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from inventory import role_for, scan


class Inventory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def put(self, rel, value):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value.encode("utf-8") if isinstance(value, str) else value)
        return path

    def cli(self, code):
        cmd = [sys.executable, "-B", str(Path(__file__).with_name("inventory.py")), "--root", str(self.root)]
        result = subprocess.run(cmd, capture_output=True, check=False)
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertNotIn(str(self.root), result.stdout.decode())
        self.assertNotIn(b"PRIVATE_TEXT", result.stdout)
        return json.loads(result.stdout)

    def test_identity_and_delivery_routes(self):
        self.put("next/demo-agent.project.json", "PRIVATE_TEXT\n  DEMO_AGENT_HOME\ndemoAgentRoot\ngetDemoAgentHome")
        self.put("moved/templates.ts", "demo-agent example-source/DEMO_AGENT-HARNESS-Pack")
        self.put(".github/workflows/test.yml", "run: demo-agent")
        self.put("tests/setup.test.ts", "demo-agent DEFAULT_PACK_REPO PACK_REPOSITORY_URL DEMO_AGENT_UPDATE_CHECK_REMOTE")
        result = self.cli(0)
        self.assertEqual(result, scan(self.root))
        self.assertEqual(result["files"], 4)
        rows = result["findings"]
        identity = [r for r in rows if r["owner"] == "#5"]
        self.assertEqual([(r["line"], r["column"]) for r in identity], [(0, 6), (2, 3), (3, 1), (4, 4)])
        self.assertEqual(result["summary"]["categories"]["distribution"], 3)
        self.assertEqual(result["summary"]["categories"]["pack"], 1)
        self.assertEqual({r["role"] for r in rows if r["owner"] == "#6"}, {"generator", "test", "workflow"})
        for path in {r["path"] for r in rows}:
            self.assertEqual(len({r["owner"] for r in rows if r["path"] == path}), 1)

    def test_zero_or_generic_hits_block(self):
        self.assertEqual(self.cli(1)["reasons"], ["no-active-candidates"])
        self.put("UT-100.md", "UT UT-001 単体試験 DEMOAGENTicket input-agent fooDEMO_AGENT_x #ffeecc &#123;")
        self.assertEqual(scan(self.root)["findings"], [])

    def test_credit_and_ambiguous_references(self):
        self.put("LICENSE", "EXAMPLE-PUBLISHER")
        self.put("NOTICE.txt", "demo-agent")
        self.put("about.ts", "// Copyright Example-Source\ndemo-agent\n// Copyright | DEFAULT_PACK_REPO")
        self.put("AGENTS.md", "See #111, demo agent new")
        result = scan(self.root)
        self.assertEqual(result["reasons"], ["unresolved"])
        self.assertEqual(result["summary"]["actions"], {"convert": 1, "review": 3, "preserve": 5})
        reviews = {r["category"] for r in result["findings"] if r["action"] == "review"}
        self.assertEqual(reviews, {"issue-reference", "unclassified", "distribution"})

    def test_credit_covers_its_whole_physical_line(self):
        def found():
            return [(r["line"], r["column"], r["category"], r["action"]) for r in scan(self.root)["findings"]]

        for sep in ("\u2028", "\u2029", "\x85", "\v", "\f", "\x1c", "\x1d", "\x1e"):
            with self.subTest(sep=hex(ord(sep))):
                self.put("about.txt", f"x\n// Copyright{sep}demo-agent{sep}DEFAULT_PACK_REPO\ndemo-agent")
                self.assertEqual(found(), [(2, 14, "identity", "preserve"), (2, 25, "distribution", "review"),
                                           (3, 1, "identity", "convert")])
                self.put("about.txt", f"demo-agent{sep}// Copyright")
                self.assertEqual(found(), [(1, 1, "identity", "preserve")])
                self.put("about.txt", f"x{sep}demo-agent")
                self.assertEqual(found(), [(1, 3, "identity", "convert")])

    def test_script_terminators_keep_physical_coordinates_without_inheriting_credit(self):
        for ext in ("js", "mjs", "cjs", "jsx", "ts", "mts", "cts", "tsx"):
            for sep in ("\u2028", "\u2029"):
                for left, right in (("// Copyright", 'const cli = "demo-agent";'),
                                    ('const cli = "demo-agent";', "// Copyright")):
                    with self.subTest(ext=ext, sep=ord(sep), left=left):
                        data = left + sep + right
                        path = self.put("src/a." + ext, data)
                        rows = scan(self.root)["findings"]
                        path.unlink()
                        row, = rows
                        self.assertEqual((row["line"], row["column"], row["action"]),
                                         (1, data.index("demo-agent") + 1, "review"))
        self.put("src/a.ts", "// Copyright demo-agent\u2028demoAgentRoot\u2029demo-agent-harness")
        self.assertEqual([r["action"] for r in scan(self.root)["findings"]],
                         ["preserve", "review", "review"])

    def test_issue_references_survive_separate_credit_fragments(self):
        for name in ("docs/guide.md", "AGENTS.md", "template.txt"):
            for sep in ("\u2028", "\u2029", "\x85", "\v", "\f", "\x1c", "\x1d", "\x1e"):
                with self.subTest(name=name, sep=ord(sep)):
                    data = "See #111" + sep + "Copyright #333" + sep + "See #222"
                    path = self.put(name, data)
                    rows = scan(self.root)["findings"]
                    path.unlink()
                    self.assertEqual([(r["number"], r["line"], r["column"]) for r in rows],
                                     [(n, 1, data.index("#" + n) + 1) for n in ("111", "222")])

    def test_line_endings_separate_credit_from_other_items(self):
        for end in ("\n", "\r\n", "\r"):
            with self.subTest(end=end):
                self.put("about.ts", end.join(("demo-agent", "// Copyright Example-Source | DEFAULT_PACK_REPO", "",
                                               "demo-agent", "")))
                self.assertEqual([(r["line"], r["column"], r["category"], r["action"])
                                  for r in scan(self.root)["findings"]],
                                 [(1, 1, "identity", "convert"), (2, 14, "organization", "preserve"),
                                  (2, 31, "distribution", "review"), (4, 1, "identity", "convert")])

    def test_unsupported_inputs(self):
        self.put("app.zip", b"PK\x03\x04")
        self.put("binary", b"\0demo-agent")
        self.put("encoding", b"\xff")
        self.put("lfs", "version https://git-lfs.github.com/spec/v1\n")
        self.put("big", "x" * 100)
        self.put(".env.local", "PRIVATE_TEXT demo-agent")
        with patch("inventory.MAX_TEXT", 90):
            result = scan(self.root)
        self.assertEqual(len(result["unsupported"]), 6)
        self.assertEqual(result["reasons"], ["no-active-candidates", "unsupported"])
        self.assertEqual(result["summary"]["actions"], {"exclude": 1})

    def test_history_is_not_executable_input(self):
        for path in ("audit/report.log", "memory/session.md", "evidence/runs/file.bin", "review/old.md"):
            self.put(".demo-agent/" + path, b"PRIVATE_TEXT demo-agent\xff")
        self.put(".demo-agent/audit/.gitkeep", "")
        self.put(".demo-agent/audit/NOTICE", "old rights")
        self.put("dev/tests/fixtures/.demo-agent/memory/test.json", "demo-agent")
        result = self.cli(0)
        self.assertEqual(result["summary"]["categories"]["legacy-record"], 4)
        self.assertEqual(result["summary"]["actions"]["exclude"], 4)
        self.assertEqual(result["unsupported"], [])
        rows = result["findings"]
        self.assertTrue(any(r["role"] == "test" and r["action"] == "convert" for r in rows))
        self.assertTrue(any(r["role"] == "attribution" and r["action"] == "preserve" for r in rows))
        self.assertTrue(any(r["path"].endswith(".gitkeep") and r["action"] == "convert" for r in rows))

    def test_utf8_source_and_misleading_names(self):
        self.put("src/git/hook.ts", b"a\0b\ndemo-agent")
        self.put("dev/tests/support/notice-kind-fixture.ts", "demo-agent")
        self.put("dev/tests/fixtures/case.json", "demo-agent")
        self.put("NOTICE.md", "demo-agent")
        result = scan(self.root)
        self.assertEqual(result["state"], "classified")
        self.assertEqual([r["role"] for r in result["findings"] if r["action"] == "convert"],
                         ["test", "test", "source"])
        self.put("dev/tests/fake.ts", b"\xff\xfe")
        self.assertEqual(scan(self.root)["reasons"], ["unsupported"])

    def test_unmarked_workflows_require_review(self):
        self.put(".github/workflows/build.yml", "name: sample")
        self.put(".codex/config.toml", "")
        self.put("app.ts", "demo-agent")
        result = scan(self.root)
        self.assertEqual(result["reasons"], ["unresolved"])
        self.assertEqual(result["summary"]["categories"]["operational-file"], 2)

    def test_collision_projection_includes_directories(self):
        self.put("DEMO_AGENT-HARNESS/demo-agent.md", "demo-agent")
        self.put("UnHarness", "x")
        result = scan(self.root)
        self.assertEqual(result["reasons"], ["collision"])
        self.assertEqual(result["collisions"][0]["phase"], "projected")
        self.assertEqual(scan(self.root, "another")["state"], "classified")
        with self.assertRaises(ValueError):
            scan(self.root, "../old")

    def test_temporary_name_review_preserves_credits(self):
        self.put("demo-agent.project.json", "demo-agent")
        self.put("NOTICE", "Copyright DEMOAPP-HARNESS")
        self.put("config.ts", "demoappHarness.artifactProfile\nDEMOAPP_HARNESS_HOME\ndemoapp-harness setup")
        result = scan(self.root)
        self.assertEqual(result["target"], "unharness")
        self.assertEqual(result["reasons"], ["unresolved"])
        stale = [r for r in result["findings"] if r["category"] == "temporary-identity"]
        self.assertEqual([(r["path"], r["line"], r["action"]) for r in stale],
                         [("NOTICE", 1, "preserve")] + [("config.ts", i, "review") for i in (1, 2, 3)])
        with self.assertRaises(ValueError):
            scan(self.root, "demoapp-harness")

    def test_git_metadata(self):
        self.put(".git/config", "PRIVATE_TEXT")
        self.assertEqual(self.cli(2)["state"], "error")

    def test_private_files_excluded_without_reading(self):
        private_paths = (
            "id_ed25519",
            "id_ecdsa",
            "id_dsa",
            "cert.pfx",
            "trust.jks",
            "app.keystore",
            "state.sqlite-wal",
            "state.sqlite-shm",
            "state.db-wal",
            "state.db-shm",
            "credentials.json",
            ".pypirc",
            ".claude/settings.local.json",
        )
        for rel in private_paths:
            self.put(rel, b"PRIVATE_TEXT demo-agent\xff")
        result = self.cli(1)
        self.assertEqual(result["reasons"], ["no-active-candidates", "unsupported"])
        self.assertEqual({r["path"] for r in result["findings"]}, set(private_paths))
        self.assertEqual({(r["role"], r["category"], r["action"]) for r in result["findings"]},
                         {("private", "private", "exclude")})
        self.assertEqual({(u["path"], u["reason"]) for u in result["unsupported"]},
                         {(rel, "private-not-read") for rel in private_paths})

    def test_private_credential_key_and_journal_names(self):
        private_paths = (
            ".credentials.json",
            "upper/.CREDENTIALS.JSON",
            "id_ed25519_sk",
            "upper/ID_ED25519_SK",
            "id_ecdsa_sk",
            "upper/Id_Ecdsa_Sk",
            "state.sqlite-journal",
            "upper/STATE.SQLITE-JOURNAL",
            "state.sqlite3-journal",
            "state.db-journal",
            "upper/State.DB-Journal",
            "state.sqlite",
            "state.sqlite3",
            "state.db",
        )
        ordinary_paths = (
            "credentials.json.md",
            "x.credentials.json",
            "journal.md",
            "db-journal.md",
            "state.db-journal.txt",
            "id_card.txt",
            "id_ed25519_skill.md",
            "_credentials.json",
            "..credentials.json",
            "credentials_json",
            "id_ecdsa_skill.md",
            "id_ed25519_sk.pub",
            "state.sqlite-journal.txt",
            "db-journal",
        )
        for rel in private_paths:
            self.put(rel, b"PRIVATE_TEXT demo-agent\xff")
        for rel in ordinary_paths:
            self.put(rel, "demo-agent")
        result = self.cli(1)
        rows = result["findings"]
        self.assertEqual({(r["path"], r["category"], r["action"]) for r in rows if r["role"] == "private"},
                         {(rel, "private", "exclude") for rel in private_paths})
        self.assertEqual({(u["path"], u["reason"]) for u in result["unsupported"]},
                         {(rel, "private-not-read") for rel in private_paths})
        self.assertEqual({r["path"] for r in rows if r["action"] == "convert"}, set(ordinary_paths))
        # inspect_file lowers paths; direct callers of role_for must get the same answer.
        for rel in private_paths:
            self.assertEqual(role_for(rel.upper().rsplit("/", 1)[-1]), "private", rel)

    def test_protected_attribution_files_preserved(self):
        protected_paths = (
            "COPYING.LESSER",
            "THIRD_PARTY_LICENSES",
            "THIRD_PARTY_LICENSES.md",
            "THIRD_PARTY_LICENSES.txt",
            "PATENTS",
            "PATENTS.txt",
            "PATENTS.md",
            "UNLICENSE",
            "UNLICENSE.txt",
            "UNLICENSE.md",
        )
        for rel in protected_paths:
            self.put(rel, "demo-agent")
        result = scan(self.root)
        self.assertEqual(result["reasons"], ["no-active-candidates"])
        self.assertEqual(result["unsupported"], [])
        self.assertEqual({(r["path"], r["role"], r["action"]) for r in result["findings"] if r["line"] == 0},
                         {(rel, "attribution", "preserve") for rel in protected_paths})
        self.assertTrue(all(r["action"] == "preserve" for r in result["findings"]))

    def test_links_refused(self):
        path = self.put("real", "PRIVATE_TEXT")
        try:
            (self.root / "alias").symlink_to(path)
        except OSError:
            self.skipTest("symlink creation unavailable")
        self.assertEqual(self.cli(2)["state"], "error")
        with self.assertRaises(ValueError):
            scan(self.root / "alias")


if __name__ == "__main__":
    unittest.main()
