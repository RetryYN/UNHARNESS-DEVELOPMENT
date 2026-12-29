"""Synthetic records only. No subscriptions or personal history."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from gui_usage import audit, digest, reconcile_usage


GEMINI = dict(inputTokens=7, outputTokens=4, totalTokens=13)
OBSERVED = dict(input_tokens=7, output_tokens=4, cache_read_tokens=2)
CLAUDE = dict(input_tokens=3, output_tokens=5, cache_creation_input_tokens=1,
              cache_read_input_tokens=7)


class Usage(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "usage #1.sqlite"
        self.model = "claude-verified"
        self.reply = "UH-example\nVERDICT PASS"
        self.proof = digest(self.reply)
        self.record = dict(model=self.model, text=self.reply, usage=CLAUDE,
                           observed=CLAUDE, courier=CLAUDE | {"input_tokens": 30})
        job = dict(operation="one", generation=2, booking="part", phase="received")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE gui_jobs(scope,operation,generation,booking,data);
                CREATE TABLE gui_delivery(scope,operation,generation,purpose,issued,answered,
                                          model,response,challenge);
                CREATE TABLE portions(op,k,estimate,actual,settled);
                INSERT INTO gui_delivery VALUES('B','other',1,'task',0,NULL,NULL,NULL,'other');
                INSERT INTO portions VALUES('part','["week","review-replies"]',1,1,5);
                """)
            db.execute("INSERT INTO gui_jobs VALUES('A','one',2,'part',?)", (json.dumps(job),))
            db.execute("INSERT INTO gui_delivery VALUES('A','one',2,'task',1,2,?,?,'example')",
                       (self.model, self.proof))

    def change(self, sql):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript(sql)

    def check(self, **changes):
        return audit(self.path, "A", {self.proof: self.record | changes}.get)

    def test_courier_and_control_not_counted_as_work(self):
        self.change("INSERT INTO gui_delivery VALUES('A','one',2,'notice',0,NULL,NULL,NULL,'n')")
        before = self.path.read_bytes()
        counts, results = self.check()
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(counts, dict(attempts=2, unanswered=1, verified_replies=1,
                                      recipient_matched=1, courier_reported=1, work_attempts=1,
                                      window_matched=1))
        notice, work = results["one", 2]["transfers"]
        self.assertIsNone(notice["recipient"])
        self.assertEqual(work["recipient"], CLAUDE)
        self.assertNotEqual(work["recipient"], work["courier"])

    def test_model_proof_and_challenge_must_all_match(self):
        for change in (dict(model="claude-other"), dict(text=self.reply + ".")):
            self.assertEqual(self.check(**change)[0]["unverified"], 1)
        self.change("UPDATE gui_delivery SET challenge='another' WHERE scope='A'")
        self.assertEqual(self.check()[0]["unverified"], 1)
        self.change("""UPDATE gui_delivery SET challenge='example' WHERE scope='A';
                        INSERT INTO gui_delivery SELECT * FROM gui_delivery WHERE scope='A'""")
        counts, _ = self.check()
        self.assertEqual(counts["unverified"], 2)
        self.assertEqual(counts["window_unverified"], 1)

    def test_missing_and_conflicting_counts_do_not_become_zero(self):
        for other in (None, {}, CLAUDE | {"output_tokens": 0},
                      CLAUDE | {"cache_read_input_tokens": False}):
            counts, _ = self.check(observed=other, courier=None)
            self.assertEqual((counts["recipient_unknown"], counts["courier_unknown"],
                              counts["window_unverified"]), (1, 1, 1))
        self.assertEqual(reconcile_usage("gemini-trial", GEMINI, OBSERVED), OBSERVED)
        for field in GEMINI:
            self.assertIsNone(reconcile_usage("gemini-trial", GEMINI | {field: 0}, OBSERVED))
        for invalid in (True, -2, 1.2, "1", None, 2**63):
            wrong = CLAUDE | {"input_tokens": invalid}
            self.assertIsNone(reconcile_usage("claude-other", wrong, wrong))
        self.assertIsNone(reconcile_usage(None, CLAUDE, CLAUDE))
        self.assertIsNone(reconcile_usage("other", CLAUDE, CLAUDE))

    def test_ag_native_stop_fields_require_a_matching_second_observation(self):
        self.assertEqual(reconcile_usage("gemini-trial", OBSERVED, dict(OBSERVED)), OBSERVED)
        for k in OBSERVED:
            for bad in (0, None, False, -1):
                self.assertIsNone(reconcile_usage("gemini-trial", OBSERVED | {k: bad}, OBSERVED))
        partial = dict(input_tokens=7, output_tokens=4)
        self.assertIsNone(reconcile_usage("gemini-trial", partial, OBSERVED))
        self.assertIsNone(reconcile_usage("gemini-trial", OBSERVED, None))
        self.assertIsNone(reconcile_usage("gemini-trial", OBSERVED | GEMINI | {"output_tokens": 0}, OBSERVED))

    def test_overlapping_reservations_and_settlement_are_checked_separately(self):
        self.change("""INSERT INTO portions VALUES('part','["day","review-replies"]',1,2,6);
                       INSERT INTO portions VALUES('part','["hour","review-replies"]',1,1,NULL);
                       INSERT INTO portions VALUES('part','["month","tokens"]',5,1,6)""")
        counts, _ = self.check()
        self.assertEqual((counts["window_matched"], counts["window_mismatch"],
                          counts["window_unverified"], counts["above_reservation"]), (1, 1, 2, 1))
        self.change("DELETE FROM portions")
        self.assertEqual(self.check()[0]["missing_booking"], 1)

    def test_failed_notification_is_not_a_zero_token_receipt(self):
        self.change("""UPDATE gui_delivery SET purpose='notice', answered=NULL, response=NULL;
                       UPDATE gui_jobs SET data=replace(data,'received','transferred');
                       UPDATE portions SET actual=0""")
        counts, results = self.check()
        self.assertEqual(counts["window_matched"], 1)
        self.assertEqual(counts["work_attempts"], 0)
        self.assertIsNone(results["one", 2]["transfers"][0]["recipient"])
        self.change("UPDATE gui_delivery SET purpose='task'")
        self.assertEqual(self.check()[0]["window_unverified"], 1)

    def test_mixed_bookings_or_generations_are_rejected(self):
        self.change("UPDATE gui_jobs SET booking='another'")
        with self.assertRaisesRegex(ValueError, "booking"):
            self.check()
        self.change("UPDATE gui_jobs SET booking='part'; UPDATE gui_delivery SET generation=3")
        with self.assertRaisesRegex(ValueError, "orphan"):
            self.check()
