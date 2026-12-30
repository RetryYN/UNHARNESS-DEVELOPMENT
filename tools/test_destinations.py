"""Synthetic release, CI and generated-content references. No remote access."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from destinations import scan


class Destinations(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def put(self, name, body):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")

    def test_clean_generated_manifests_and_credits(self):
        self.put("out/sub/package.json", '{"name":"independent","repository":"example.invalid/new"}')
        self.put("NOTICE", "example-source/DEMO_AGENT-HARNESS")
        self.put("dev/docs/README.md", "https://github.com/example-source")
        self.put("dev/tests/name.test.ts", "DEMO_AGENT-HARNESS")
        self.put("product/src/cli.ts", "const remote = 'example-source-alternative/new';")
        report = scan(self.root)
        self.assertEqual(report["state"], "no-static-hits")
        self.assertEqual(report["summary"]["out_of_scope"], 3)
        self.assertEqual(report["scope"], "static-references-only")

    def test_live_references_after_reorganization(self):
        self.put("product/pack/package.json",
                 json.dumps({"name": "new", "repository":
                             "git" + chr(64) + "github.com:EXAMPLE-SOURCE/demo_agent-harness-pack.git"}))
        self.put("dev/scripts/run.sh", "# check\ngh api repos/example-source/another")
        self.put("dev/.github/workflows/check.yml", "git clone https://github.com/EXAMPLE-SOURCE/DEMO_AGENT-HARNESS")
        self.put("product/parts/templates/setup.ts", 'const ref = "demo_agent-" + "harness-pack"')
        self.put(".demo-agent/cache/check.json", '{"remote":"https://github.com/%65xample-source/new"}')
        self.put("dev/tests/fixtures/release-upgrade/pin.json", '{"repository":"example-source/demo-agent-consumer-canary"}')
        self.put("product/src/renamed.ts", "secret_marker_656 = process.env.DEMO_AGENT_UPDATE_CHECK_REMOTE")
        report = scan(self.root)
        self.assertEqual(report["state"], "blocked")
        self.assertEqual(report["summary"]["by_category"],
                         {"pack": 2, "owner": 2, "project": 1, "canary": 1, "override": 1})
        self.assertEqual(report["summary"]["hit_files"], 7)
        self.assertEqual({x["role"] for x in report["findings"]},
                         {"manifest", "script", "workflow", "generator", "cache", "fixture", "runtime"})
        self.assertEqual([x["line"] for x in report["findings"] if x["role"] == "script"], [2])
        self.assertNotIn("secret_marker_656", json.dumps(report))
        self.assertNotIn(str(self.root), json.dumps(report))
        self.assertEqual(report, scan(self.root))

        def put_at(root, name, body):
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")

        with self.subTest("json_escaped_references"):
            with TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                put_at(root, "package.json",
                       '{"name":"new","repository":"https:\\/\\/github.com\\/\\u0065xample-source\\/'
                       '\\u0064emo_agent-harness-pack","marker":"\\u0073ecret_json_901"}')
                put_at(root, ".demo-agent/cache/check.json",
                       '{"a":"\\u0065xample-source/one","b":"example-source/two",'
                       '"c":"\\u002565xample-source/three"}')
                put_at(root, "dev/tests/fixtures/pin.json",
                       '{"first":"demo_agent\\u002dharness","second":"\\u0044EMO_AGENT-HARNESS"}')
                put_at(root, "config/clean.json",
                       '{"literal":"\\\\u0065xample-source/new","other":"example-source\\u002dalternative/new"}')
                report = scan(root)
                self.assertEqual(report["state"], "blocked")
                self.assertEqual(report["findings"], [
                    {"path": ".demo-agent/cache/check.json", "line": 1, "role": "cache", "category": "owner"},
                    {"path": "dev/tests/fixtures/pin.json", "line": 1, "role": "fixture", "category": "project"},
                    {"path": "package.json", "line": 1, "role": "manifest", "category": "pack"},
                ])
                self.assertEqual(report["summary"]["by_category"], {"owner": 1, "project": 1, "pack": 1})
                self.assertEqual(report["summary"]["hits"], 3)
                self.assertEqual(report["summary"]["hit_files"], 3)
                serialized = json.dumps(report)
                for hidden in ("\\u0065", "example-source", "demo_agent-harness", "secret_json_901"):
                    self.assertNotIn(hidden, serialized)

        for sep in ("\u2028", "\u2029", "\u0085"):
            with self.subTest("unicode_line_separators", sep=hex(ord(sep))):
                with TemporaryDirectory() as tmp:
                    root = Path(tmp).resolve()
                    body = (
                        '{"name":"new","a":"x' + sep + '\\u0065xample-source/one",'
                        '"b":"x' + sep + '\\u0065xample-source/two","m":"secret_sep_777",\r\n'
                        '"next":"\\u0064emo_agent-harness",\r'
                        '"third":"\\u0064emoapp-migration"}\n'
                    )
                    (root / "package.json").write_bytes(body.encode("utf-8"))
                    report = scan(root)
                    self.assertEqual(report["state"], "blocked")
                    self.assertEqual(report["unsupported"], [])
                    self.assertEqual(report["summary"]["manifests"], 1)
                    self.assertEqual(report["findings"], [
                        {"path": "package.json", "line": 1, "role": "manifest", "category": "owner"},
                        {"path": "package.json", "line": 2, "role": "manifest", "category": "project"},
                        {"path": "package.json", "line": 3, "role": "manifest", "category": "temporary"},
                    ])
                    serialized = json.dumps(report)
                    for hidden in ("secret_sep_777", "example-source", "demo_agent-harness", "demoapp-migration"):
                        self.assertNotIn(hidden, serialized)

        with self.subTest("unclosed_escaped_quotes_linear"):
            with TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                put_at(root, "package.json", '{"name":"new"}')
                escaped_quotes = r'\"' * 20000
                put_at(root, "product/parts/templates/gen.js",
                       f"const a = '{escaped_quotes}';\n"
                       f"const b = '\"{escaped_quotes}\\\\\n"
                       'const c = "unclosed\\\\";\n'
                       'const d = "https:\\/\\/github.com\\/\\u0065xample-source\\/new";\n')
                report = scan(root)
                self.assertEqual(report["state"], "blocked")
                self.assertEqual(report["findings"], [
                    {"path": "product/parts/templates/gen.js", "line": 4, "role": "generator", "category": "owner"},
                ])
                self.assertNotIn("example-source", json.dumps(report))

        with self.subTest("escaped_quotes_outside_json_and_tail_plaintext"):
            with TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                put_at(root, "package.json", '{"name":"new","other":"example-source\\u002dalternative/new"}')
                put_at(root, "product/parts/templates/emit.js",
                       'X=\\"pre\\"+"example-source/x"\n'
                       'Y=\\\\\\"pre\\\\\\"+"example-source/y"\n'
                       'Z=\\\\"https:\\/\\/github.com\\/\\u0065xample-source\\/z"\n'
                       'T="unclosed example-source/tail\n')
                put_at(root, ".demo-agent/cache/order.json",
                       '{"u":"\\u002565xample-source/order"}')
                report = scan(root)
                self.assertEqual(report["state"], "blocked")
                self.assertEqual(report["findings"], [
                    {"path": ".demo-agent/cache/order.json", "line": 1, "role": "cache", "category": "owner"},
                    {"path": "product/parts/templates/emit.js", "line": 1, "role": "generator", "category": "owner"},
                    {"path": "product/parts/templates/emit.js", "line": 2, "role": "generator", "category": "owner"},
                    {"path": "product/parts/templates/emit.js", "line": 3, "role": "generator", "category": "owner"},
                    {"path": "product/parts/templates/emit.js", "line": 4, "role": "generator", "category": "owner"},
                ])
                serialized = json.dumps(report)
                for hidden in ("example-source", "\\u0065", "\\u002565"):
                    self.assertNotIn(hidden, serialized)

        with self.subTest("non_json_backslash_paths_and_json_variants"):
            with TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                put_at(root, "package.json", '{"name":"new"}')
                put_at(root, "dev/scripts/release.ps1",
                       '$p="C:\\repos\\"+"example-source/x"\n'
                       '$p="$env:TEMP\\release\\" + "demo_agent-harness"\n')
                put_at(root, "product/parts/templates/win.js",
                       'const x = "ok"; const y = "C:\\repos\\"+"example-source/z";\n'
                       'const z = ["example-source/y", "\\u0064emo_agent-harness"];\n')
                put_at(root, "config/clean.txt",
                       '{\n'
                       '  "large": ' + '9' * 4500 + ',\n'
                       '  "other": "example-source\\u002dalternative/new",\n'
                       '  "literal": "\\\\u0065xample-source/new"\n'
                       '}\n')
                put_at(root, "dev/tests/fixtures/stream.jsonl",
                       '{"other":"example-source\\u002dalternative/new"}\n'
                       '{"hit":"\\u0065xample-source/frag"}\n'
                       '"example-source\\u002dalternative/new"\n')
                report = scan(root)
                self.assertEqual(report["state"], "blocked")
                self.assertEqual(report["findings"], [
                    {"path": "dev/scripts/release.ps1", "line": 1, "role": "script", "category": "owner"},
                    {"path": "dev/scripts/release.ps1", "line": 2, "role": "script", "category": "project"},
                    {"path": "dev/tests/fixtures/stream.jsonl", "line": 2, "role": "fixture", "category": "owner"},
                    {"path": "product/parts/templates/win.js", "line": 1, "role": "generator", "category": "owner"},
                    {"path": "product/parts/templates/win.js", "line": 2, "role": "generator", "category": "project"},
                ])
                serialized = json.dumps(report)
                for hidden in ("example-source", "demo_agent-harness", "\\u0065", "C:\\repos"):
                    self.assertNotIn(hidden, serialized)

    def test_generated_only_temporary_origin(self):
        self.put("package.json", '{"name":"new"}')
        self.put("dist/package.json", '{"name":"new","repository":"example-owner/DEMOAPP-MIGRATION"}')
        report = scan(self.root)
        self.assertEqual(report["summary"]["manifests"], 2)
        self.assertEqual(report["findings"], [
            {"path": "dist/package.json", "line": 1, "role": "manifest", "category": "temporary"}])

    def test_no_coverage_or_invalid_content_requires_review(self):
        self.assertEqual(scan(self.root)["state"], "review")
        self.put("package.json", "{}")
        self.put(".npmrc", "example-source")
        self.put("product/out.bin", "\x00binary")
        self.put("generated.js", "version https://git-lfs.github.com/spec/v1")
        report = scan(self.root)
        self.assertEqual(report["state"], "review")
        self.assertEqual(report["findings"], [])
        self.assertEqual(len(report["unsupported"]), 4)
        self.assertIn("no-valid-manifest", report["reasons"])

        with self.subTest("extended_secret_files"):
            with TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                (root / "package.json").write_text('{"name":"new"}', encoding="utf-8")
                secret_files = [
                    "id_ed25519", "id_ed25519_sk", "id_ecdsa", "id_ecdsa_sk", "id_dsa",
                    "cert.pfx", "trust.jks", "app.keystore",
                    "state.sqlite3", "state.sqlite-wal", "state.sqlite-shm", "state.sqlite-journal",
                    "state.db-wal", "state.db-shm", "state.db-journal",
                    ".pypirc", "credentials.json", ".credentials.json", ".claude/settings.local.json",
                ]
                payload = b"example-source/DEMO_AGENT-HARNESS\xff"
                for name in secret_files:
                    path = root / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(payload)
                report = scan(root)
                self.assertEqual(report["state"], "review")
                self.assertEqual(report["findings"], [])
                self.assertEqual(report["reasons"], ["uninspected-input"])
                expected_unsupported = sorted(
                    ({"path": name, "reason": "sensitive-or-oversize"} for name in secret_files),
                    key=lambda item: item["path"],
                )
                self.assertEqual(
                    sorted(report["unsupported"], key=lambda item: item["path"]),
                    expected_unsupported,
                )

    def test_cli_codes_and_git_safety(self):
        def run():
            return subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("destinations.py")),
                                   "--root", str(self.root)], capture_output=True)
        self.assertEqual(run().returncode, 1)
        self.put("package.json", '{"name":"new"}')
        self.assertEqual(run().returncode, 0)
        self.put("release/endpoint", "example-source/foo")
        self.assertEqual(run().returncode, 1)
        self.put("product/.git/config", "example-source/foo")
        result = run()
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout)["state"], "error")

    def test_symlink_rejected(self):
        self.put("package.json", '{"name":"new"}')
        try:
            (self.root / "alias").symlink_to(self.root / "package.json")
        except (OSError, NotImplementedError):
            self.skipTest("Symlinks unavailable")
        with self.assertRaises(ValueError):
            scan(self.root)
