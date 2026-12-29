"""Exercise only temporary receivers and the built-in disposable Linux trial."""
import shutil
import sys
import unittest
from unittest.mock import patch

from engine import load_cartridge
from probes import probe


class ProbeTests(unittest.TestCase):
    def test_cms(self):
        result = probe(load_cartridge("cms"))
        self.assertEqual(result["status"], "matched", result)
        self.assertEqual(result["observed"]["distinct_reviewers"], [0, 0, 1, 1, 2, 2])
        self.assertEqual(result["observed"]["publication_rows"], 1)
        self.assertTrue(result["observed"]["approved_from_cache"])
        self.assertEqual(result["observed"]["distinct_after_withdrawal"], 1)
        self.assertFalse(result["observed"]["approved_after_recheck"])

    def test_cms_early_acceptance_disagrees_with_receiver(self):
        with patch("probes.decide", return_value={"status": "ready"}):
            result = probe(load_cartridge("cms"))
        self.assertEqual(result["status"], "mismatch")
        self.assertEqual(result["observed"]["publication_rows"], 1)

    @unittest.skipUnless(sys.platform == "linux", "Linux supervisor required")
    def test_parent_and_child(self):
        result = probe(load_cartridge("unharness"))
        self.assertEqual(result["status"], "matched", result)
        self.assertEqual(result["observed"]["engine_allow"], [False, False, True])
        self.assertFalse(result["observed"]["allow_without_slot"])
        self.assertTrue(result["observed"]["child_exited_before_parent"])
        self.assertFalse(result["observed"]["allow_without_parent_exit"])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
    def test_movie(self):
        result = probe(load_cartridge("media"))
        self.assertEqual(result["status"], "matched", result)
        self.assertEqual(result["observed"]["engine_allow"], [False, False, True])
        streams = result["observed"]["streams"]
        self.assertEqual({v["codec_type"] for v in streams}, {"video", "audio"})

    def test_missing_or_early_evidence_prevents_mux(self):
        for status in ("hold", "ready"):
            with patch("probes.shutil.which", return_value="unused"), patch("probes._command") as run, \
                    patch("probes.decide", return_value={"status": status}):
                self.assertEqual(probe(load_cartridge("media"))["status"], "mismatch")
                run.assert_not_called()

    def test_missing_tools_and_unregistered_probe_never_report_success(self):
        with patch("probes.shutil.which", return_value=None), patch("probes._command") as run:
            self.assertEqual(probe(load_cartridge("media"))["status"], "unverified")
            self.assertEqual(probe({"id": "other", "command": "unused"})["status"], "unverified")
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
