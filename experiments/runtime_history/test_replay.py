# Synthetic examples only. No historical timings, review records or real pull requests.
"""Keep unavailable fields unavailable. Only the observable slice is replayed."""
from copy import deepcopy
import json
import unittest
from replay import HERE, replay, decisions


class Recorded(unittest.TestCase):
    def test_upstream_windows(self):
        u, m = [replay(json.loads((HERE / (key + ".json")).read_text())) for key in ("alpha", "beta")]
        # Alpha's first job overlaps a change by three seconds. Its terminal
        # report remains valid. The other old job ends at the exact change.
        self.assertEqual([u["prs"], u["runs"], u["jobs"], u["work_jobs"]], [2, 4, 5, 4])
        self.assertEqual([m["prs"], m["runs"], m["jobs"], m["work_jobs"]], [2, 5, 6, 6])
        self.assertEqual([u["after_change_work"], m["after_change_work"]], [0, 1])
        self.assertEqual([u["kept_terminal"], m["kept_terminal"]], [1, 0])
        self.assertEqual([u["work_seconds"], m["work_seconds"]], [24, 23])
        self.assertEqual([u["residual_seconds"], m["residual_seconds"]], [3, 7])
        self.assertEqual([u["affected_jobs"], m["affected_jobs"]], [1, 2])
        self.assertEqual(u["queue_lost"], dict(success=1))
        self.assertEqual(m["queue_lost"], dict(failure=1))
        self.assertEqual(u["final"], {"current/success": 2, "reconcile/failure": 1, "historical/cancelled": 1})
        self.assertEqual(m["final"], {"current/success": 3, "current/failure": 1, "historical/cancelled": 1})

    def test_ambiguous_start_and_duplicate_ids_are_rejected(self):
        data = json.loads((HERE / "beta.json").read_text("utf8"))
        first, second = data["rows"][:2]
        first["jobs"][-1]["started"] = second["queued"]
        with self.assertRaisesRegex(ValueError, "ambiguous job start"):
            replay(data)
        second["id"] = first["id"]
        with self.assertRaisesRegex(ValueError, "unexpected run"):
            replay(data)

    def test_order_and_later_labels_do_not_drive_decisions(self):
        for key in ("alpha", "beta"):
            data = json.loads((HERE / (key + ".json")).read_text())
            normal = replay(data)
            shuffled = deepcopy(data)
            shuffled["rows"].reverse()
            for r in shuffled["rows"]:
                r["result"] = "redacted"
                for j in r["jobs"]:
                    j["result"] = "redacted"
            changed = replay(shuffled)
            self.assertEqual({k:v for k,v in changed.items() if k not in ("final","outcomes","queue_lost")},
                             {k:v for k,v in normal.items() if k not in ("final","outcomes","queue_lost")})

    def test_reading_references(self):
        for counts in decisions().values():
            self.assertEqual(counts, {"stop": 2, "continue": 2, "reconcile": 2})
