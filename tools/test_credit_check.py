"""Local, synthetic, deliberately incomplete Pack examples for #7."""
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import credit_check


LICENSE = "Synthetic Apache fixture\n"
OWNER = "Copyright 2026 EXAMPLE-PUBLISHER"
NOTICE = f"Synthetic attribution\n{OWNER}\nApache License, Version 2.0\nTemplates included.\n"
README = f"Apache License, Version 2.0.\n\n{OWNER}\n\nLicensed under ./LICENSE with ./NOTICE\n"


class Credits(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name).resolve() / "source"
        self.pack = self.source.with_name("pack")
        self.expected = ["src/cli.ts", "templates/doc.md=product/parts/doc.md"]
        for root in (self.source, self.pack):
            self.put(root, "LICENSE", LICENSE)
            self.put(root, "NOTICE", NOTICE)
            self.put(root, "README.md", "# Intro\n\n" + README + "\n## More\n")
        self.put(self.source, "src/cli.ts", "#!/usr/bin/env node\nold()\n")
        self.put(self.source, "templates/doc.md", "# Original\n")
        self.put(self.pack, "product/parts/doc.md", "<!-- Modified by UNHARNESS -->\n# Revised\n")
        self.version("A")
        fixture = patch.object(credit_check, "LICENSE_HASH", hashlib.sha256(LICENSE.encode()).hexdigest())
        fixture.start()
        self.addCleanup(fixture.stop)

    def put(self, root, name, value):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value.encode())

    def version(self, tag):
        self.put(self.pack, "src/cli.ts", f"#!/usr/bin/env node\n// Modified by UNHARNESS\n{tag}()\n")

    def compare(self):
        return credit_check.compare(self.source, self.pack, self.expected)

    def test_recovery_keeps_credit_and_version_evidence(self):
        a = self.compare()
        self.assertEqual(a["modified_pairs"], 2)
        self.expected.reverse()
        self.version("B")
        self.assertNotEqual(a["checked_sha256"], self.compare()["checked_sha256"])
        self.version("A")
        self.assertEqual(a, self.compare())
        self.put(self.pack, "NOTICE", NOTICE.replace("\n", "\r\n") + "\r\nAdditional credits\r\n")
        self.assertEqual(self.compare()["modified_pairs"], 2)

    def test_dropped_or_replaced_credits(self):
        for name, contents in [("NOTICE", None), ("NOTICE", NOTICE.replace(OWNER, "New owner")),
                               ("NOTICE", NOTICE.split("Templates")[0]), ("LICENSE", LICENSE + "extra"),
                               ("README.md", README.replace(OWNER, "New owner")),
                               ("README.md", README.replace("./NOTICE", "./MISSING"))]:
            with self.subTest(name=name, contents=contents):
                path = self.pack / name
                original = path.read_bytes()
                if contents is None:
                    path.unlink()
                else:
                    self.put(self.pack, name, contents)
                with self.assertRaises(ValueError):
                    self.compare()
                path.write_bytes(original)

    def test_changed_source_license_and_identical_bad_copy(self):
        for root in (self.source, self.pack):
            self.put(root, "LICENSE", "unauthorized replacement")
        with self.assertRaisesRegex(ValueError, "unknown-license"):
            self.compare()

    def test_unmarked_or_empty_template_and_misplaced_marker(self):
        for value in ["", "different", "# Revised\n<!-- Modified by UNHARNESS -->",
                      "<!-- Modified by UNHARNESS -->\n", "// Modified by UNHARNESS\n# Title",
                      "# Original\n", "<!-- Modified by UNHARNESS -->\n\x00"]:
            with self.subTest(value=value):
                self.put(self.pack, "product/parts/doc.md", value)
                with self.assertRaises(ValueError):
                    self.compare()

    def test_only_verified_paths_and_nonempty_pairs(self):
        for names in ([], self.expected * 2, ["templates/doc.md"], ["src/cli.ts=../source/src/cli.ts"],
                      ["src/cli.ts=src/CLI.ts"], ["NOTICE"], ["src/cli.ts", "templates/doc.md=src/cli.ts"]):
            with self.subTest(names=names), self.assertRaises(ValueError):
                credit_check.compare(self.source, self.pack, names)
        with self.assertRaisesRegex(ValueError, "overlapping"):
            credit_check.compare(self.source, self.source, self.expected)

    def readme(self, body):
        return "Apache License, Version 2.0.\n\n" + OWNER + "\n\n" + body

    def test_source_and_pack_reference_line(self):
        variants = [
            "Licensed under ./LICENSE.old with ./NOTICE\n",
            "Licensed under ./LICENSE with ./NOTICE/other\n",
            "Licensed under ./NOTICE with ./LICENSE\n",
            "Licensed under https://example.test/./LICENSE with ./NOTICE\n",
            "Licensed under [./LICENSE](./LICENSE) with ./NOTICE\n",
            "Licensed under ./LICENSE with ./NOTICE \n",
            "Licensed under ./LICENSE with ./NOTICE\nLicensed under ./LICENSE with ./NOTICE\n",
            "Licensed under ./LICENSE with ./NOTICE\n## More\n",
        ]
        for body in variants:
            with self.subTest(body=body):
                for root in (self.source, self.pack):
                    self.put(root, "README.md", self.readme(body))
                with self.assertRaisesRegex(ValueError, "incomplete-attribution"):
                    self.compare()

    def test_reference_line_endings(self):
        known = "Licensed under ./LICENSE with ./NOTICE"
        for ending in ("\n", "\r\n", ""):
            with self.subTest(ending=ending):
                for root in (self.source, self.pack):
                    self.put(root, "README.md", self.readme(known + ending))
                self.assertEqual(self.compare()["modified_pairs"], 2)

    def test_reason_values(self):
        args = ["--source", str(self.source), "--pack", str(self.pack),
                "--changed", "src/cli.ts", "--changed", "templates/doc.md=product/parts/doc.md"]

        def run():
            out = io.StringIO()
            with patch.object(sys, "argv", ["credit_check.py", *args]), redirect_stdout(out):
                code = credit_check.main()
            return code, json.loads(out.getvalue())

        code, result = run()
        self.assertEqual((code, result["state"]), (0, "credits-match"))
        self.put(self.pack, "README.md", "# Intro\n")
        code, result = run()
        self.assertEqual((code, result["state"], result["reason"]), (1, "review", "credit-changed"))
        self.put(self.source, "README.md", self.readme("Licensed under ./LICENSE with ./NOTICE.\n"))
        self.put(self.pack, "README.md", self.readme("Licensed under ./LICENSE with ./NOTICE.\n"))
        code, result = run()
        self.assertEqual((code, result["state"], result["reason"]), (1, "review", "incomplete-attribution"))

    def test_unsupported_format_rejected_separately(self):
        for name in ("data.json", "style.css", "notes.txt", "Makefile"):
            with self.subTest(name=name):
                self.put(self.source, name, "old\n")
                self.put(self.pack, name, "# Modified by UNHARNESS\nnew\n")
                with self.assertRaisesRegex(ValueError, "^unsupported-format$"):
                    credit_check.compare(self.source, self.pack, [name])

        args = ["credit_check.py", "--source", str(self.source), "--pack", str(self.pack), "--changed", "data.json"]
        out = io.StringIO()
        with patch.object(sys, "argv", args), redirect_stdout(out):
            code = credit_check.main()
        result = json.loads(out.getvalue())
        self.assertEqual((code, result["state"], result["reason"]), (1, "review", "unsupported-format"))

    def test_shebang_extensionless_file_supported(self):
        self.put(self.source, "run", "#!/bin/sh\necho old\n")
        self.put(self.pack, "run", "#!/bin/sh\n# Modified by UNHARNESS\necho ok\n")
        self.assertEqual(credit_check.compare(self.source, self.pack, ["run"])["modified_pairs"], 1)

        self.put(self.pack, "run", "#!/bin/sh\necho unmarked\n")
        with self.assertRaisesRegex(ValueError, "^missing-change-notice-or-body$"):
            credit_check.compare(self.source, self.pack, ["run"])

    def test_extension_case_rename_and_shebang_unsupported(self):
        self.put(self.source, "SCRIPT.PY", "x = 1\n")
        self.put(self.pack, "SCRIPT.PY", "# Modified by UNHARNESS\nx = 2\n")
        self.assertEqual(credit_check.compare(self.source, self.pack, ["SCRIPT.PY"])["modified_pairs"], 1)
        self.put(self.pack, "SCRIPT.PY", "x = 2\n")
        with self.assertRaisesRegex(ValueError, "^missing-change-notice-or-body$"):
            credit_check.compare(self.source, self.pack, ["SCRIPT.PY"])

        self.put(self.source, "DATA.JSON", '{"a": 1}\n')
        self.put(self.pack, "DATA.JSON", '// Modified by UNHARNESS\n{"a": 2}\n')
        with self.assertRaisesRegex(ValueError, "^unsupported-format$"):
            credit_check.compare(self.source, self.pack, ["DATA.JSON"])

        self.put(self.source, "src/mod.py", "x = 1\n")
        self.put(self.pack, "out/mod.json", '// Modified by UNHARNESS\n{"a": 2}\n')
        with self.assertRaisesRegex(ValueError, "^unsupported-format$"):
            credit_check.compare(self.source, self.pack, ["src/mod.py=out/mod.json"])

        self.put(self.source, "cfg.json", '{"a": 1}\n')
        self.put(self.pack, "cfg.json", '#!/usr/bin/env node\n// Modified by UNHARNESS\n{"a": 2}\n')
        with self.assertRaisesRegex(ValueError, "^unsupported-format$"):
            credit_check.compare(self.source, self.pack, ["cfg.json"])

    def test_invalid_layout(self):
        (self.pack / ".git").mkdir()
        with self.assertRaises(ValueError):
            self.compare()

    def test_links_in_unrelated_subtree_also_rejected(self):
        try:
            (self.pack / "unsafe").symlink_to(self.source, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("Symlinks unavailable")
        with self.assertRaisesRegex(ValueError, "alias-or-link"):
            self.compare()

    def test_cli_fails_closed_without_copying_paths_or_text(self):
        args = [sys.executable, "-B", str(Path(__file__).with_name("credit_check.py")),
                "--source", str(self.source), "--pack", str(self.pack)]
        self.assertEqual(subprocess.run(args, capture_output=True).returncode, 2)
        # The subprocess uses the actual Apache license hash and must reject the fixture.
        result = subprocess.run(args + ["--changed", "src/cli.ts"], capture_output=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)["state"], "review")
        self.assertNotIn(str(self.source).encode(), result.stdout)
        self.assertNotIn(LICENSE.encode(), result.stdout)


if __name__ == "__main__":
    unittest.main()
