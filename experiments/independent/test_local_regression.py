"""Exercise discovery in disposable suites without invoking a GUI, MCP or a model."""
import io
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import local
sys.path.pop(0)


class LocalRegression(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.runtime = self.root / "unharness"
        self.gui = self.root / local.LAB
        self.runtime.mkdir()
        self.gui.mkdir(parents=True)
        self.case = "import unittest\nclass Probe(unittest.TestCase):\n    def test_probe(self):\n        "
        (self.runtime / "test_runtime_new.py").write_text(self.case + "pass")
        (self.gui / "test_gui_new.py").write_text(self.case + "pass")
        (self.gui / "test_unrelated.py").write_text(self.case + "self.fail('outside scope')")

    def revision_fixture(self):
        # Two real commits with the same test ID. Never touch the developer's checkout.
        def git(*args):
            return subprocess.check_output(
                ["git", "-c", "user.name=Fixture", "-c", "user.email=",
                 "-c", "commit.gpgSign=false", "-c", "core.autocrlf=false", *args],
                cwd=self.root, text=True, stderr=subprocess.PIPE).strip()

        git("init", "-q")
        tools = self.root / "tools"
        tools.mkdir()
        (tools / "check_vmodel_docs.py").write_text("pass\n")
        (self.root / "experiments/local.py").write_bytes(Path(local.__file__).read_bytes())
        path = self.gui / "test_gui_new.py"
        path.write_text(self.case + "self.fail('old tree')")
        git("add", ".")
        git("commit", "-qm", "old")
        old = git("rev-parse", "HEAD")
        path.write_text(self.case + "pass")
        git("commit", "-qam", "new")
        new = git("rev-parse", "HEAD")
        return git, old, new

    def run_revision(self, during_gui=None):
        args = SimpleNamespace(regression=True, mcp_v2=None, linux=False, bench=False, soak=False)
        original = local.collect

        def collect(cmd, **kwargs):
            kwargs.setdefault("cwd", self.root)
            if during_gui and "--record-discovery" in cmd and local.LAB in cmd:
                return during_gui(lambda: original(cmd, **kwargs))
            return original(cmd, **kwargs)

        with (patch.object(local, "ROOT", self.root), patch.object(local, "cli_smoke", return_value={}),
              patch.object(local, "collect", side_effect=collect), patch("sys.stderr", new_callable=io.StringIO)):
            return local.execute(args)

    def test_checkout_switch_cannot_give_old_failure_credit_for_new_success(self):
        git, old, new = self.revision_fixture()
        for restore in (False, True):
            with self.subTest(restore=restore):
                git("checkout", "-q", "--detach", old)

                def switch(run):
                    git("checkout", "-q", "--detach", new)
                    try:
                        return run()
                    finally:
                        if restore:
                            git("checkout", "-q", "--detach", old)

                result = self.run_revision(switch)
                checks = result["checks"]
                self.assertEqual(checks["checkout"]["head"], old)
                self.assertEqual(result["status"], "failed")
                self.assertEqual(checks["gui_regression"]["test_ids"], ["test_gui_new.Probe.test_probe"])
                failure, = checks["gui_regression"]["failures"]
                self.assertIn("test_gui_new.Probe.test_probe", failure)
                if not restore:
                    self.assertNotEqual(checks["checkout"]["state"], "passed")

    def test_clean_run_is_bound_and_late_untracked_file_invalidates_receipt(self):
        git, _, new = self.revision_fixture()
        result = self.run_revision()
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["checks"]["checkout"]["snapshot"], new)

        def add_file(run):
            (self.gui / "test_gui_added.py").write_text(self.case + "pass")
            return run()

        changed = self.run_revision(add_file)
        self.assertNotEqual(changed["status"], "passed")
        self.assertNotEqual(changed["checks"]["checkout"]["state"], "passed")
        self.assertEqual(changed["checks"]["gui_regression"]["tests"], 1)

    def test_default_design_and_additional_linux_checks_cannot_switch_and_return(self):
        git, _, _ = self.revision_fixture()
        design = self.root / "tools/check_vmodel_docs.py"
        reconcile = self.gui / "test_reconcile.py"
        design.write_text("raise SystemExit(7)")
        reconcile.write_text(self.case + "self.fail('old reconcile')")
        git("add", ".")
        git("commit", "-qm", "old design and Linux case")
        old = git("rev-parse", "HEAD")
        design.write_text("pass")
        reconcile.write_text(self.case + "pass")
        git("commit", "-qam", "new design and Linux case")
        new = git("rev-parse", "HEAD")
        git("checkout", "-q", "--detach", old)
        collect = local.collect

        def switch(cmd, **kwargs):
            kwargs.setdefault("cwd", self.root)
            if "tools/check_vmodel_docs.py" in cmd or "test_reconcile.py" in cmd:
                git("checkout", "-q", "--detach", new)
                try:
                    return collect(cmd, **kwargs)
                finally:
                    git("checkout", "-q", "--detach", old)
            if "-m" in cmd or local.LAB+"test_supervised.py" in cmd:
                return 0, "", "Ran 1 test in 0.1s\nOK"
            return collect(cmd, **kwargs)

        for extended in (False, True):
            args = SimpleNamespace(regression=extended, mcp_v2=None, linux=extended, bench=False, soak=False)
            with (self.subTest(extended=extended), patch.object(local, "ROOT", self.root),
                  patch.object(local, "version", return_value="1.29.0"),
                  patch.object(local.sys, "platform", "linux"), patch.object(local.sys, "monitoring", create=True),
                  patch.object(local, "cli_smoke", return_value={}),
                  patch.object(local, "collect", side_effect=switch), patch("sys.stderr", new_callable=io.StringIO)):
                checks = local.execute(args)["checks"]
                self.assertEqual(checks["design"]["state"], "failed")
                if extended:
                    self.assertEqual(checks["reconcile"]["state"], "failed")
                self.assertEqual(checks["checkout"]["snapshot"], old)
                self.assertEqual(checks["checkout_end"]["state"], "passed")

    def test_expanded_probes_can_copy_the_pinned_commit_without_an_index(self):
        git, old, new = self.revision_fixture()
        # Real Git input, real archive and no .git in the probe launcher.
        import observe_runtime as observer
        import os
        import json
        with TemporaryDirectory() as tmp:
            export = Path(tmp) / "export"
            export.mkdir()
            pin = json.dumps([str(export), str(self.root), old])
            with patch.object(observer, "ROOT", export), patch.dict(os.environ, UNHARNESS_PROBE_SOURCE=pin):
                args = observer.probe_source()
                self.assertEqual(args, ["--repo", str(self.root), "--ref", old])
                dest = Path(tmp) / "copy"
                observer.checkout(dest, args[3], False, repo=Path(args[1]))
                self.assertIn("old tree", (dest / local.LAB / "test_gui_new.py").read_text())
                self.assertEqual(git("rev-parse", "HEAD"), new)
                with self.assertRaises(ValueError):
                    observer.checkout(dest, old, True, repo=self.root)
                with patch.object(observer, "ROOT", self.root), self.assertRaises(ValueError):
                    observer.probe_source()

    def test_export_failure_includes_each_requested_check(self):
        args = SimpleNamespace(regression=False, mcp_v2=Path("unused"), linux=True, bench=True, soak=True)
        with (patch.object(local, "invoke", side_effect=RuntimeError("no source")),
              patch("sys.stderr", new_callable=io.StringIO)):
            result = local.execute(args)
        self.assertEqual(result["status"], "failed")
        expected = {"design", "cli", "legacy_stdio", "modern_stdio", "project_stdio", "fixed_digest",
                    "supervised", "reconnect", "reconcile", "failover", "late_transfer", "contention",
                    "rust", "resident", "projects", "soak", "admission"}
        self.assertEqual({k for k, v in result["checks"].items() if v["state"] == "unverified"}, expected)

    def test_busy_export_folder_keeps_diagnostics_and_blocks_credit(self):
        class Busy(TemporaryDirectory):
            def __exit__(self, *exc):
                super().__exit__(*exc)
                raise PermissionError("fixture locked")

        with patch.object(local, "TemporaryDirectory", side_effect=[Busy(), TemporaryDirectory(), TemporaryDirectory()]):
            result = self.observe()
        checks = result["checks"]
        self.assertEqual(result["status"], "partial")
        self.assertEqual(checks["cleanup"]["reason"], "PermissionError")
        self.assertEqual(Path(checks["cleanup"]["directory"]).name, checks["cleanup"]["directory"])
        self.assertNotEqual(checks["checkout"]["state"], "passed")
        self.assertEqual(checks["gui_regression"]["test_ids"], ["test_gui_new.Probe.test_probe"])

    def test_dirty_run_is_diagnostic_and_export_failure_never_uses_live_files(self):
        self.revision_fixture()
        with patch.object(local, "invoke", side_effect=self.reject_export):
            failed = self.run_revision()
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["checks"]["python_runtime"]["state"], "unverified")
        (self.gui / "test_gui_dirty.py").write_text(self.case + "pass")
        dirty = self.run_revision()
        self.assertEqual(dirty["status"], "partial")
        self.assertEqual(dirty["checks"]["gui_regression"]["tests"], 2)
        self.assertNotIn("snapshot", dirty["checks"]["checkout"])

    @staticmethod
    def reject_export(cmd, **kwargs):
        if "--out" in cmd:
            raise RuntimeError("export failed")
        return local.collect(cmd, **kwargs)[1:]

    def observe(self):
        def fixture(cmd, **kwargs):
            if cmd[:2] == ["git", "rev-parse"]:
                return "fixture", ""
            if "--out" in cmd:
                target = Path(cmd[-1])
                shutil.copytree(self.root, target)
                (target / "experiments/local.py").write_bytes(Path(local.__file__).read_bytes())
                return '{"source_sha": "fixture"}', ""
            return "", ""

        args = SimpleNamespace(regression=True, mcp_v2=None, linux=False, bench=False, soak=False)
        with (patch.object(local, "ROOT", self.root), patch.object(local, "cli_smoke", return_value={}),
              patch.object(local, "invoke", side_effect=fixture), patch("sys.stderr", new_callable=io.StringIO)):
            return local.execute(args)

    def test_actual_ids_include_class_and_module_even_with_docstrings(self):
        sample = self.case + '"""This misleading text is not a test identifier."""\n        pass'
        (self.runtime / "test_other.py").write_text(sample)
        checks = self.observe()["checks"]
        self.assertEqual(checks["python_runtime"]["test_ids"],
                         ["test_other.Probe.test_probe", "test_runtime_new.Probe.test_probe"])
        self.assertEqual(checks["gui_regression"]["test_ids"], ["test_gui_new.Probe.test_probe"])
        self.assertEqual(checks["design"]["exit_code"], 0)

    def test_duplicate_discovered_ids_do_not_pass(self):
        (self.runtime / "test_runtime_new.py").write_text(self.case + "pass\n" +
            "def load_tests(loader, suite, pattern):\n"
            "    return unittest.TestSuite([Probe('test_probe'), Probe('test_probe')])")
        row = self.observe()["checks"]["python_runtime"]
        self.assertNotEqual(row["state"], "passed")
        self.assertEqual(row["test_ids"], ["test_runtime_new.Probe.test_probe"]*2)

    def test_new_test_in_either_group_cannot_escape_detection(self):
        self.assertEqual(self.observe()["status"], "passed")
        for folder, name, group, other in (
                (self.runtime, "test_reauthorization.py", "python_runtime", "gui_regression"),
                (self.gui, "test_gui_expiry.py", "gui_regression", "python_runtime")):
            with self.subTest(name=name):
                path = folder / name
                path.write_text(self.case + "self.fail('intentional expired notice')")
                outcome = self.observe()
                failed = outcome["checks"][group]
                self.assertEqual(outcome["status"], "failed")
                self.assertEqual((failed["state"], failed["tests"]), ("failed", 2))
                self.assertEqual(failed["exit_code"], 1)
                self.assertEqual(len(failed["failures"]), 1)
                self.assertIn(path.stem + ".Probe.test_probe", failed["failures"][0])
                self.assertEqual(outcome["checks"][other]["state"], "passed")
                path.unlink()

    def test_skipped_and_empty_groups_do_not_pass(self):
        path = self.gui / "test_gui_new.py"
        path.write_text(self.case + "self.skipTest('no fixture')")
        result = self.observe()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["checks"]["gui_regression"]["skipped"], 1)
        self.assertIn("test_gui_new.Probe.test_probe", result["checks"]["gui_regression"]["omissions"][0])
        path.write_text("# no registered case")
        result = self.observe()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["checks"]["gui_regression"]["tests"], 0)

    def test_failure_and_platform_omission_are_both_reported(self):
        (self.runtime / "test_platform.py").write_text(self.case + "self.skipTest('unavailable')")
        (self.runtime / "test_broken.py").write_text(self.case + "raise OSError('probe')")
        row = self.observe()["checks"]["python_runtime"]
        self.assertEqual((row["state"], row["tests"], row["skipped"]), ("failed", 3, 1))
        self.assertIn("test_platform.Probe.test_probe", row["omissions"][0])
        self.assertIn("test_broken.Probe.test_probe", row["failures"][0])
