"""Local, synthetic, deliberately incomplete Pack examples for #7."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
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

    def test_alias_credit_references_rejected_and_exact_forms_preserved(self):
        base = f"Apache License, Version 2.0.\n\n{OWNER}\n\n"
        for line in [
            "Licensed under ./LICENSE.old with ./NOTICE.bak\n",
            "Licensed under ./LICENSE.old with ./NOTICE\n",
            "Licensed under ./LICENSE with ./NOTICE.bak\n",
            "See [](./LICENSE) and [](./NOTICE).\n",
            "See [ ](./LICENSE) and ./NOTICE.\n",
            "Terms $x% ./LICENSE and ./NOTICE y$ apply.\n",
            "“./LICENSE”.old and ./NOTICE\n",
            "$$\n% ./LICENSE ./NOTICE\n$$\n",
            "[\U00013441](./LICENSE) and ./NOTICE.\n",
            "[&#x13442;](./LICENSE) and ./NOTICE.\n",
            "[&nbsp;](./LICENSE) and ./NOTICE.\n",
            "[<br>](./LICENSE) and ./NOTICE.\n",
            "[&#8203;](./LICENSE) and ./NOTICE.\n",
            "[\u3164](./LICENSE) and ./NOTICE.\n",
            "[![&nbsp;](img)](./LICENSE) and ./NOTICE.\n",
            "# _x\n./LICENSE_ and ./NOTICE\n",
            "_x\n> ./LICENSE_ and ./NOTICE\n",
            "See [![](img)](./LICENSE) and ./NOTICE.\n",
            "See [./LICENSE](./LICENSE.old) and [./NOTICE](./NOTICE.bak).\n",
            "See [`./LICENSE`](./LICENSE.old) and `./NOTICE`.\n",
            "See [./LICENSE][ref] and ./NOTICE.\n",
            "<!-- ./LICENSE ./NOTICE -->\n",
            "<!-- ./LICENSE --> and ./NOTICE\n",
            "See [l](./LICENSE%2Eold) and [n](./NOTICE%2Ebak).\n",
            "See ./LICENSE&#46;old and ./NOTICE&#46;bak.\n",
            "See ./LICENSE+old and ./NOTICE+old.\n",
            "See ./LICENSE,old and ./NOTICE,old.\n",
            "See ./LICENSE=old and ./NOTICE=old.\n",
            "See ./LICENSE(old) and ./NOTICE(old).\n",
            "See [l](<./LICENSE old>) and [n](<./NOTICE old>).\n",
            "See [ ./LICENSE ][ref] and ./NOTICE.\n[ref]: ./LICENSE.old\n",
            "See [ ./LICENSE\n](./LICENSE.old) and ./NOTICE.\n",
            "See [ ./LICENSE\n](./LICENSE) and ./NOTICE.\n",
            "See [ ./LICENSE and ./NOTICE\n",
            "See <./LICENSE and ./NOTICE\n",
            "See sub+./LICENSE and sub+./NOTICE.\n",
            "See ./LICENSE/./NOTICE.\n",
            "Licensed under ../LICENSE with ./NOTICE\n",
            "Licensed under sub/./LICENSE with ./NOTICE\n",
            "Licensed under ./LICENSE-old with ./NOTICE\n",
            "Licensed under ./LICENSE/other with ./NOTICE\n",
            "See [LICENSE](./LICENSE.) and [NOTICE](./NOTICE).\n",
            "See ./LICENSE~ and ./NOTICE~.\n",
            "See ./LICENSE?raw=1 and ./NOTICE#top.\n",
            'See <a href="./LICENSE.old">./LICENSE</a> and ./NOTICE.\n',
            "See **./LICENSE**.old and ./NOTICE.\n",
            "See ./LICENSE**.old** and ./NOTICE.\n",
            "See ./LICENSE~~.old~~ and ./NOTICE.\n",
            "See `./LICENSE`.old and ./NOTICE.\n",
            "See sub/`./LICENSE` and ./NOTICE.\n",
            "See <./LICENSE>.old and ./NOTICE.\n",
            "See ./LICENSE<b>.old</b> and ./NOTICE.\n",
            "See ./LICENSE<!-- x -->.old and ./NOTICE.\n",
            'See ./LICENSE"old" and ./NOTICE.\n',
            "See ./LICENSE'old and ./NOTICE.\n",
            "See ./LICENSE).old and ./NOTICE.\n",
            "See ./LICENSE*.old and ./NOTICE.\n",
            "See ./LICENSE\uff0eold and ./NOTICE.\n",
            "See ./LICENSE\u2010old and ./NOTICE.\n",
            "See ./LICENSE\u200b.old and ./NOTICE.\n",
            'See [l](./LICENSE.old "a) ./LICENSE b") and ./NOTICE.\n',
            "[l]: ./LICENSE\n[n]: ./NOTICE\n",
            "[see [ ./LICENSE ]( ./LICENSE.old )] and ./NOTICE.\n",
            "./LICENSE旧と./NOTICEを参照\n",
            "See **`./LICENSE`**.old and ./NOTICE.\n",
            "See `./LICENSE`.**old** and ./NOTICE.\n",
            "See `./LICENSE`*.old and ./NOTICE.\n",
            "See `./LICENSE`..old and ./NOTICE.\n",
            "(" * 4000 + "./LICENSE" + ")" * 4000 + " ./NOTICE\n",
            "See [./LICENSE] and [./NOTICE].\n\n[./LICENSE]: ./LICENSE.old\n[./NOTICE]: ./NOTICE.bak\n",
            'See [l](./LICENSE.old\n"./LICENSE") and ./NOTICE.\n',
            'See [l](./LICENSE(old) "./LICENSE") and ./NOTICE.\n',
            'See [l](./LICENSE.old "a\\") ./LICENSE ") and ./NOTICE.\n',
            "See [l](./LICENSE.old (a\\) ./LICENSE b)) and ./NOTICE.\n",
            "See [a\\](./LICENSE) b](./LICENSE.old) and ./NOTICE.\n",
            "See [`x](./LICENSE) `](./LICENSE.old) and ./NOTICE.\n",
            "See [[l](./LICENSE.old)](./LICENSE) and ./NOTICE.\n",
            "[l]:\n./LICENSE\n[n]:\n./NOTICE\n",
            '[l]: ./LICENSE.old\n"./LICENSE"\n[n]: ./NOTICE.bak\n"./NOTICE"\n',
            "> [l]: ./LICENSE\n> [n]: ./NOTICE\n",
            "- [l]: ./LICENSE\n- [n]: ./NOTICE\n",
            "[![x](./LICENSE)](./LICENSE.old) and ./NOTICE.\n",
            "![./LICENSE](https://example.invalid/b) and ./NOTICE.\n",
            "[![./LICENSE](./LICENSE.old)](https://example.invalid/p) and ./NOTICE.\n",
            '![badge](https://example.invalid/b "./LICENSE") and ./NOTICE.\n',
            "See ./LICENSE_ and ./NOTICE.\n",
            "See ./LICENSE* and ./NOTICE.\n",
            "See [terms <!-- ](./LICENSE) [n](./NOTICE) --> ./LICENSE.old and ./NOTICE.bak\n",
            "See [x <b title='](./LICENSE) [n](./NOTICE) '> ./LICENSE.old and ./NOTICE.bak\n",
            "See [![terms <!-- ](https://example.invalid/b)](./LICENSE) [n](./NOTICE) --> ./LICENSE.old and ./NOTICE.bak\n",
            "See ./LICENSE._ and ./NOTICE.\n",
            "See ./LICENSE.* and ./NOTICE.\n",
            "~~~ ./LICENSE ./NOTICE\nSee ./LICENSE.old and ./NOTICE.bak\n~~~\n",
            "~~~~ ./LICENSE ./NOTICE\nSee ./LICENSE.old and ./NOTICE.bak\n~~~~\n",
            "> ~~~ ./LICENSE ./NOTICE\n> See ./LICENSE.old and ./NOTICE.bak\n> ~~~\n",
            "See ./LICENSE.old and ./NOTICE.bak\n~~~ ./LICENSE ./NOTICE\n~~~\n",
            "| Files |\n|---|\n| ./LICENSE.old ./NOTICE.bak | ./LICENSE | ./NOTICE |\n",
            "| Files |\n:-:\n| ./LICENSE.old ./NOTICE.bak | ./LICENSE | ./NOTICE |\n",
            "| Files |\n:--\n| ./LICENSE.old ./NOTICE.bak | ./LICENSE | ./NOTICE |\n",
            "> | Files |\n> :-:\n> | ./LICENSE.old ./NOTICE.bak | ./LICENSE | ./NOTICE |\n",
            "_参照 ./LICENSE_と./NOTICE を参照\n",
            "- _x\n- ./LICENSE_\n- ./NOTICE\n",
            "| A | B | C |\n|---|---|---|\n| _x | ./LICENSE_ | ./NOTICE |\n",
        ]:
            with self.subTest(rejected=line):
                for root in (self.source, self.pack):
                    self.put(root, "README.md", "# Intro\n\n" + base + line + "\n## More\n")
                with self.assertRaisesRegex(ValueError, "incomplete-attribution"):
                    self.compare()
        for line in [
            "See [LICENSE](./LICENSE) and [NOTICE](./NOTICE).\n",
            'See [LICENSE](./LICENSE "Apache 2.0") and [NOTICE](<./NOTICE>).\n',
            "See <./LICENSE> and <./NOTICE>.\n",
            "(see ./LICENSE and ./NOTICE.)\n",
            "**See ./LICENSE and ./NOTICE.**\n",
            '"_./LICENSE_" and "_./NOTICE_"\n',
            "__./LICENSE__ and __./NOTICE__\n",
            "~~./LICENSE~~ and ~~./NOTICE~~\n",
            "./LICENSEと./NOTICEを参照\n",
            "詳細は./LICENSE、./NOTICE\n",
            "See:./LICENSE and See:./NOTICE\n",
            "./LICENSE! ./NOTICE?\n",
            "./LICENSE... ./NOTICE...\n",
            "See ./LICENSE. Also see ./NOTICE.\n",
            "Files: `./LICENSE`, `./NOTICE`.\n",
            "[Note] See ./LICENSE and ./NOTICE.\n",
            "***./LICENSE*** and ***./NOTICE***\n",
            'See [LICENSE](./LICENSE "Apache License (2.0)") and [NOTICE](./NOTICE).\n',
            "[see ./LICENSE and ./NOTICE]\n",
            "./LICENSE|./NOTICE\n",
            "./LICENSE!! ./NOTICE?\n",
            "See ./LICENSE and ./NOTICE.\n\n[other]: https://example.invalid\n",
            "See ``./LICENSE`` and ``./NOTICE``.\n",
            "See [`LICENSE`](./LICENSE) and [`NOTICE`](./NOTICE).\n",
            "[![badge](img)](./LICENSE) and ./NOTICE.\n",
            "[![badge](https://example.invalid/b)](https://example.invalid/p) ./LICENSE ./NOTICE\n",
            "See [Apache\nLicense](./LICENSE) and [Notice](./NOTICE).\n",
            "See <https://example.invalid><br>./LICENSE and ./NOTICE.\n",
            "ライセンス：./LICENSEおよび./NOTICE\u3000参照\n",
            "[LICENSE](./LICENSE)/[NOTICE](./NOTICE)\n",
            "See ./LICENSE's terms and ./NOTICE's text.\n",
            "**Licensed under ./LICENSE with ./NOTICE**\n",
            "_Licensed under ./LICENSE with ./NOTICE_\n",
            "**See [LICENSE](./LICENSE) and [NOTICE](./NOTICE)**\n",
            "**License: ./LICENSE** and **Notice: ./NOTICE**\n",
            "~~See ./LICENSE and ./NOTICE~~\n",
            "| License | Notice |\n|---|---|\n| ./LICENSE | ./NOTICE |\n",
            "詳細は./LICENSEと./NOTICEです。\n",
            "./LICENSEまたは./NOTICE\n",
            "./LICENSE及び./NOTICE\n",
            "**./LICENSE**と**./NOTICE**を参照\n",
            "| Files |\n:-:\n| ./LICENSE |\n| ./NOTICE |\n",
        ]:
            with self.subTest(accepted=line):
                for root in (self.source, self.pack):
                    self.put(root, "README.md", "# Intro\n\n" + base + line + "\n## More\n")
                self.assertEqual(self.compare()["modified_pairs"], 2)
        with self.subTest("pack_only_alias_ref_def"):
            head = "# Intro\n\n" + base + "See [./LICENSE] and [./NOTICE].\n"
            self.put(self.source, "README.md", head + "\n## More\n")
            self.put(self.pack, "README.md", head + "\n[./LICENSE]: ./LICENSE.old\n[./NOTICE]: ./NOTICE.bak\n\n## More\n")
            with self.assertRaises(ValueError):
                self.compare()
        with self.subTest("pack_commented_after_alias"):
            self.put(self.source, "README.md", "# Intro\n\n" + README + "\n## More\n")
            self.put(self.pack, "README.md",
                     "# Intro\n\n" + README.replace("./NOTICE", "./NOTICE.bak")
                     + "\n<!--\n" + README + "-->\n\n## More\n")
            with self.assertRaises(ValueError):
                self.compare()

    def test_hidden_html_cannot_supply_an_attribution_paragraph(self):
        aliases = "./LICENSE.old and ./NOTICE.bak\n\n"
        for start, end in (
            ("<?test", "?>"), ("<![CDATA[", "]]>"), ("<!X", ">"),
            ("<ScRiPt type='text/plain'>", "</SCRIPT>"), ("<style>", "</style>"),
            ("<template>", "</template>"), ("<textarea>", "</textarea>"),
            ("<template><template></template>", "</template>"),
            ("<!--", "-->"),
        ):
            hidden = aliases + start + "\n" + README + end + "\n"
            for both in (True, False):
                with self.subTest(start=start, both=both):
                    self.put(self.source, "README.md", hidden if both else README)
                    self.put(self.pack, "README.md", hidden)
                    with self.assertRaisesRegex(ValueError, "incomplete-attribution"):
                        self.compare()
            with self.subTest(closed=start):
                for root in (self.source, self.pack):
                    self.put(root, "README.md", start + "\n" + end + "\n\n" + README)
                self.assertEqual(self.compare()["modified_pairs"], 2)

    def test_ambiguous_markup_before_credits_requires_review(self):
        for prefix in (
            '<template title="</template>">', "<template>\n`</template>`",
            "<!-->\n<template>\n-->", "`<!--`\n<template>\n`-->`",
            "`<?`\n<script>\n?>", "<script><!--<script></script>",
            "<div hidden>", '<div style="display:none">', "<iframe>", "<noembed>",
            "<noframes>", '<div title="', "<template>\n<!-- </template> -->",
            "<script>\n<style>\n</script>", "<section hidden>",
            "- a\n\n  ```\n  x\n```\n\n```\n<!--\n```",
            "- a\n\n  ~~~\n  x\n~~~\n\n~~~\n<script>\n~~~",
            "- a\n\n  ~~~\n  x\n~~~\n\n~~~\n<div data-x hidden>\n~~~",
            "`<!--` <details> -->", r"\<!-- <details> -->",
            "`<!--` <template> -->", r'\`<div title=">" hidden>\`',
            "- a\n  ```\n````mermaid\naccDescr {\n```",
            "- a\n  ~~~\n~~~~mermaid\naccDescr {\n~~~",
            '- a\n  ~~~\n<div\ntitle="a"hidden>\n~~~',
            '<p align="center">Demo</p>\n`<video>` element',
            '<details><summary>Intro</summary></details>\n`<canvas>` element',
            r"\`<div popover>\`", "<p>Demo</p>\n`<div/hidden>`",
            "- item\n    <svg><desc>", "- item\n    <audio>",
            "<p>Demo</p>\n`<<div hidden>`",
            "- a\n  ```\n  x\n```", "1. a\n   ```sh\n   npm i\n```",
            "- a\n  ~~~\nx\n  ~~~", "- a\n  ~~~\n  <div popover>\n  ~~~",
            "<p>Demo</p>\n`<progress>` element",
            "<p>Demo</p>\n`<meter>`", "<p>Demo</p>\n`<option>`",
            "<p>Demo</p>\n    <progress>", "<p>Demo</p>\n```\n<progress>\n```",
            "<p>Demo</p>\n```sh\ncat <<div\nhidden>\n```",
            "<p>Demo</p>\n```sh\ncat <<div\nstyle='display:none'>\n```",
            "<p>Demo</p>\n`Map<string, hidden>`",
            "<p>Demo</p>\n`a<div< hidden>`",
            "<p>Demo</p>\n<https://example.invalid/hidden>",
            "<p>Demo</p>\n<https://example.invalid/popover>",
            "<p>Demo</p>\n```sh\ncat <<EOF\nhidden\nEOF\n```",
            "<p>Demo</p>\n```sh\ncat <<div\n< hidden>\n```",
            "<p>Demo</p>\n```sh\ncat <<div\n```\nhidden>",
            "<template>\n</template>\n`Map<string, hidden>`",
            "<template></template>\n<https://example.invalid/hidden>",
            "<title></title>\n```sh\ncat <<div\n```\nhidden>",
            "- a\n    <div>\n    ```\n    cat <<b\n    ```\nhidden>",
            "<!-- x --> <https://example.invalid/hidden>",
            "<!-- x --> `Map<string, hidden>`",
            "<?x?><https://example.invalid/hidden>",
            "<!X><https://example.invalid/hidden>",
            "<![CDATA[x]]><https://example.invalid/hidden>",
            "<!-- x\n --> `Map<string, hidden>`",
            "<p>Demo</p>\n```text\n\nexample\n```",
            "<!x\n```mermaid\n>", "<!doctype html\n~~~\n>",
            'Intro <a href="./LICENSE.old">docs',
            "<A HREF='./NOTICE.bak'>docs", '<a href="./LICENSE.old"/>',
            'Intro <a href="./LICENSE.old">docs\\</a>',
            "- item\n    <select>", "- item\n    <object>",
            "- a\n  ```\n<!--\n```", "1. a\n   ```\n<!--\n```",
            "<p>\n```\n<!--\n```\n</p>", "<p>\n```html\n<details>\n```\n</p>",
            "<details>\n\n    </details>", "<details>\n\n`</details>`",
            "<details>\n\n\\</details>", "Use `a`<details>`b`",
            "```text", "~~~", "  ````\n```", "```mermaid\naccDescr {",
            "<!--->\n```\n-->", "```\n~~~", "$$", "<details hidden>",
            '<p style="display:none">', '<a title="<template>">',
            "<template>\n\n```\n</template>\n```",
            "<title>\n\n~~~\n</title>\n~~~",
            "<details>", "<details><details></details>",
            "<template>\n\n    </template>", "<template>\n\n\t</template>",
            "<template><template>\n\n    </template>\n</template>",
            "- item\n\n  <!-- a\n\n-->", "1. item\n\n   <!-- a\n\n-->",
            "- item\n\n  <!-- a\n-->", "<!-- a\n\n-->",
        ):
            hidden = "./LICENSE.old and ./NOTICE.bak\n\n" + prefix + "\n" + README
            for both in (True, False):
                with self.subTest(prefix=prefix, both=both):
                    self.put(self.source, "README.md", hidden if both else README)
                    self.put(self.pack, "README.md", hidden)
                    with self.assertRaisesRegex(ValueError, "incomplete-attribution"):
                        self.compare()
        for prefix in ('<p align="center"><img src="badge.png" alt="badge"></p>',
                       'Intro <a href="./guide">guide</a>',
                       '<a name="intro"></a>', '<details><summary>Intro</summary></details>',
                       '<kbd>Enter</kbd>', '`<div>`', '`ut run <file>`',
                       '```ts\nArray<string>\n```', '~~~html\n<template>\n~~~~',
                       '# Intro <!-- omit in toc -->', '  <!-- note -->', '<!-- <b>note</b> -->',
                       "`ut run <in> <out>`", "`Map<string, number>`", "`</div>`",
                       "1. a\n\n    ```html\n    <div>\n    ```", "    <div>",
                       "1. job\n   ```sh\n   psql < schema.sql\n   ```",
                       "Run:\n```sh\nsort < in.txt\n```", "`Promise<Array<string>>`",
                       "`Map<K, V[]>`", "`Record<string, string | null>`", "`f<T extends X>`",
                       "Run:\n```sh\necho a > b\n```", "`x => y` and `Map<K, V>`",
                       "- item\n  ```sh\n  cat <<EOF\n  EOF\n  ```",
                       "<!-- Intro -->", "<https://example.invalid>", "Intro<br />",
                       "2 < 3", "<?test ?>", "<!-- Intro\ncontinued -->"):
            with self.subTest(visible=prefix):
                for root in (self.source, self.pack):
                    self.put(root, "README.md", prefix + "\n\n" + README)
                self.assertEqual(self.compare()["modified_pairs"], 2)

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
