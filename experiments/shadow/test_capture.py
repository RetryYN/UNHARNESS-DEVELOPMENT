"""Synthetic API pages only. gh is never started."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import capture as c
import observe


class Capture(unittest.TestCase):
    def setUp(self):
        self.start = observe.read("start.json")
        self.sample = observe.read("samples.json")[0]
        self.pages = c.sample_pages(self.start)

    def project(self, pages=None, repo=c.SAMPLE_REPO, **options):
        return c.project_pages(pages or self.pages, self.sample["begin"], self.sample["as_of"], self.start,
                               repo=repo, **options)

    def test_pages_match_the_recorded_observation_and_drop_text(self):
        data = self.project()
        for key in ("total_open", "total_closed", "excluded", "rows"):
            self.assertEqual(data[key], self.sample[key])
        self.assertCountEqual(data["seen"], self.sample["seen"])
        self.pages[0][0]["draft"] = True
        text = json.dumps(self.project())
        self.assertNotIn("retained", text)
        self.assertEqual(len(json.loads(text)["rows"]), 1)

    def test_marker_selects_the_followed_requests(self):
        marked = c.sample_pages(self.start, marker="<!-- followed -->")
        self.assertEqual(self.project(marked, marker="<!-- followed -->")["excluded"], self.start["excluded"])
        # A marker which nobody uses leaves every forecast unmatched. It is never scored as merged or pending.
        result = observe.compare(self.start, self.project(marker="<!-- followed -->"))
        self.assertEqual((len(result["no_match"]), result["merged"], result["pending"]), (9, [], []))

    def test_inconsistent_pages_are_not_scored(self):
        for change in (dict(state="closed"), dict(closed_at=self.sample["begin"]), dict(number=122),
                       dict(head=dict(sha="short")), dict(base=dict(ref="other", repo=dict(full_name=c.SAMPLE_REPO)))):
            pages = c.sample_pages(self.start)
            pages[0][0].update(change)
            with self.assertRaises(ValueError, msg=change):
                self.project(pages)
        with self.assertRaises(ValueError):
            self.project(repo="example/other")

    def test_saved_pages_and_default_run_need_no_connection(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "pages.json"
            file.write_text(json.dumps(dict(begin=self.sample["begin"], as_of=self.sample["as_of"],
                                            open=self.pages[0], closed=self.pages[1])), encoding="utf-8")
            saved = ["--pages", str(file), "--repo", c.SAMPLE_REPO, "--baseline", str(observe.HERE / "start.json")]
            for args, synthetic in (([], True), (saved, False)):
                with patch.object(c.subprocess, "run", side_effect=AssertionError), redirect_stdout(io.StringIO()) as out:
                    c.main(args)
                result = json.loads(out.getvalue())
                self.assertEqual(result["synthetic"], synthetic)
                self.assertEqual(len(result["comparison"]["pending"]), 9)

    def test_live_mode_is_limited_to_two_get_requests(self):
        replies = [SimpleNamespace(stdout=json.dumps(page)) for page in self.pages]
        with (patch.object(c.subprocess, "run", side_effect=replies) as run,
              patch.object(c, "now", side_effect=[self.sample["begin"], self.sample["as_of"]]),
              redirect_stdout(io.StringIO())):
            c.main(["--github", "--repo", c.SAMPLE_REPO, "--baseline", str(observe.HERE / "start.json")])
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            self.assertEqual(call.args[0][:7], ["gh", "api", "--hostname", "github.com", "--method", "GET",
                                                f"repos/{c.SAMPLE_REPO}/pulls"])
        with patch.object(c.subprocess, "run") as run, self.assertRaises(ValueError):
            c.fetch("example/demo/../other", {})
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
