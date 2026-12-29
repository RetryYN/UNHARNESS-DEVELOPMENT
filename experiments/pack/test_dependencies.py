"""AT-01 local candidate checks, without a UT checkout or a product promotion."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

import dependencies as deps
import source_repo
import trial
import test_trial as pack
from snapshot import git_options

# A small repository with fixed contents. Its commit and archive must stay the same everywhere.
FIXED = {
    "unharness/runtime.py": b'INPUT_PATTERNS = ("unharness/*.py", "docs/**/*.json")\n',
    "unharness/helper.py": b"VALUE = 1\n",
    "docs/sample/data.json": b'{"value": 1}\n',
    "docs/not-packed.txt": b"outside the declared inputs\n",
}
SHA = "655e27562fd91afe56fde28284aa154bf6cd5b67"
# ZipInfo.create_system is 0 on Windows and 3 elsewhere. The entries are identical
# apart from this ZIP metadata. Pin each archive independently.
PACK = ("f756d59e114633e4191db8f163d868b3463c32b0963e2f0b15e2df1599f0558c"
        if sys.platform == "win32" else
        "fb9cbb29a547a9adebfb29ea9418c453e818bcf35d6d8dc17532644e6bda9dc1")


class FixedArchive(unittest.TestCase):
    def test_pinned_commit_and_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = source_repo.create(Path(tmp) / "source")
            self.assertEqual(source_repo.commit(repo, FIXED), SHA)
            data = trial.build(repo, SHA, Path(tmp))
        self.assertEqual(pack.digest(data), PACK)
        self.assertEqual(trial._verified(data, PACK),
                         {name: FIXED[name] for name in FIXED if name != "docs/not-packed.txt"})


class DependencyTrial(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        repo, cls.sha = source_repo.candidate()
        # Pin the archive from the checkout itself, not from the build under test.
        cls.pack = pack.digest(trial._archive(cls.sha, pack.checkout_inputs()))
        source = trial.build(repo, cls.sha, cls.root)
        git, opts = git_options(repo)
        cls.tracked = set(subprocess.check_output(
            git + ["ls-tree", "-rz", "--name-only", cls.sha], **opts).decode().split("\0"))
        cls.pins = deps.inventory(source, cls.pack, cls.tracked)
        cls.files = trial._verified(source, cls.pack)
        print(cls.pack, {key: len(group) for key, group in cls.pins.items()})
        for key in ("direct", "indirect"):
            print(key, sorted(cls.pins[key]))

    def candidate(self, *missing, changed=None):
        files = {path: data for path, data in self.files.items() if path not in missing}
        if changed:
            files[changed] += b"\n# changed\n"
        return trial._archive(self.sha, files)

    def test_manifest_identity_before_install(self):
        for commit, fault in [("1" * 40, None), (self.sha, "syntax-error"), ("0" * 40, "syntax-error")]:
            with self.subTest(commit=commit, fault=fault), tempfile.TemporaryDirectory() as site:
                candidate = trial._archive(commit, self.files, fault)
                self.assertIn("manifest.json", deps.compare(self.pins, candidate))
                self.assertEqual(deps.try_install(Path(site), self.pins, candidate)["state"], "held")
                self.assertEqual(list(Path(site).iterdir()), [])

    def test_invalid_reference_manifest(self):
        for commit, fault in [("invalid", None), ("0" * 40, None), (self.sha, "syntax-error")]:
            with self.subTest(commit=commit, fault=fault), self.assertRaisesRegex(ValueError, "manifest"):
                source = trial._archive(commit, self.files, fault)
                deps.inventory(source, pack.digest(source))

    def test_duplicate_manifest_field_is_not_an_override(self):
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(self.candidate())) as source, zipfile.ZipFile(out, "w") as dest:
            for name in source.namelist():
                data = source.read(name)
                if name == "manifest.json":
                    data = b'{"fault":"syntax-error",' + data[1:]
                dest.writestr(name, data)
        self.assertIn("manifest.json", deps.compare(self.pins, out.getvalue()))

    def test_packaged_imports_require_optional_reassessment(self):
        for statement in [b"from unharness import mcp_stdio", b"from . import mcp_stdio as adapter",
                          b"import unharness.mcp_stdio", b"from .mcp_stdio import main"]:
            with self.subTest(statement=statement), self.assertRaisesRegex(ValueError, "optional"):
                files = dict(self.files)
                files["unharness/runtime.py"] += b"\n" + statement + b"\n"
                source = trial._archive(self.sha, files)
                deps.inventory(source, pack.digest(source))

    def test_nested_package_and_parent_relative_dependency(self):
        files = dict(self.files)
        files["unharness/runtime.py"] += b"\nfrom fixture.inner import task\n"
        files.update({"fixture/__init__.py": b"", "fixture/inner/__init__.py": b"",
                      "fixture/inner/task.py": b"from .. import shared", "fixture/shared.py": b""})
        source = trial._archive(self.sha, files)
        pins = deps.inventory(source, pack.digest(source))
        self.assertIn("fixture/inner/task.py", pins["direct"])
        self.assertIn("fixture/__init__.py", pins["direct"])
        self.assertIn("fixture/inner/__init__.py", pins["direct"])
        self.assertIn("fixture/shared.py", pins["indirect"])
        self.assertFalse(deps.compare(pins, source))
        files["fixture/__init__.py"] = b"from unharness import mcp_stdio"
        source = trial._archive(self.sha, files)
        with self.assertRaisesRegex(ValueError, "optional"):
            deps.inventory(source, pack.digest(source))

    def test_broken_zip_held_before_write(self):
        with tempfile.TemporaryDirectory() as site:
            for data in [b"", self.candidate()[:-30]]:
                self.assertEqual(deps.try_install(Path(site), self.pins, data)["state"], "held")
            self.assertFalse(list(Path(site).iterdir()))

    def test_unresolved_imports_in_reference(self):
        self.assertIn("experiments/research_quality/retrieval.py", self.tracked)
        self.assertEqual(self.pins["excluded"], {
            "experiments/process_review/route.py:research_quality.retrieval":
                "missing experiments/research_quality/retrieval.py (--search disabled)"})
        self.assertEqual(self.pins["external"], {
            "unharness/runtime.py:mcp.server.fastmcp": "external MCP server (CLI only)"})
        self.assertEqual(self.pins["missing"], {})

    def test_incomplete_reference_blocks_even_matching_candidate(self):
        missing = "experiments/research_quality/evidence.py"
        source = self.candidate(missing)
        pins = deps.inventory(source, pack.digest(source), self.tracked)
        name = "experiments/process_review/route.py:research_quality.evidence"
        self.assertEqual(deps.compare(pins, source), {name: ("missing", missing)})

    def test_optional_omission_runs_plan_and_check_from_installed_pack(self):
        self.assertFalse(deps.compare(self.pins, self.candidate()))
        candidate = self.candidate(deps.OPTIONAL)
        self.assertFalse(deps.compare(self.pins, candidate))
        sha = pack.digest(candidate)
        self.assertEqual(deps.try_install(self.root, self.pins, candidate)["active"], sha)
        installed = self.root / sha
        self.assertFalse((installed / deps.OPTIONAL).exists())
        env = {"SystemRoot": os.environ["SystemRoot"]} if os.name == "nt" else {}

        def run(cwd, *args):
            return subprocess.check_output([sys.executable, "-E", "-s", "-S", "-B", "-X", "utf8", *args],
                                           cwd=cwd, env=env, timeout=90, stderr=subprocess.PIPE)

        plan = json.loads(run(installed, "tools/process_plan.py", deps.PROJECT, "--json"))
        run(installed, "experiments/process_review/route.py", "--demo")
        with self.assertRaises(subprocess.CalledProcessError) as error:
            run(installed, "experiments/process_review/route.py", "--demo", "--search")
        self.assertEqual(error.exception.returncode, 1)
        self.assertIn(b"No module named 'research_quality.retrieval'", error.exception.stderr)
        self.assertEqual(set(plan["features"]), {"F-001", "F-002", "F-003"})
        self.assertEqual(plan["features"]["F-001"]["depends_on"], ["F-003"])
        self.assertIn("recovery", plan["steps"])
        (self.root / "settings.json").write_bytes(b'["tenant","contract","project","worker"]')
        run(self.root, "-c", pack.REGISTER, installed)
        result = json.loads(run(self.root, installed / "unharness/runtime.py",
                            self.root / "ledger.db", "tenant", "contract", "project", "worker",
                            "dispatch", "done"))
        self.assertEqual((result["state"], result["code"]), ("finished", 0))

    def test_direct_and_indirect_omissions(self):
        for kind in ("direct", "indirect"):
            self.assertTrue(self.pins[kind])
            for path in self.pins[kind]:
                with self.subTest(path=path):
                    result = deps.try_install(self.root, self.pins, self.candidate(deps.OPTIONAL, path))
                    self.assertEqual(result, {"state": "held", "gaps": {path: (kind, "missing")}})

    def test_pin_and_multiple_gaps(self):
        direct = "experiments/process_review/route.py"
        indirect = "experiments/research_quality/evidence.py"
        candidate = self.candidate(direct, deps.PROJECT, changed=indirect)
        self.assertEqual(deps.compare(self.pins, candidate), {
            direct: ("direct", "missing"), indirect: ("indirect", "changed"),
            deps.PROJECT: ("inputs", "missing")})

    def test_missing_dependency_cannot_redefine_reference(self):
        candidate = self.candidate("tools/design_views.py")
        with self.assertRaisesRegex(ValueError, "wrong pack"):
            deps.inventory(candidate, self.pack)
        with tempfile.TemporaryDirectory() as site:
            self.assertEqual(deps.try_install(Path(site), self.pins, candidate)["state"], "held")
            self.assertFalse(list(Path(site).iterdir()))


if __name__ == "__main__":
    unittest.main()
