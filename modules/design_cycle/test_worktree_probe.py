"""The comparison uses synthetic Git state, even under a caller's Git environment."""
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import worktree_probe as probe


class WorktreeProbeTests(unittest.TestCase):
    def test_missing_git_is_unverified_and_temp_is_reclaimed(self):
        with patch.object(probe.subprocess, "run", side_effect=FileNotFoundError) as run:
            result = probe.observe()
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["observed"], {})
        self.assertFalse(run.call_args.kwargs["cwd"].exists())

    @unittest.skipUnless(shutil.which("git", path=os.defpath), "system Git required")
    def test_real_git_with_hostile_inherited_configuration(self):
        with TemporaryDirectory() as outside:
            index = Path(outside) / "index"
            index.write_bytes(b"untouched")
            with patch.dict(os.environ, PATH=outside, HOME=outside, TMPDIR=outside,
                            GIT_DIR=outside, GIT_WORK_TREE=outside, GIT_INDEX_FILE=str(index),
                            GIT_CONFIG_COUNT="invalid", GIT_CONFIG_GLOBAL=str(index),
                            GIT_TEMPLATE_DIR=outside, GIT_EXEC_PATH=outside):
                result = probe.observe()
            self.assertEqual(list(Path(outside).iterdir()), [index])
            self.assertEqual(index.read_bytes(), b"untouched")
        self.assertEqual(result["status"], "matched", result)
        for name in ("clean", "modified", "untracked", "committed", "locked"):
            with self.subTest(case=name):
                case = result["observed"][name]
                self.assertTrue(case["third_failed"] and case["verified"])
                self.assertEqual(case["removed"], ["second", "first"] if name == "clean" else ["first"])
                self.assertEqual(case["retained"], [] if name == "clean" else ["second"])
                self.assertEqual(case["recovery_failed"], ["second"] if name == "locked" else [])

    @unittest.skipUnless(shutil.which("git", path=os.defpath), "system Git required")
    def test_valid_rollback_log_cannot_mask_damaged_files_or_surviving_branch(self):
        rollback = probe._rollback

        def damage(git, root, created, base):
            result = rollback(git, root, created, base)
            if (root / "second" / "draft").is_file():
                (root / "second" / "draft").write_bytes(b"overwritten")
            elif not (root / "second").exists():
                git("branch", "second")
            else:
                (root / "existing" / "original").unlink()
            return result

        with patch.object(probe, "_rollback", side_effect=damage):
            result = probe.observe()
        self.assertEqual(result["status"], "mismatch")
        for name in ("clean", "modified", "untracked", "committed", "locked"):
            self.assertFalse(result["observed"][name]["verified"], name)


if __name__ == "__main__":
    unittest.main()
