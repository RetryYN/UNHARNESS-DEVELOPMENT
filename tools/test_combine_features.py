"""Integration checks in a disposable local Git repository."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import check_vmodel_docs as docs


class CombineFeatures(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root).decode().strip()

    def invoke(self, tool, *args, error=None):
        command = [sys.executable, "-B", "-X", "utf8", f"tools/{tool}.py", *args]
        result = subprocess.run(command, cwd=self.root, capture_output=True, encoding="utf-8")
        if error:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)
        else:
            self.assertEqual(result.returncode, 0, result.stderr)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for name in ("docs/design", "docs/vmodel", "docs/adr"):
            shutil.copytree(docs.ROOT / name, self.root / name)
        (self.root / "tools").mkdir()
        for name in (*docs.MIRRORS, "tools/check_vmodel_docs.py", "tools/combine_features.py",
                     *(p.relative_to(docs.ROOT) for p in (docs.ROOT / "tools").glob("design_*.py"))):
            shutil.copyfile(docs.ROOT / name, self.root / name)
        self.git("init", "-q")
        self.git("config", "user.name", "Example")
        self.git("config", "user.email", "")
        self.git("config", "core.autocrlf", "false")
        self.git("add", ".")
        self.git("commit", "-qm", "base")

    def tip(self, key, marker, *, generated=False, manual=False, case=None):
        path = self.root / "docs/design/features" / (key + ".json")
        feature = json.loads(path.read_text(encoding="utf-8"))
        feature["requirement"] += marker
        feature["cases"][0]["expect"] += marker
        if case:
            feature["cases"][0]["id"] = case
        path.write_text(json.dumps(feature, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if generated:
            self.invoke("check_vmodel_docs", "--write")
        if manual:
            with (self.root / "REQUIREMENTS.md").open("a", encoding="utf-8") as stream:
                stream.write("手書きの追記\n")
        self.git("add", ".")
        tip = self.git("commit-tree", self.git("write-tree"), "-p", "HEAD", "-m", marker)
        self.git("restore", "--source=HEAD", "--staged", "--worktree", ".")
        return tip

    def test_adjacent_definitions_share_outputs_in_either_order(self):
        a = self.tip("F-017", "変更甲", generated=True)
        b = self.tip("F-018", "変更乙", generated=True)
        self.invoke("combine_features", a, b)
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.invoke("combine_features", b, a, "--write")
        self.invoke("check_vmodel_docs")
        for filename in docs.MIRRORS:
            body = (self.root / filename).read_text(encoding="utf-8")
            for marker in ("変更甲", "変更乙"):
                self.assertIn(marker, body)
        self.assertFalse(self.git("diff", "--cached", "--name-only"))

    def test_rejects_conflicts_and_preserves_local_changes(self):
        a = self.tip("F-017", "変更甲", case="AT-901")
        for other, reason in [(self.tip("F-017", "変更乙"), "conflicting edits"),
                              (self.tip("F-018", "重複", case="AT-901"), "duplicate AT-901"),
                              (self.tip("F-018", "手書き", generated=True, manual=True), "manual")]:
            self.invoke("combine_features", a, other, "--write", error=reason)
            self.assertEqual(self.git("status", "--porcelain"), "")
        path = self.root / "REQUIREMENTS.md"
        path.write_bytes(b"local")
        self.invoke("combine_features", a, "--write", error="local design edits")
        self.assertEqual(path.read_bytes(), b"local")

    def test_hidden_local_content_is_never_used_as_the_patch_base(self):
        tip = self.tip("F-017", "変更甲")
        path = self.root / "docs/design/features/F-017.json"
        self.git("update-index", "--assume-unchanged", str(path))
        path.write_bytes(b"local")
        self.invoke("combine_features", tip, "--write", error="unverified local")
        self.assertEqual(path.read_bytes(), b"local")
        self.git("update-index", "--no-assume-unchanged", str(path))
        self.git("restore", str(path))
        with (self.root / ".git/info/exclude").open("a") as stream:
            stream.write("\nF-98765.json\n")
        hidden = path.with_name("F-98765.json")
        hidden.write_bytes(b"ignored")
        self.invoke("combine_features", tip, "--write", error="local design edits")
        self.assertEqual(hidden.read_bytes(), b"ignored")

    def test_stale_table_in_committed_base_is_preserved(self):
        path = self.root / "REQUIREMENTS.md"
        text = path.read_text(encoding="utf-8").replace("| UH-01 |", "| UH-01 | 手書き", 1)
        path.write_text(text, encoding="utf-8")
        self.git("commit", "-qam", "manual edit to generated table")
        tip = self.tip("F-017", "変更甲")
        self.invoke("combine_features", tip, "--write", error="stale generated tables")
        self.assertEqual(path.read_text(encoding="utf-8"), text)
