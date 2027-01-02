# All pull request identifiers and revisions in this exercise are synthetic.
"""Real version pairs, synthetic provenance, clocks and event IDs. No live approvals."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import review_records
from review_records import append, evidence, export_all

BASE = "2d13b2aeb201cda0f2b2555ad638bbd25935d3ce"
V67 = BASE, "88b599e688f366d5acf8f3fbce1b97ab0d7b443c", "3c738246c8a724d340c7f886be4923374fc7e837"
B83 = "a6444f852ce273efe943ce2d01406b76c490e293"
OLD83 = B83, "aca8e96aa3d845b76990af207b71c46383d2e313", "4362c5c874795e7fd232cb90d95522dd0dd9cf42"
V83 = B83, "15e9ea374842aa96951ebaf7f7e723006f8cc490", "4970a9b9b1c5f59b95b28e79ff4adba14e4dd0f4"
OLD86 = BASE, "54a430bfc20062be71043e5f87385403f29d3512", "bc08d37f535c55f7f03dc16665670bed933af878"
V86 = BASE, "81d67850c98c25d288a4cb9b3c3dbb0aaa722d6d", "faa76c5fd27882bf103fecab675cbff58521ccdd"


def decision(n=1, pr=86, version=V86, **changes):
    base, head, tree = version
    return dict(pr=pr, base=base, head=head, tree=tree, family="Claude", id=str(n),
                at=f"2020-01-01T00:00:{n:02}Z", result="pass", kind="external",
                independent=True, verified=True, source=f"fixture/{n}") | changes


class Records(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def add(self, *rows):
        for row in rows:
            append(self.root, row["pr"], row)

    def check(self, expected, pr=86, version=V86, writers=("Codex",)):
        data = evidence(self.root, pr, *version, writers)
        self.assertEqual(any(r.get("verified") and r["result"] == "pass" for r in data["verdicts"]), expected)
        return data["verdicts"]

    def test_86_new_tree_needs_fresh_approval(self):
        self.add(decision(version=OLD86))
        self.check(True, version=OLD86)
        self.check(False)
        self.add(decision(2))
        self.check(True)

    def test_83_both_returns_survive(self):
        for n, version in enumerate((OLD83, V83), 1):
            self.add(decision(n, 83, version, family="Codex", result="reject"))
        rows = self.check(False, 83, V83, ("Claude",))
        self.assertEqual([r["head"] for r in rows], [OLD83[1], V83[1]])

    def test_resolution_is_bound_to_active_writer_and_exact_revision(self):
        original = decision(version=OLD86, result="reject")
        note = decision(2, family="Claude Code", result="resolved", independent=False, resolves=["1"])
        self.add(note, original, note)  # Arrival order and redelivery do not change the result.
        authors = ["Codex", "Claude"]
        rows = self.check(False, writers=authors)
        self.assertEqual([(r["result"], r["verified"]) for r in rows], [("resolved", True), ("reject", True)])
        for writers in ([], ["Codex"], ["Claude", "unknown"]):
            self.assertFalse(self.check(False, writers=writers)[0]["verified"])
        for i in range(3):
            other = V86[:i] + ("a" * 40,) + V86[i + 1:]
            self.assertFalse(self.check(False, version=other, writers=authors)[0]["verified"])
        self.add(decision(3, result="withdrawn", withdraws="2"))
        self.assertFalse(self.check(False, writers=authors)[0]["verified"])

    def test_resolution_cannot_approve_removals_or_name_invalid_objections(self):
        for pr, changes in enumerate((dict(resolves=[]), dict(resolves=["2"]), dict(resolves=["1", "missing"]),
                                      dict(resolves="1"), dict(resolves=["1", "1"]), dict(independent=True),
                                      dict(kind="check"), dict(removals=["test_a"]), dict(result="pass")), 1):
            with self.subTest(changes=changes):
                self.add(decision(1, pr, version=OLD86, result="reject"),
                         decision(2, pr, result="resolved", independent=False, resolves=["1"]) | changes)
                self.assertEqual(self.check(False, pr, writers=["Claude"]), [{"pr": pr}])

    def test_67_green_ci_then_return_arrives_before_approval(self):
        self.add(decision(3, 67, V67, family="AG", result="reject"),
                 decision(1, 67, V67, family="AG"), decision(2, 67, V67, kind="check"))
        self.assertEqual(len(self.check(False, 67, V67)), 2)

    def test_each_version_component(self):
        self.add(decision(kind="github"))
        self.check(True)
        for i in range(3):
            self.check(False, version=V86[:i] + ("a" * 40,) + V86[i+1:])

    def test_writers(self):
        self.add(decision())
        self.check(False, writers=(" CLAUDE ",))
        self.check(False, writers=())

    def test_family_aliases(self):
        self.add(decision())
        for name in ("Claude Code", "Anthropic Claude", "unlisted"):
            with self.subTest(name=name):
                self.check(False, writers=("Codex", name))

    def test_ag_alias(self):
        self.add(decision(family="AG"))
        self.check(False, writers=("Antigravity",))
        self.check(True)

    def test_alias_across_decisions(self):
        self.add(decision(result="reject"), decision(2, family="Claude Code"))
        rows = self.check(True)
        self.assertEqual(rows[0]["family"], rows[1]["family"])

    def test_unknown_reviewer(self):
        self.add(decision(family="unlisted"))
        self.check(False)
        self.add(decision(2, family="unlisted", result="reject"))
        self.assertEqual(self.check(False)[1]["result"], "reject")

    def test_independence(self):
        self.add(decision(independent=False))
        self.check(False)

    def test_timezone_required(self):
        self.add(decision(at="2020-01-01T00:00:01"))
        self.assertEqual(self.check(False), [{"pr": 86}])

    def test_reject_verification_preserved(self):
        self.add(decision(result="reject"), decision(2, result="reject", verified=False))
        self.assertEqual([r["verified"] for r in self.check(False)], [True, False])

    def test_checks_and_untrusted_sources(self):
        self.add(decision(kind="check"))
        self.check(False)
        self.add(decision(3, verified=False))
        self.check(False)
        self.add(decision(4, source=" "))
        self.assertEqual(self.check(False), [{"pr": 86}])

    def test_reverse_withdrawal_and_replay(self):
        self.add(decision(2, result="withdrawn", withdraws="1"))
        self.check(False)
        self.add(decision(), decision())
        self.assertEqual(len(self.check(False)), 2)
        self.add(decision(3))
        self.check(True)

    def test_invalid_withdrawal_holds_pr(self):
        for pr, change in enumerate(({"tree": "a" * 40}, {"family": "AG"}, {"kind": "github"},
                                     {"at": decision()["at"]}, {"verified": False}), 1):
            with self.subTest(change=change):
                self.add(decision(pr=pr), decision(2, pr, result="withdrawn", withdraws="1", **change))
                self.assertEqual(self.check(False, pr), [{"pr": pr}])

    def test_old_withdrawal_does_not_cancel_new_approval(self):
        self.add(decision(version=OLD86), decision(2),
                 decision(3, version=OLD86, result="withdrawn", withdraws="1"))
        self.check(True)

    def test_conflict(self):
        self.add(decision(result="reject"), decision())
        self.assertEqual(self.check(False), [{"pr": 86}])

    def test_concurrent_append(self):
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda n: append(self.root, 86, decision(n)), [1, 2, 1, 3]))
        self.assertEqual(sum(results), 3)
        self.assertEqual(len(self.check(True)), 3)

    def test_torn_line_is_local(self):
        self.add(decision(), decision(1, 67, V67))
        with (self.root / "86.jsonl").open("ab") as f:
            f.write(b'{"pr":')
        self.assertEqual(self.check(False), [{"pr": 86}])
        with self.assertRaises(ValueError):
            self.add(decision(2))
        self.check(True, 67, V67)

    def report(self, *rows):
        return {"pulls": [dict(pr=pr, base=v[0], head=v[1], tree=v[2]) for pr, v in rows]}

    def test_all_pull_requests_from_one_report(self):
        self.add(decision(), decision(pr=67, version=V67), decision(pr=83, version=V83))
        data = export_all(self.root, self.report((86, V86), (67, V67), (83, V83)),
                          {"86": ["Codex"], "67": ["Claude"], "83": "Codex"})
        self.assertEqual({r["pr"]: r["verified"] for r in data["verdicts"]}, {86: True, 67: False, 83: False})
        self.assertEqual({n: w["complete"] for n, w in data["writers"].items()},
                         {"86": True, "67": True, "83": False})
        self.assertFalse(export_all(self.root, self.report((86, V86)), {})["writers"]["86"]["complete"])

    def test_conflicted_and_broken_pull_requests_stay_local(self):
        self.add(decision(), decision(2, result="reject"), decision(pr=67, version=V67))
        (self.root / "83.jsonl").write_bytes(b"broken")
        data = export_all(self.root, self.report((86, V86[:2] + (None,)), (67, V67), (83, V83)),
                          dict.fromkeys(("86", "67", "83"), ["Codex"]))
        self.assertEqual([(r["pr"], r.get("result"), r.get("verified")) for r in data["verdicts"]],
                         [(86, "pass", False), (86, "reject", True), (67, "pass", True), (83, None, None)])

    def test_export_report_command(self):
        self.add(decision())
        report, writers = self.root / "report.json", self.root / "writers.json"
        report.write_text(json.dumps(self.report((86, V86))), "utf-8-sig")
        writers.write_text('{"86": ["Codex"]}', "utf8")
        run = [sys.executable, "-B", review_records.__file__, str(self.root)]
        command = ["export-report", str(report), "--writers", str(writers)]
        done = subprocess.run([*run, "all", *command], capture_output=True, check=True)
        self.assertEqual(json.loads(done.stdout), evidence(self.root, 86, *V86, ["Codex"]))
        for wrong in (["86", *command], ["all", "export", *V86]):
            self.assertEqual(subprocess.run([*run, *wrong], capture_output=True).returncode, 2)
        writers.write_text('{"86": ["Codex"], "86": []}', "utf8")
        self.assertNotEqual(subprocess.run([*run, "all", *command], capture_output=True).returncode, 0)

    def declare(self, n=50, families=("Codex",), head=V86[1], **changes):
        row = dict(pr=86, id=f"w{n}", kind="writers", head=head, families=families, complete=True,
                   verified=True, at=f"2020-01-01T00:00:{n:02}Z", source=f"fixture/w{n}") | changes
        self.add(row)

    def authors(self, expected, writers=None):
        named = () if writers is None else (writers,)
        data = evidence(self.root, 86, *V86, *named)
        self.assertEqual(data["writers"]["86"]["complete"], expected)
        if named:
            self.check(expected, writers=writers)
        else:
            self.assertEqual(any(r.get("verified") for r in data["verdicts"]), expected)
        return data["writers"]["86"]["families"]

    def test_recorded_writers_replace_the_hand_written_list(self):
        self.add(decision())
        self.declare()
        self.declare(51, ["OpenAI Codex"])
        self.assertEqual(self.authors(True), ["codex"])
        self.authors(True, ["codex"])
        data = export_all(self.root, self.report((86, V86)), {})
        self.assertTrue(data["writers"]["86"]["complete"])

    def test_unsettled_writers_hold(self):
        cases = {"old head": [dict(head=OLD86[1])], "unverified": [dict(verified=False)],
                 "incomplete": [dict(complete=False)], "unknown": [dict(families=["unlisted"])],
                 "empty": [dict(families=[])], "disagree": [{}, dict(families=["AG"])]}
        for name, rows in cases.items():
            with self.subTest(name), TemporaryDirectory() as folder:
                self.root = Path(folder)
                self.add(decision())
                for n, row in enumerate(rows, 50):
                    self.declare(n, **row)
                self.authors(False)
                self.authors(False, ["Codex"])  # The command line cannot override the journal.

    def test_command_line_disagreement_holds(self):
        self.add(decision())
        self.declare()
        self.assertEqual(self.authors(False, ["Antigravity"]), ["antigravity", "codex"])

    def test_withdrawn_writers_hold_until_declared_again(self):
        self.add(decision())
        self.declare(52)
        self.declare(50)
        self.declare(53, withdraws="w52")
        self.authors(False)  # The earlier duplicate does not stand in.
        self.declare(54, ["Codex", "AG"])
        self.assertEqual(self.authors(True), ["antigravity", "codex"])

    def test_another_pull_requests_writers_stay_its_own(self):
        self.add(decision(), decision(2, pr=83, version=V83))
        self.declare()
        data = export_all(self.root, self.report((86, V86), (83, V83)), {})
        self.assertEqual(data["writers"], {"86": {"families": ["codex"], "complete": True},
                                           "83": {"families": [], "complete": False}})

    def test_invalid_writers_rows_hold_the_pull_request(self):
        for changes in (dict(withdraws="missing"), dict(head="abc"), dict(complete="yes"),
                        dict(families="Codex"), dict(id="1")):
            with self.subTest(changes), TemporaryDirectory() as folder:
                self.root = Path(folder)
                self.add(decision())
                self.declare(**changes)
                self.assertEqual(self.check(False), [{"pr": 86}])

    def test_an_unusable_list_holds_only_its_pull_request(self):
        self.add(decision(), decision(2, pr=83, version=V83))
        self.declare()
        report = self.report((86, V86), (83, V83))
        for bad in ("Claude", {"families": ["Codex", "Claude"], "complete": True}, None, 123, True, [],
                    [123], [None], [""], ["   "], [True], [{"a": 1}], ["Codex", ""]):
            with self.subTest(bad=bad):
                data = export_all(self.root, report, {"86": bad, "83": ["Codex"]})
                self.assertEqual({n: row["complete"] for n, row in data["writers"].items()},
                                 {"86": False, "83": True})
                self.assertEqual({r["pr"]: r["verified"] for r in data["verdicts"]}, {86: False, 83: True})
        for empty in ([""], ["  "], []):
            with self.subTest(command_line=empty):
                self.authors(False, empty)

    def test_unusable_tables_and_reports_are_refused_with_a_reason(self):
        good = self.report((86, V86))
        row, = good["pulls"]
        for writers in (["Codex"], None, "Codex", {"#86": ["Claude"]}, {"086": ["Claude"]}, {86: ["Claude"]}):
            with self.subTest(writers=writers), self.assertRaisesRegex(ValueError, "writers"):
                export_all(self.root, good, writers)
        for report in ([], {}, dict(pulls=None), dict(pulls={"86": row}), dict(pulls=["x"]),
                       dict(pulls=[row, row]), *(dict(pulls=[row | {"pr": n}]) for n in (None, "86", True, 0))):
            with self.subTest(report=report), self.assertRaisesRegex(ValueError, "report"):
                export_all(self.root, report, {})

    def test_a_broken_version_in_the_report_holds_only_its_pull_request(self):
        self.add(decision(), decision(2, pr=83, version=V83))
        self.declare()
        row, other = self.report((86, V86), (83, V83))["pulls"]
        missing = [{k: v for k, v in row.items() if k != key} for key in ("base", "head", "tree")]
        wrong = [row | {key: value} for key in ("base", "head", "tree") for value in ("abc", 1, "")]
        for bad in missing + wrong + [row | {"base": None}, row | {"head": None}]:
            with self.subTest(bad=bad):
                data = export_all(self.root, dict(pulls=[bad, other]), {"83": ["Codex"]})
                self.assertFalse(data["writers"]["86"]["complete"])
                self.assertEqual(data["verdicts"][0], {"pr": 86})
                self.assertTrue(data["verdicts"][1]["verified"])

    def test_no_record_passes_a_pull_request_without_a_tree(self):
        zeros = V86[:2] + ("0" * 40,)
        self.add(decision(version=zeros), decision(2, version=zeros, result="reject"))
        self.declare()
        data = export_all(self.root, self.report((86, V86[:2] + (None,))), {})
        self.assertEqual({r["result"]: r["verified"] for r in data["verdicts"]}, {"pass": False, "reject": True})

    def test_a_withdrawal_needs_no_families(self):
        self.add(decision())
        self.declare(50)
        self.add(dict(pr=86, id="w9", kind="writers", head=V86[1], verified=True, withdraws="w50",
                      at="2020-01-01T00:00:51Z", source="fixture/w9"))
        self.authors(False)


class MarkdownIntegrity(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write_md(self, name="claude-review.md", *, pr=86, version=V86, verdict="PASS",
                 family="Claude", comp_body="Component check ok.", compo_body="Composition check ok.",
                 bom=False, extra_preamble="", comp_heading="## Component", compo_heading="## Composition",
                 raw_bytes=None):
        base, head, tree = version
        if raw_bytes is None:
            text = (
                f"# PR #{pr} {verdict}\n"
                f"Reviewer: {family}\n"
                f"base: {base}\n"
                f"head: {head}\n"
                f"tree: {tree}\n"
                f"{extra_preamble}\n"
                f"{comp_heading}\n"
                f"{comp_body}\n\n"
                f"{compo_heading}\n"
                f"{compo_body}\n"
            )
            raw_bytes = (b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8")
        path = self.root / name
        path.write_bytes(raw_bytes)
        import hashlib
        return path, hashlib.sha256(raw_bytes).hexdigest()

    def md_row(self, sha, *, name="claude-review.md", comp_frag="Component", compo_frag="Composition",
               pr=86, version=V86, **changes):
        base, head, tree = version
        row = dict(
            pr=pr, base=base, head=head, tree=tree, family="Claude", id="md1",
            at="2020-01-01T00:00:01Z", result="pass", kind="external",
            independent=True, verified=True, source=name, source_sha256=sha,
            component=f"{name}#{comp_frag}", composition=f"{name}#{compo_frag}",
        ) | changes
        return row

    def assertPlainValueError(self, pattern, fn):
        with self.assertRaises(ValueError) as ctx:
            fn()
        self.assertIs(type(ctx.exception), ValueError)
        self.assertRegex(str(ctx.exception), pattern)

    def test_valid_markdown_with_bom_and_html_anchors(self):
        _, sha = self.write_md(
            bom=True,
            comp_heading='<a id="sec-comp"></a>\n## Component Check',
            compo_heading='<a name="sec-compo"></a>\n## Composition Check',
        )
        row = self.md_row(sha, comp_frag="sec-comp", compo_frag="sec-compo")
        self.assertTrue(append(self.root, 86, row))
        review_records.verify_journal_markdown(self.root, 86)
        data = evidence(self.root, 86, *V86, ["Codex"])
        self.assertTrue(data["verdicts"][0]["verified"])

    def test_unhashed_markdown_refused_on_append_without_creating_journal(self):
        self.write_md()
        row = self.md_row("0" * 64)
        del row["source_sha256"]
        self.assertPlainValueError("unhashed review markdown", lambda: append(self.root, 86, row))
        self.assertFalse((self.root / "86.jsonl").exists())

    def test_withdrawn_legacy_markdown_ref_allowed_without_sha(self):
        row = decision(
            1, result="withdrawn", withdraws="0", source="fixture/old",
            component="codex-old.md#sec-a", composition="codex-old.md#sec-b",
        )
        self.assertTrue(append(self.root, 86, row))

    def test_invalid_source_sha256_and_cross_field_rules(self):
        self.write_md()
        bad_non_md = decision(source="fixture/1", source_sha256="a" * 64)
        self.assertPlainValueError("source_sha256 requires a markdown source", lambda: append(self.root, 86, bad_non_md))
        bad_section = decision(source="fixture/1", component="a.md#sec")
        self.assertPlainValueError("section markdown requires markdown source", lambda: append(self.root, 86, bad_section))
        for bad_sha in ("abc", "A" * 64, 123, None, "a" * 63):
            with self.subTest(bad_sha=bad_sha):
                self.assertPlainValueError("invalid source_sha256", lambda: append(self.root, 86, self.md_row(bad_sha)))

    def test_path_escape_and_cross_file_sections_refused(self):
        _, sha = self.write_md()
        for bad_source in ("../evil.md", "sub/evil.md", "a.md#frag", ".hidden.md", "a..b.md", "a\\b.md"):
            with self.subTest(bad_source=bad_source):
                self.assertPlainValueError(
                    "review markdown path escapes ledger",
                    lambda: append(self.root, 86, self.md_row(sha, name=bad_source)),
                )
        cross = self.md_row(sha, component="other.md#Component")
        self.assertPlainValueError("review markdown path escapes ledger", lambda: append(self.root, 86, cross))
        multi_hash = self.md_row(sha, component="claude-review.md#a#b")
        self.assertPlainValueError("review markdown path escapes ledger", lambda: append(self.root, 86, multi_hash))

    def test_missing_empty_invalid_utf8_and_tampered_markdown(self):
        self.assertPlainValueError("missing review markdown", lambda: append(self.root, 86, self.md_row("0" * 64)))
        _, sha = self.write_md(raw_bytes=b"   \n\t\n")
        self.assertPlainValueError("empty review markdown", lambda: append(self.root, 86, self.md_row(sha)))
        _, sha = self.write_md(raw_bytes=b"\xff\xfe\x00invalid")
        self.assertPlainValueError("invalid utf-8 in review markdown", lambda: append(self.root, 86, self.md_row(sha)))

        path, sha = self.write_md()
        self.assertTrue(append(self.root, 86, self.md_row(sha)))
        # Tamper 1 byte.
        path.write_bytes(path.read_bytes() + b"!")
        self.assertPlainValueError("review markdown hash mismatch", lambda: review_records.verify_journal_markdown(self.root, 86))
        self.assertEqual(evidence(self.root, 86, *V86, ["Codex"])["verdicts"], [{"pr": 86}])
        # Delete file.
        path.unlink()
        self.assertPlainValueError("missing review markdown", lambda: review_records.verify_journal_markdown(self.root, 86))
        self.assertEqual(evidence(self.root, 86, *V86, ["Codex"])["verdicts"], [{"pr": 86}])

    def test_symlink_or_junction_refused_without_skip(self):
        import os
        import stat
        from unittest.mock import patch

        with TemporaryDirectory() as outside_dir:
            outside = Path(outside_dir) / "outside.md"
            base, head, tree = V86
            outside.write_text(
                f"# PR #86 PASS\nReviewer: Claude\nbase: {base}\nhead: {head}\ntree: {tree}\n"
                "## Component\nOk.\n## Composition\nOk.\n",
                encoding="utf-8",
            )
            import hashlib
            sha = hashlib.sha256(outside.read_bytes()).hexdigest()
            link = self.root / "linked.md"
            used_mock = False
            try:
                link.symlink_to(outside)
            except OSError:
                used_mock = True
                import _winapi
                jdir = self.root / "jdir.md"
                _winapi.CreateJunction(outside_dir, str(jdir))
                link.write_bytes(outside.read_bytes())

            row = self.md_row(sha, name="linked.md")
            if not used_mock:
                self.assertPlainValueError("review markdown symlink refused", lambda: append(self.root, 86, row))
            else:
                orig_is_symlink = Path.is_symlink
                orig_lstat = os.lstat

                def fake_is_symlink(self_path):
                    if self_path.name == "linked.md":
                        return True
                    return orig_is_symlink(self_path)

                class FakeStat:
                    def __init__(self, real):
                        self._real = real
                        self.st_mode = stat.S_IFLNK | 0o777
                        self.st_dev = real.st_dev
                        self.st_ino = real.st_ino

                def fake_lstat(path):
                    if Path(path).name == "linked.md":
                        return FakeStat(orig_lstat(path))
                    return orig_lstat(path)

                with patch.object(Path, "is_symlink", fake_is_symlink), patch("os.lstat", fake_lstat):
                    self.assertPlainValueError("review markdown symlink refused", lambda: append(self.root, 86, row))
                # Also test junction detection directly on the created junction.
                jdir = self.root / "jdir.md"
                if hasattr(jdir, "is_junction"):
                    self.assertTrue(jdir.is_junction())
                self.assertPlainValueError(
                    "review markdown symlink refused",
                    lambda: append(self.root, 86, self.md_row(sha, name="jdir.md")),
                )

    def test_sections_missing_empty_or_same_refused(self):
        _, sha = self.write_md(comp_body="   \n<a id='empty'></a>\n")
        self.assertPlainValueError("review markdown section missing or empty", lambda: append(self.root, 86, self.md_row(sha)))

        _, sha = self.write_md(comp_heading='<a id="a1"></a>\n<a id="a2"></a>\n## Shared')
        self.assertPlainValueError(
            "review markdown sections must be distinct",
            lambda: append(self.root, 86, self.md_row(sha, comp_frag="a1", compo_frag="a2")),
        )
        self.assertPlainValueError(
            "review markdown sections must be distinct",
            lambda: append(self.root, 86, self.md_row(sha, comp_frag="Component", compo_frag="component")),
        )

    def test_metadata_mismatches_refused(self):
        cases = [
            ("wrong pr", dict(pr=99), {}, "review markdown pr mismatch"),
            ("wrong verdict", dict(verdict="REJECT"), {}, "review markdown result mismatch"),
            ("contradicting verdict", dict(extra_preamble="Decision: REJECT"), {}, "review markdown result mismatch"),
            ("wrong family", dict(family="Codex"), {}, "review markdown family mismatch"),
            ("missing family", dict(family="unknown-label"), {}, "review markdown family mismatch"),
            ("wrong head", dict(version=(V86[0], "0" * 40, V86[2])), {}, "review markdown head mismatch"),
            ("wrong tree", dict(version=(V86[0], V86[1], "0" * 40)), {}, "review markdown tree mismatch"),
            ("wrong base", dict(version=("0" * 40, V86[1], V86[2])), {}, "review markdown base mismatch"),
        ]
        for label, md_kw, row_kw, expected_err in cases:
            with self.subTest(label=label):
                _, sha = self.write_md(**md_kw)
                self.assertPlainValueError(
                    expected_err,
                    lambda: append(self.root, 86, self.md_row(sha, **row_kw)),
                )

    def test_writers_markdown_allows_missing_head_but_checks_hash(self):
        _, sha = self.write_md(raw_bytes=b"Writer list without head sha.\n")
        wrow = dict(
            pr=86, id="w1", kind="writers", head=V86[1], families=["Codex"],
            complete=True, verified=True, at="2020-01-01T00:00:00Z",
            source="claude-review.md", source_sha256=sha,
        )
        # writers rows do not require head SHA text inside the markdown body.
        self.assertTrue(append(self.root, 86, wrow))
        path = self.root / "claude-review.md"
        # Read-time tamper detection for writers rows with source_sha256 still holds.
        path.write_bytes(path.read_bytes() + b"!")
        self.assertPlainValueError(
            "review markdown hash mismatch",
            lambda: review_records.verify_journal_markdown(self.root, 86),
        )
        self.assertEqual(evidence(self.root, 86, *V86, ["Codex"])["verdicts"], [{"pr": 86}])

    def test_overlapping_sections_refused(self):
        base, head, tree = V86
        header = (
            f"# PR #86 PASS\nReviewer: Claude\nbase: {base}\nhead: {head}\ntree: {tree}\n\n"
        )
        import hashlib
        cases = [
            (
                "consecutive_anchors_without_heading",
                header + '<a id="a1"></a>\n<a id="a2"></a>\nBody for both.\n',
                "a1", "a2", "review markdown section missing or empty",
            ),
            (
                "empty_anchor_before_next_anchor_body",
                header + '<a id="a1"></a>\n\n<a id="a2"></a>\nReal body here.\n',
                "a1", "a2", "review markdown section missing or empty",
            ),
            (
                "anchor_inside_heading_section",
                header + '## Component\n<a id="a2"></a>\nShared body.\n',
                "Component", "a2", "review markdown sections must be distinct",
            ),
        ]
        for label, text, f1, f2, err in cases:
            with self.subTest(label=label):
                _, sha = self.write_md(raw_bytes=text.encode("utf-8"))
                self.assertPlainValueError(
                    err,
                    lambda: append(self.root, 86, self.md_row(sha, comp_frag=f1, compo_frag=f2)),
                )

    def test_non_substantive_sections_and_fenced_headings_refused(self):
        for label, body in (
            ("html_comment_single", "<!-- comment only -->"),
            ("html_comment_multi", "<!-- start\nstill comment\nend -->"),
            ("hr_dashes", "---"),
            ("hr_stars", "***"),
            ("subheading_only", "### Subheading without body"),
        ):
            with self.subTest(label=label):
                _, sha = self.write_md(comp_body=body)
                self.assertPlainValueError(
                    "review markdown section missing or empty",
                    lambda: append(self.root, 86, self.md_row(sha)),
                )
        # Headings inside code fences must be ignored.
        _, sha = self.write_md(
            comp_heading="## Component",
            comp_body="```markdown\n## Composition\nFake section\n```",
            compo_heading="~~~markdown\n## FakeCompo\n~~~",
            compo_body="Not real.",
        )
        self.assertPlainValueError(
            "review markdown section missing or empty",
            lambda: append(self.root, 86, self.md_row(sha, comp_frag="Component", compo_frag="FakeCompo")),
        )
        # Sub-heading WITH substantive body text below it IS valid.
        _, sha_ok = self.write_md(comp_body="### Subheading\nActual verification details.")
        self.assertTrue(append(self.root, 86, self.md_row(sha_ok)))

    def test_comment_hidden_fences_are_not_section_body(self):
        for label, body in (
            ("backticks", "<!--\n```\nhidden\n```\n-->"),
            ("tildes", "<!--\n~~~text\nhidden\n~~~\n-->"),
            ("opened_after_closed_comment", "<!-- a --> <!--\n```\nhidden\n```\n-->"),
            ("fence_never_closed", "<!--\n```\nhidden\n-->"),
        ):
            for section in ("comp_body", "compo_body"):
                with self.subTest(label=label, section=section):
                    _, sha = self.write_md(**{section: body})
                    self.assertPlainValueError(
                        "review markdown section missing or empty",
                        lambda: append(self.root, 86, self.md_row(sha)),
                    )
                    self.assertFalse((self.root / "86.jsonl").exists())

    def test_visible_body_around_comments_and_fences_accepted(self):
        for n, (label, body) in enumerate((
            ("fence_only", "```\nvisible\n```"),
            ("fence_after_comment", "<!--\n```\nhidden\n```\n-->\n```\nvisible\n```"),
            ("body_after_comment", "<!--\n```\nhidden\n```\n-->\nVisible."),
            ("body_after_unclosed_hidden_fence", "<!--\n```\n-->\nVisible."),
            ("comment_open_inside_fence", "```html\n<!--\n```"),
            ("comment_pair_inside_fence", "~~~\n<!-- shown -->\n~~~"),
        )):
            with self.subTest(label=label):
                _, sha = self.write_md(comp_body=body)
                self.assertTrue(append(self.root, 86, self.md_row(sha, id=f"ok-{n}")))

    def test_comment_markers_shown_as_code_hide_no_fence(self):
        for n, (label, body) in enumerate((
            ("inline_then_commented_fence", "記号 `<!--` を確認した。\n\n```html\n<!-- a -->\n```\n\n終わりは `-->`。"),
            ("inline_then_closing_fence", "`<!--`\n```\n-->\n```\n`-->`"),
            ("inline_then_fence_only_text", "`<!--`\n```\nvisible\n```"),
            ("inline_across_lines", "a `code\n<b <!-- c` d\n```\nvisible\n```"),
            ("indented_markers", "    <!--\n```\nvisible\n```\n    -->"),
            ("tab_indented_marker", "\t<!--\n~~~\nvisible\n~~~\n\t-->"),
            ("other_fence_marker_inside_fence", "<!--\n```\n-->\n```\n~~~"),
            ("indented_marker_after_tag_in_comment", "<!--\n```\n<div>\n-->\n    <!--"),
            ("indented_marker_after_reclosed_comment",
             "<!--\n```\n<!-- a --> <!--\n<!-- a -->\n    <!--"),
            ("marker_in_paragraph_text", "x <!--\n```\n-->\n```\n`-->`"),
            ("fence_after_paragraph_comment", "<!-- a --> <!--\nx <!--\n-->\n```\nvisible\n```"),
            ("escaped_backtick_before_paragraph_comment", "<!-- a --> <!--\n\\`<!--`\n-->\n```\nvisible\n```"),
            ("fences_after_reopened_comment", "<!-- ` --> ` <!--\n```\n-->\n```\n<!-- a -->"),
            ("indented_marker_after_commented_fence", "<!--\n```\n-->\n    <!--"),
        )):
            # An unclosed marker also hides the next heading, so these only fit the last section.
            last_only = label not in ("inline_then_commented_fence", "inline_then_closing_fence",
                                      "indented_markers", "tab_indented_marker")
            for section in ("compo_body",) if last_only else ("comp_body", "compo_body"):
                with self.subTest(label=label, section=section):
                    _, sha = self.write_md(**{section: body})
                    self.assertTrue(append(self.root, 86, self.md_row(sha, id=f"{section}-{n}")))

    def test_indented_comment_continuing_a_paragraph_is_not_body(self):
        _, sha = self.write_md(comp_body="<a id='x'></a>\n    <!-- hidden -->")
        self.assertPlainValueError(
            "review markdown section missing or empty",
            lambda: append(self.root, 86, self.md_row(sha)),
        )
        self.assertFalse((self.root / "86.jsonl").exists())

    def test_indented_marker_after_reopened_comment_is_not_body(self):
        _, sha = self.write_md(compo_body="<!-- a --> <!--\n```\n-->\n    <!--")
        self.assertPlainValueError(
            "review markdown section missing or empty",
            lambda: append(self.root, 86, self.md_row(sha)),
        )
        self.assertFalse((self.root / "86.jsonl").exists())

    def test_real_comments_near_code_markers_still_hide_fences(self):
        # Some of these show a stray backtick or tag, so only the fence itself is checked.
        for label, body in (
            ("backtick_in_comment", "<!-- ` -->\n<!--\n```\nhidden\n```\n-->"),
            ("unclosed_backtick_after_comment", "<!-- ` --> <!-- `\n```\nhidden\n```\n-->"),
            ("reopened_on_the_same_line", "<!-- a --> ` <!--\n```\nhidden\n```\n-->"),
            ("reopened_past_a_paragraph_closer", "<!-- a --> <!--\n-->\n```\nhidden\n```"),
            ("backticks_around_block_comment", "`\n<!--\n```\nhidden\n```\n-->\n`"),
            ("inside_html_block", "<div>\n`<!--`\n```\nhidden\n```\n-->"),
            ("indented_in_html_block", "<div>\n    <!--\n```\nhidden\n```\n-->"),
        ):
            with self.subTest(label=label):
                lines = body.splitlines()
                mask, _, _, hidden = review_records._scan_code(lines)
                idx = lines.index("hidden")
                self.assertTrue(not mask[idx] or idx in hidden)

    def test_md_detection_suffix_variants_refused(self):
        for bad in ("r.md のとおり", "r.md)", "r.md?x", "r.md%23a", "r.md.", "r.md:ads"):
            with self.subTest(bad=bad):
                self.assertTrue(review_records.is_md_ref(bad))
                row = decision(source=bad)
                self.assertPlainValueError(
                    "review markdown path escapes ledger",
                    lambda: append(self.root, 86, row),
                )

    def test_preamble_contradictions_and_prev_prefix_and_family_note(self):
        # Contradicting PR number between H1 and explicit PR line.
        _, sha = self.write_md(pr=99, extra_preamble="対象 PR: #86\n")
        self.assertPlainValueError("review markdown pr mismatch", lambda: append(self.root, 86, self.md_row(sha)))

        # Multiple contradicting head SHAs.
        _, sha = self.write_md(extra_preamble=f"head: {'1' * 40}\n")
        self.assertPlainValueError("review markdown head mismatch", lambda: append(self.root, 86, self.md_row(sha)))

        # Previous-version lines and parenthetical family note accepted.
        _, sha_ok = self.write_md(
            family="Claude（Antigravity とは別系列）",
            extra_preamble=f"前版の判定: REJECT\n前版 head: {'2' * 40}\n",
        )
        self.assertTrue(append(self.root, 86, self.md_row(sha_ok)))

    def test_resolved_unhashed_refused_and_legacy_mismatch_refused(self):
        self.write_md()
        res_row = self.md_row("0" * 64, result="resolved", independent=False, resolves=["rej1"])
        del res_row["source_sha256"]
        self.assertPlainValueError("unhashed review markdown", lambda: append(self.root, 86, res_row))

        # Legacy unhashed row written directly into journal with wrong verdict / wrong PR.
        for label, md_kw, expected_err in (
            ("legacy_verdict", dict(verdict="REJECT"), "review markdown result mismatch"),
            ("legacy_pr", dict(pr=99), "review markdown pr mismatch"),
        ):
            with self.subTest(label=label):
                self.write_md(**md_kw)
                legacy_row = self.md_row("0" * 64)
                del legacy_row["source_sha256"]
                (self.root / "86.jsonl").write_bytes(review_records.encode(legacy_row))
                self.assertPlainValueError(
                    expected_err,
                    lambda: review_records.verify_journal_markdown(self.root, 86),
                )

    def test_reject_without_format_or_hash_is_preserved(self):
        path, sha = self.write_md(raw_bytes=b"Short rejection note without headers or sections.\n")
        rej_no_sha = self.md_row(sha, id="rej1", result="reject")
        del rej_no_sha["source_sha256"]
        self.assertTrue(append(self.root, 86, rej_no_sha))
        # If source_sha256 IS provided on reject, mismatch is still refused.
        rej_bad_sha = self.md_row("0" * 64, id="rej2", result="reject")
        self.assertPlainValueError("review markdown hash mismatch", lambda: append(self.root, 86, rej_bad_sha))
        # Path escape on reject is still refused.
        rej_escape = self.md_row(sha, id="rej3", result="reject", name="../escape.md")
        self.assertPlainValueError("review markdown path escapes ledger", lambda: append(self.root, 86, rej_escape))
        review_records.verify_journal_markdown(self.root, 86)

    def test_html_comment_wrapped_sections_and_metadata_ignored(self):
        base, head, tree = V86
        header = (
            f"# PR #86\n判定: PASS\n査読系列: Claude\n"
            f"base: {base}\nhead: {head}\ntree: {tree}\n\n"
        )
        # Comment-wrapped sections must be completely invisible.
        commented_sections = (
            header + "<!--\n## Component\nbody 1\n## Composition\nbody 2\n-->\n"
        )
        _, sha = self.write_md(raw_bytes=commented_sections.encode("utf-8"))
        self.assertPlainValueError(
            "review markdown section missing or empty",
            lambda: append(self.root, 86, self.md_row(sha)),
        )
        # Comment-wrapped base metadata must be ignored -> missing.
        commented_base = (
            f"# PR #86\n判定: PASS\n査読系列: Claude\n"
            f"<!-- base: {base} -->\nhead: {head}\ntree: {tree}\n\n"
            "## Component\nbody 1\n## Composition\nbody 2\n"
        )
        _, sha = self.write_md(raw_bytes=commented_base.encode("utf-8"))
        self.assertPlainValueError(
            "review markdown base missing",
            lambda: append(self.root, 86, self.md_row(sha)),
        )
        # Comment-wrapped verdict metadata must be ignored -> missing.
        commented_verdict = (
            f"# PR #86\n<!-- 判定: PASS -->\n査読系列: Claude\n"
            f"base: {base}\nhead: {head}\ntree: {tree}\n\n"
            "## Component\nbody 1\n## Composition\nbody 2\n"
        )
        _, sha = self.write_md(raw_bytes=commented_verdict.encode("utf-8"))
        self.assertPlainValueError(
            "review markdown result missing",
            lambda: append(self.root, 86, self.md_row(sha)),
        )

    def test_verdict_parenthetical_note_accepted(self):
        base, head, tree = V86
        for verdict_line in ("判定: PASS（前回の指摘は解消）", "判定: PASS (previous resolved)"):
            with self.subTest(verdict_line=verdict_line):
                text = (
                    f"# PR #86\n{verdict_line}\n査読系列: Claude\n"
                    f"base: {base}\nhead: {head}\ntree: {tree}\n\n"
                    "## Component\nComp details.\n\n## Composition\nCompo details.\n"
                )
                _, sha = self.write_md(raw_bytes=text.encode("utf-8"))
                row = self.md_row(sha, id=f"ok-{abs(hash(verdict_line))}")
                self.assertTrue(append(self.root, 86, row))

    def test_single_metadata_field_missing_refused(self):
        base, head, tree = V86
        body = "\n## Component\nComp details.\n\n## Composition\nCompo details.\n"
        cases = [
            ("missing_pr", f"判定: PASS\n査読系列: Claude\nbase: {base}\nhead: {head}\ntree: {tree}\n" + body,
             "review markdown pr missing"),
            ("missing_base", f"# PR #86\n判定: PASS\n査読系列: Claude\nhead: {head}\ntree: {tree}\n" + body,
             "review markdown base missing"),
            ("missing_head", f"# PR #86\n判定: PASS\n査読系列: Claude\nbase: {base}\ntree: {tree}\n" + body,
             "review markdown head missing"),
            ("missing_tree", f"# PR #86\n判定: PASS\n査読系列: Claude\nbase: {base}\nhead: {head}\n" + body,
             "review markdown tree missing"),
            ("missing_verdict", f"# PR #86\n査読系列: Claude\nbase: {base}\nhead: {head}\ntree: {tree}\n" + body,
             "review markdown result missing"),
            ("missing_family", f"# PR #86\n判定: PASS\nbase: {base}\nhead: {head}\ntree: {tree}\n" + body,
             "review markdown family missing"),
        ]
        for label, text, expected_err in cases:
            with self.subTest(label=label):
                _, sha = self.write_md(raw_bytes=text.encode("utf-8"))
                self.assertPlainValueError(
                    expected_err,
                    lambda: append(self.root, 86, self.md_row(sha)),
                )

    def test_withdrawn_unformatted_legacy_pass_does_not_block_new_pass(self):
        # Legacy pass pointing to an unformatted markdown file.
        self.write_md(name="old-legacy.md", raw_bytes=b"Legacy freeform note without sections.\n")
        legacy = self.md_row("0" * 64, id="old1", name="old-legacy.md", at="2020-01-01T00:00:00Z")
        del legacy["source_sha256"]
        withdrawn = dict(
            pr=86, id="wd1", base=V86[0], head=V86[1], tree=V86[2],
            family="Claude", independent=True, kind="external",
            at="2020-01-01T01:00:00Z", source="example/withdraw/1",
            verified=True, result="withdrawn", withdraws="old1",
        )
        # Valid hashed pass for the same version after withdrawing legacy row.
        _, sha_ok = self.write_md(name="new-pass.md")
        new_pass = self.md_row(sha_ok, id="new1", name="new-pass.md", at="2020-01-01T02:00:00Z")
        journal = self.root / "86.jsonl"
        journal.write_bytes(
            review_records.encode(legacy) + review_records.encode(withdrawn) + review_records.encode(new_pass)
        )
        review_records.verify_journal_markdown(self.root, 86, current=V86)
        ev = evidence(self.root, 86, *V86, ["Codex"])
        verdicts = {v["id"]: v for v in ev["verdicts"]}
        self.assertFalse(verdicts["old1"]["verified"])
        self.assertTrue(verdicts["new1"]["verified"])


class StartedAt(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def assertPlainValueError(self, pattern, fn):
        with self.assertRaises(ValueError) as ctx:
            fn()
        self.assertIs(type(ctx.exception), ValueError)
        self.assertRegex(str(ctx.exception), pattern)

    def test_duration_seconds_valid_absent_and_invalid(self):
        self.assertIsNone(review_records.duration_seconds(decision()))
        same_tz = decision(started_at="2020-01-01T00:00:00Z", at="2020-01-01T00:05:30Z")
        dur = review_records.duration_seconds(same_tz)
        self.assertIs(type(dur), float)
        self.assertEqual(dur, 330.0)

        diff_tz = decision(started_at="2020-01-01T08:45:00+09:00", at="2020-01-01T00:00:00Z")
        self.assertEqual(review_records.duration_seconds(diff_tz), 900.0)

        cross_tz = decision(started_at="2019-12-31T19:00:00-05:00", at="2020-01-01T09:10:00+09:00")
        self.assertEqual(review_records.duration_seconds(cross_tz), 600.0)

        zero_same = decision(started_at="2020-01-01T00:00:01Z", at="2020-01-01T00:00:01Z")
        self.assertEqual(review_records.duration_seconds(zero_same), 0.0)

        zero_diff = decision(started_at="2020-01-01T09:00:01+09:00", at="2020-01-01T00:00:01Z")
        self.assertEqual(review_records.duration_seconds(zero_diff), 0.0)

        frac_at = decision(started_at="2020-01-01T00:00:01Z", at="2020-01-01T00:00:01.500000Z")
        self.assertEqual(review_records.duration_seconds(frac_at), 0.5)

        for bad_row in (None, "str", [], 123):
            with self.subTest(bad_row=bad_row):
                self.assertIsNone(review_records.duration_seconds(bad_row))

        bad_cases = (
            dict(started_at=None),
            dict(started_at=True),
            dict(started_at=123),
            dict(started_at=""),
            dict(started_at=" 2020-01-01T00:00:00Z"),
            dict(started_at="2020-01-01T00:00:00"),
            dict(started_at="2020-01-01T00:00:00.123Z"),
            dict(started_at="2020-01-01T00:00:00+00:00:00.9"),
            dict(started_at="2020-01-01T00:59:59+00:60"),
            dict(started_at="2020-01-01X00:00:00Z"),
            dict(started_at="0001-01-01T00:00:00+00:01", at="0001-01-01T00:00:00Z"),
            dict(started_at="9999-12-31T23:59:59-00:01", at="9999-12-31T23:59:59Z"),
            dict(started_at="2020-01-01T00:00:02Z", at="2020-01-01T00:00:01Z"),
            dict(started_at="2020-01-01T00:00:02Z", at="2020-01-01T00:00:01.500000Z"),
            dict(started_at="2020-01-01T00:00:00Z", at="2020-01-01T00:00:01"),
            dict(started_at="2020-01-01T00:00:00Z", at="not-a-date"),
        )
        for changes in bad_cases:
            with self.subTest(changes=changes):
                self.assertIsNone(review_records.duration_seconds(decision(**changes)))

        no_at = decision(started_at="2020-01-01T00:00:00Z")
        del no_at["at"]
        self.assertIsNone(review_records.duration_seconds(no_at))

    def test_append_refuses_invalid_started_at_without_creating_journal(self):
        bad_started_cases = [
            dict(started_at=None),
            dict(started_at=123),
            dict(started_at=1.5),
            dict(started_at=True),
            dict(started_at=[]),
            dict(started_at={}),
            dict(started_at=""),
            dict(started_at=" 2020-01-01T00:00:00Z"),
            dict(started_at="2020-01-01T00:00:00Z "),
            dict(started_at="not-a-date"),
            dict(started_at="2020-01-01T00:00:00"),
            dict(started_at="2020-01-01T00:00:00.123Z"),
            dict(started_at="2020-01-01T00:00:00.500000+00:00:00.9"),
            dict(started_at="2020-01-01T00:00:00+00:00:00.9"),
            dict(started_at="2020-01-01T00:59:59+00:60", at="2020-01-01T00:00:02Z"),
            dict(started_at="2020-01-01X00:00:01Z", at="2020-01-01T00:00:02Z"),
            dict(started_at="2020-02-30T00:00:00Z"),
            dict(started_at="0001-01-01T00:00:00+00:01", at="0001-01-01T00:00:00Z"),
            dict(started_at="9999-12-31T23:59:59-00:01", at="9999-12-31T23:59:59Z"),
        ]
        for changes in bad_started_cases:
            with self.subTest(changes=changes):
                row = decision(**changes)
                self.assertPlainValueError("invalid started_at", lambda: append(self.root, 86, row))
                self.assertFalse((self.root / "86.jsonl").exists())

        after_cases = [
            dict(started_at="2020-01-01T00:00:02Z", at="2020-01-01T00:00:01Z"),
            dict(started_at="2020-01-01T09:00:02+09:00", at="2020-01-01T00:00:01Z"),
            dict(started_at="2020-01-01T00:00:02Z", at="2020-01-01T00:00:01.500000Z"),
        ]
        for changes in after_cases:
            with self.subTest(changes=changes):
                row = decision(**changes)
                self.assertPlainValueError("started_at after at", lambda: append(self.root, 86, row))
                self.assertFalse((self.root / "86.jsonl").exists())

        bad_at_cases = [
            (dict(started_at="2020-01-01T00:00:00Z", at="2020-01-01T00:00:01"), "missing time zone in at"),
            (dict(started_at="2020-01-01T00:00:00Z", at="not-a-date"), "invalid at"),
            (dict(started_at="0001-01-01T00:00:00Z", at="0001-01-01T00:00:00+00:01"), "invalid at"),
        ]
        for changes, pattern in bad_at_cases:
            with self.subTest(changes=changes):
                row = decision(**changes)
                self.assertPlainValueError(pattern, lambda: append(self.root, 86, row))
                self.assertFalse((self.root / "86.jsonl").exists())

        no_at = decision(started_at="2020-01-01T00:00:00Z")
        del no_at["at"]
        self.assertPlainValueError("missing at", lambda: append(self.root, 86, no_at))
        self.assertFalse((self.root / "86.jsonl").exists())

        writers_bad = dict(
            pr=86, id="w1", kind="writers", head=V86[1], families=["Codex"],
            complete=True, verified=True, at="2020-01-01T00:00:10Z",
            started_at="2020-01-01T00:00:20Z", source="fixture/w1",
        )
        self.assertPlainValueError("started_at after at", lambda: append(self.root, 86, writers_bad))
        self.assertFalse((self.root / "86.jsonl").exists())

        withdrawn_bad = decision(
            2, result="withdrawn", withdraws="1",
            at="2020-01-01T00:00:10Z", started_at="2020-01-01T00:00:11Z",
        )
        self.assertPlainValueError("started_at after at", lambda: append(self.root, 86, withdrawn_bad))
        self.assertFalse((self.root / "86.jsonl").exists())

    def test_reconcile_and_merge_evidence_tolerate_invalid_started_at(self):
        from datetime import datetime, timezone
        import merge_evidence

        now = datetime(2020, 1, 2, 0, 0, 0, tzinfo=timezone.utc)
        writers_row = dict(
            pr=86, id="w1", kind="writers", head=V86[1], families=["Codex"],
            complete=True, verified=True, at="2020-01-01T00:00:00Z", source="fixture/w1",
        )
        valid_pass = decision(
            1, at="2020-01-01T00:00:10Z",
            repository="owner/repo", mission="red-team", revoked=False,
            component="notes/comp-1", composition="notes/compo-1",
            expires="2020-01-10T00:00:00Z",
        )
        legacy_rows = [
            decision(2, kind="check", at="2020-01-01T00:00:12Z", started_at=True),
            decision(3, version=OLD86, at="2020-01-01T00:00:01Z", repository="owner/repo",
                     started_at="2020-01-01T00:00:01.500000+00:00:00.9"),
            decision(4, version=OLD86, at="2020-01-01T00:00:02Z", repository="owner/repo",
                     started_at="2020-01-01T00:00:05Z"),
        ]
        lines = [review_records.encode(r) for r in (writers_row, valid_pass, *legacy_rows)]
        (self.root / "86.jsonl").write_bytes(b"".join(lines))

        verdicts, authors, complete = review_records.reconcile(lines, 86, V86, set(), root=self.root)
        self.assertTrue(complete)
        self.assertEqual(authors, {"codex"})
        by_id = {v["id"]: v for v in verdicts}
        self.assertTrue(by_id["1"]["verified"])
        for bad in legacy_rows:
            self.assertIsNone(review_records.duration_seconds(bad))

        ev = evidence(self.root, 86, *V86)
        self.assertTrue(ev["writers"]["86"]["complete"])
        self.assertTrue(any(v["id"] == "1" and v["verified"] for v in ev["verdicts"]))
        merge_evidence.check_review(ev, "owner/repo", 86, now, directory=self.root, current=V86)

    def test_valid_started_at_accepted_and_preserved(self):
        r1 = decision(1, started_at="2020-01-01T08:50:00+09:00", at="2020-01-01T00:00:01Z")
        r2 = decision(2, family="AG", started_at="2020-01-01T00:00:02Z", at="2020-01-01T00:00:02Z")
        r3 = decision(3, family="AG", started_at="2020-01-01T00:00:03Z", at="2020-01-01T00:00:03.500000Z")
        self.assertTrue(append(self.root, 86, r1))
        self.assertTrue(append(self.root, 86, r2))
        self.assertTrue(append(self.root, 86, r3))
        data = evidence(self.root, 86, *V86, ["Codex"])
        by_id = {v["id"]: v for v in data["verdicts"]}
        self.assertEqual(by_id["1"]["started_at"], "2020-01-01T08:50:00+09:00")
        self.assertEqual(review_records.duration_seconds(by_id["1"]), 601.0)
        self.assertEqual(by_id["2"]["started_at"], "2020-01-01T00:00:02Z")
        self.assertEqual(review_records.duration_seconds(by_id["2"]), 0.0)
        self.assertEqual(review_records.duration_seconds(by_id["3"]), 0.5)
        self.assertTrue(by_id["1"]["verified"])
        self.assertTrue(by_id["3"]["verified"])

    def test_legacy_record_without_started_at_unchanged(self):
        row = decision()
        self.assertTrue(append(self.root, 86, row))
        data = evidence(self.root, 86, *V86, ["Codex"])
        self.assertEqual(len(data["verdicts"]), 1)
        verdict = data["verdicts"][0]
        self.assertNotIn("started_at", verdict)
        self.assertEqual(set(verdict.keys()), set(row.keys()))
        self.assertIsNone(review_records.duration_seconds(verdict))
        self.assertTrue(verdict["verified"])

    def test_started_at_does_not_affect_verdict_or_merge_evidence(self):
        from datetime import datetime, timezone
        import merge_evidence

        now = datetime(2020, 1, 2, 0, 0, 0, tzinfo=timezone.utc)
        base_pass = dict(
            repository="owner/repo", mission="red-team", revoked=False,
            component="notes/comp-1", composition="notes/compo-1",
            expires="2020-01-10T00:00:00Z",
        )
        writers_row = dict(
            pr=86, id="w1", kind="writers", head=V86[1], families=["Codex"],
            complete=True, verified=True, at="2020-01-01T00:00:00Z", source="fixture/w1",
        )

        results = []
        for extra in ({}, {"started_at": "2020-01-01T00:00:01Z"}, {"started_at": "2019-12-31T20:00:00Z"}):
            with TemporaryDirectory() as folder:
                d = Path(folder)
                append(d, 86, writers_row)
                append(d, 86, decision(1, **base_pass, **extra))
                ev = evidence(d, 86, *V86)
                merge_evidence.check_review(ev, "owner/repo", 86, now, directory=d, current=V86)
                results.append((ev["writers"], [(v["id"], v["result"], v["verified"]) for v in ev["verdicts"]]))
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0], results[2])

        for extra in ({}, {"started_at": "2020-01-01T00:00:00Z"}):
            with TemporaryDirectory() as folder:
                d = Path(folder)
                append(d, 86, writers_row)
                append(d, 86, decision(1, result="reject", repository="owner/repo", **extra))
                ev = evidence(d, 86, *V86)
                with self.assertRaises(ValueError):
                    merge_evidence.check_review(ev, "owner/repo", 86, now, directory=d, current=V86)


if __name__ == "__main__":
    unittest.main()
