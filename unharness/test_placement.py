"""Local placement checks only. No provider, credential, model call or live account."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import sqlite3
import unittest

from allowance import Ledger, Policy, Reading, Window, launch_in
from benchmarks import Evidence, Suite, Trial
from continuation import Route
from placement import Candidate, Need, ReviewPlan, Task, place
from runtime import transaction
from t3_limits import read_limits, window_reading


SUITE = Suite("implementation", "corpus-v2", "same-input-tools", "rubric-v1",
              ("normal", "edge", "critical"), ("critical",), "calls")
TASK = Task("org", "plan", "app", "job", "commit", "work", SUITE, 2)
WEEK = Window("org", "plan", "account", "shared", "weekly", 0, 700, "pt")
SHORT = replace(WEEK, kind="session", end=200)
REVIEW = replace(TASK, operation="review", purpose="review", suite=replace(SUITE, stage="review"))


def option(w=WEEK, n=3, name="a", *, task=TASK, correct=3, elapsed=200, cost=4, provider="openai"):
    route = Route(provider, name, "local", "permitted", "v1")
    trials = tuple(Trial(c, i < correct, elapsed, cost) for i, c in enumerate(reversed(task.suite.cases)))
    evidence = Evidence(task.suite, route.key(), route.model, 1, 900, True, trials)
    return Candidate(task, route, evidence, (Need(w, n),), 800, independent=True)


class Placement(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name) / "ledger.sqlite"
        self.db = Ledger(self.path)
        self.db.configure(WEEK, Policy(protect=True, review=10))
        self.db.observe(WEEK, Reading(1, 650, 35))

    def book(self, task, *options, at=10, pin=None):
        return place(self.db, task, options, at, reserve=True, pin=pin)

    def test_missing_after_denial_keeps_blocked_reading_for_older_clients(self):
        self.db.observe(WEEK, Reading(10, 50, None, blocked=True))
        self.db.observe(WEEK, Reading(15, 50, None))
        with transaction(self.path) as db:
            blocked, = db.execute("SELECT json_extract(reading, '$[3]') FROM allowance WHERE k=?",
                                  (WEEK.key(),)).fetchone()
        self.assertEqual(blocked, 1)

    def test_repeated_allow_keeps_first_clearance_time(self):
        for start, first, second, at in ((0, 20, 30, 25), (700, 705, 800, 750)):
            with self.subTest(start=start):
                w = replace(WEEK, pool=str(start))
                target = replace(w, start=start, end=start + 700)
                for window in (w, target):
                    self.db.configure(window, Policy())
                self.db.observe(w, Reading(10, 50, None, blocked=True))
                self.db.observe(target, Reading(first, target.end, 30))
                self.db.observe(target, Reading(second, target.end, 25))
                ledger = Ledger(self.path)
                self.assertTrue(ledger.balance(target, first - 1).refused)
                for now in (first, at, second - 1):
                    self.assertFalse(ledger.balance(target, now).refused)
                task = replace(TASK, operation=str(start))
                self.assertEqual(self.book(task, option(target, task=task), at=at)["state"], "reserved")

    def test_legacy_write_preserves_last_decision_across_rotation(self):
        next_week = replace(WEEK, start=700, end=1400)
        for window in (WEEK, next_week):
            self.db.configure(window, Policy())
        self.db.observe(WEEK, Reading(695, 699, None, blocked=True))
        with transaction(self.path) as db:
            db.execute("DELETE FROM quota_access")
            # Simulate an older writer before and after a successful observation.
            db.execute("UPDATE allowance SET reading=? WHERE k=?", ("[701,710,20,false]", next_week.key()))
            db.execute("UPDATE allowance SET reading=? WHERE k=?", ("[702,710,null,false]", next_week.key()))
        self.db = Ledger(self.path)
        self.assertTrue(self.db.balance(next_week, 700).refused)
        self.assertFalse(self.db.balance(next_week, 702).refused)

    def test_old_clock_cannot_bypass_newer_denial(self):
        next_week = replace(WEEK, start=700, end=1400)
        for window in (WEEK, next_week):
            self.db.configure(window, Policy())
        self.db.observe(WEEK, Reading(690, 699, 20))
        self.db.observe(next_week, Reading(705, 710, None, blocked=True))
        self.assertTrue(self.db.balance(WEEK, 695).refused)
        self.assertTrue(self.db.balance(next_week, 704).refused)
        self.db.observe(next_week, Reading(706, 710, 20))
        self.assertTrue(self.db.balance(next_week, 705).refused)
        self.assertFalse(self.db.balance(next_week, 706).refused)

    def test_provider_denial_survives_rotation_and_only_new_evidence_clears_it(self):
        first = replace(WEEK, pool="provider")
        next_week = replace(first, start=700, end=1400, unit="bp")
        later = replace(next_week, start=1400, end=2100)
        other = replace(next_week, source="other")
        other_kind = replace(next_week, kind="session")
        for window in (first, next_week, later, other, other_kind):
            self.db.configure(window, Policy())
        self.db.observe(first, Reading(695, 699, None, blocked=True))
        with transaction(self.path) as db:
            db.execute("DELETE FROM quota_access")  # Before upgrading, only the reading existed.
        self.db = Ledger(self.path)
        self.assertTrue(self.db.balance(first, 699).blocked)
        self.assertTrue(self.db.balance(next_week, 700).blocked)
        self.assertNotEqual(self.book(TASK, option(next_week), at=700)["state"], "reserved")
        self.assertFalse(self.db.balance(other, 700).blocked)
        self.assertFalse(self.db.balance(other_kind, 700).blocked)

        self.db.observe(next_week, Reading(701, 710, None))
        self.assertTrue(self.db.balance(next_week, 701).blocked)
        self.db.observe(next_week, Reading(705, 710, 20))
        self.assertTrue(self.db.balance(next_week, 704).blocked)
        self.assertFalse(self.db.balance(next_week, 705).blocked)
        self.db.observe(next_week, Reading(706, 710, None))
        self.db.observe(first, Reading(696, 699, None, blocked=True))
        self.db = Ledger(self.path)
        self.assertFalse(self.db.balance(next_week, 710).blocked)
        self.assertFalse(self.db.balance(later, 1400).blocked)

    def test_codex_blocked_claude_works_ag_can_review(self):
        limited = replace(WEEK, source="codex")
        self.db.configure(limited, Policy(protect=True))
        self.db.observe(limited, Reading(1, 650, 0, blocked=True))
        codex = option(limited, name="model-a")
        claude = option(name="model-b", provider="anthropic")
        ag = option(name="model-c", provider="gemini", elapsed=10)
        check = option(name="model-c", provider="gemini", task=REVIEW)
        ck, cl, ak = [item.route.key() for item in (codex, claude, ag)]
        plan = ReviewPlan(REVIEW, (check,), {ck: ("codex", "a"), cl: ("claude", "b"), ak: ("ag", "c")}, ())
        # Fastest remaining worker would consume the only independent reviewer.
        self.assertEqual(place(self.db, TASK, [codex, ag, claude], 10)["route"], ak)
        out = place(self.db, TASK, [codex, ag, claude], 10, review_plan=plan, reserve=True)
        self.assertEqual((out["route"], out["reviews"][cl]["preview"]), (cl, ak))
        self.assertEqual(out["reasons"], {ck: "provider", ak: "no-review-route"})
        self.assertEqual(self.db.balance(WEEK, 11).unreflected, 3)
        # Lost acknowledgement, restart, and quota recovery cannot create a second assignment.
        self.db.observe(limited, Reading(11, 650, 35))
        again = place(Ledger(self.path), TASK, [codex], 12, review_plan=plan, reserve=True)
        self.assertEqual(again, dict(state="existing", route=cl, receipt="unconfirmed"))
        self.assertEqual(self.db.balance(limited, 12).unreflected, 0)

    def test_review_lineage_and_aliases_rechecked_before_booking(self):
        author, check = option(), option(name="alias", task=REVIEW)
        a, b = author.route.key(), check.route.key()
        plan = ReviewPlan(REVIEW, (check,), {a: ("alice", "a"), b: ("bob", "b")}, ())
        self.assertEqual(place(self.db, TASK, [author], 10, review_plan=plan)["state"], "preview")
        for changed in (replace(plan, contributors=None),
                        replace(plan, contributors=(("child", "B"),)),
                        replace(plan, contributors=(("BOB", "c"),)),
                        replace(plan, identities={a: ("alice", "b"), b: ("bob", "B")}),
                        replace(plan, identities={a: ("alice", "a")}),
                        replace(plan, candidates=(replace(check, independent=False),)),
                        replace(plan, candidates=(replace(check, approved_until=11),)),
                        replace(plan, required_by_route={})):
            result = place(self.db, TASK, [author], 11, review_plan=changed, reserve=True)
            self.assertEqual(result["state"], "waiting")
        self.assertEqual(self.db.balance(WEEK, 11).unreflected, 0)

    def test_review_budget_after_work_and_an_unrelated_assignment(self):
        author, check = option(n=25), option(n=11, name="b", task=REVIEW)
        a, b = author.route.key(), check.route.key()
        plan = ReviewPlan(REVIEW, (check,), {a: ("alice", "a"), b: ("bob", "b")}, ())
        out = place(self.db, TASK, [author], 10, review_plan=plan, reserve=True)
        self.assertEqual(out["reviews"][a]["rejected"], {b: "allocation"})
        other = replace(TASK, operation="independent")
        self.assertEqual(self.book(other, option(n=1, task=other))["state"], "reserved")
        self.assertEqual(self.db.balance(WEEK, 11).unreflected, 1)
        # The remaining review reserve is counted exactly once.
        allowed = replace(plan, candidates=(option(n=10, name="b", task=REVIEW),))
        out = place(self.db, TASK, [option(n=24)], 12, review_plan=allowed, reserve=True)
        self.assertEqual(out["state"], "reserved")
        self.assertEqual(self.db.balance(WEEK, 13, "review").available, 10)

    def test_unrelated_or_already_reserved_review_is_not_a_fresh_option(self):
        author, check = option(), option(name="b", task=REVIEW)
        a, b = author.route.key(), check.route.key()
        plan = ReviewPlan(REVIEW, (check,), {a: ("alice", "a"), b: ("bob", "b")}, ())
        for field in ("project", "contract", "tenant", "target", "purpose"):
            with self.assertRaises(ValueError):
                place(self.db, TASK, [author], 10, review_plan=replace(
                    plan, task=replace(REVIEW, **{field: "elsewhere"})))
        self.assertEqual(self.book(REVIEW, check)["state"], "reserved")
        out = place(self.db, TASK, [author], 11, review_plan=plan, reserve=True)
        self.assertEqual(out["reasons"][a], "existing-review")

    def test_host_scope_at_reservation_and_receipt_after_change(self):
        month = replace(WEEK, kind="monthly", end=3100)
        self.db.configure(month, Policy(cap=0))
        original = option()
        full = replace(original, needs=original.needs + (Need(month, 1),))
        key = original.route.key()
        self.assertEqual(place(self.db, TASK, [original], 10)["state"], "preview")
        # A new month limit is now applicable. Re-read the host declaration before reserving.
        for manifest in ({}, {key: full.needs}, {key: (Need(WEEK, 4),)}):
            answer = place(self.db, TASK, [original], 11, reserve=True, required_by_route=manifest)
            self.assertEqual(answer["reasons"][key], "scope-mismatch")
        self.assertEqual(self.db.balance(WEEK, 12).unreflected, 0)
        result = place(self.db, TASK, [full], 12, reserve=True, required_by_route={key: full.needs})
        self.assertEqual(result["reasons"][key], "allocation")
        self.db.configure(month, Policy(cap=1))
        result = place(self.db, TASK, [full], 13, reserve=True, required_by_route={key: full.needs[::-1]})
        self.assertEqual(result["state"], "reserved")
        self.assertEqual(place(self.db, TASK, [], 14, reserve=True, required_by_route={})["state"], "existing")
        self.assertEqual(self.db.balance(WEEK, 15).unreflected, 3)

    def test_shared_benchmark_reserve_in_either_order(self):
        for first in ("work", "benchmark"):
            window = replace(WEEK, pool=first)
            self.db.configure(window, Policy(cap=10, benchmark=3))
            jobs = {"work": 7, "benchmark": 3}
            for purpose in [first, next(k for k in jobs if k != first)]:
                job = replace(TASK, operation=f"{first}-{purpose}", purpose=purpose)
                item = option(w=window, n=jobs[purpose], task=job)
                self.assertEqual(self.book(job, item, pin=item.route.key())["state"], "reserved")
                if purpose == "work":
                    extra = replace(TASK, operation=f"{first}-extra")
                    self.assertEqual(self.book(extra, option(window, 1, task=extra))["state"], "waiting")
            self.assertEqual(self.db.balance(window, 11).unreflected, 10)
            self.db.settle(replace(TASK, operation=f"{first}-benchmark").key(), {window: 1}, 12)
            self.assertEqual(self.db.balance(window, 13).available, 0)
            self.assertEqual(self.db.balance(window, 13, "benchmark").available, 2)

    def test_protected_purposes_and_legacy_policy(self):
        from runtime import transaction
        for policy in (Policy(cap=4, emergency=1, review=2, benchmark=2),
                       Policy(benchmark=1), Policy(cap=5, benchmark=True)):
            with self.assertRaises(ValueError):
                self.db.configure(WEEK, policy)
        self.db.configure(WEEK, Policy(review=5, emergency=3, benchmark=2, protect=True))
        self.assertEqual(self.db.balance(WEEK, 10).available, 25)
        self.assertEqual(self.db.balance(WEEK, 10, "benchmark").available, 27)
        self.db.configure(WEEK, Policy(review=5, emergency=3, protect=True))
        with transaction(self.path) as db:
            row = db.execute("SELECT policy FROM allowance WHERE k=?", (WEEK.key(),)).fetchone()
            self.assertEqual(row[0], "[null, 5, 3, true]")
        self.assertEqual(self.db.balance(WEEK, 10).available, 27)

    def test_three_projects_nine_sessions_and_one_shared_pool(self):
        self.assertEqual(self.book(TASK, option(n=7))["state"], "reserved")
        self.assertEqual(self.db.balance(WEEK, 10).available, 18)
        gate = Barrier(9)
        def request(i):
            job = replace(TASK, project=f"p{i % 3}", operation=f"op{i}")
            # All callers see the same preflight. Every reservation must check again.
            self.assertEqual(place(self.db, job, [option(task=job)], 11)["state"], "preview")
            gate.wait(5)
            return job, self.book(job, option(task=job), at=12)["state"]
        with ThreadPoolExecutor(max_workers=9) as pool:
            results = list(pool.map(request, range(9)))
        booked = [job for job, state in results if state == "reserved"]
        self.assertEqual(len(booked), 6)
        self.assertEqual(sum(state == "waiting" for job, state in results), 3)
        self.assertEqual(self.book(booked[0], option(), at=13)["state"], "existing")
        self.assertEqual(self.db.balance(WEEK, 14).available, 0)
        review = option(n=10, task=REVIEW)
        for independence in (None, False):
            denied = self.book(REVIEW, replace(review, independent=independence), at=14)
            self.assertEqual(denied["reasons"][review.route.key()], "reviewer")
        self.assertEqual(self.book(REVIEW, review, at=15)["state"], "reserved")
        self.assertEqual(self.db.balance(WEEK, 15).unreflected, 35)

    def test_nine_duplicate_requests_and_unchanged_reservation_after_restart(self):
        with ThreadPoolExecutor(max_workers=9) as pool:
            outputs = list(pool.map(lambda i: self.book(TASK, option()), range(9)))
        self.assertEqual(sum(o["state"] == "reserved" for o in outputs), 1)
        self.assertEqual(sum(o["state"] == "existing" for o in outputs), 8)
        reopened = Ledger(self.path)
        self.assertEqual(reopened.balance(WEEK, 11).unreflected, 3)
        self.assertEqual(place(reopened, TASK, [option()], 11, reserve=True)["receipt"], "unconfirmed")

    def test_wait_for_reservation_lock_rechecks_committed_denial_and_capacity(self):
        from functools import partial
        from unittest.mock import Mock, patch
        import placement as pl
        import runtime as rt

        def busy():
            err = sqlite3.OperationalError("injected contention")
            err.sqlite_errorcode = sqlite3.SQLITE_BUSY
            return err

        for case, expected_reason in (("denial", "provider"), ("capacity", "allocation")):
            with self.subTest(case=case):
                d = TemporaryDirectory()
                self.addCleanup(d.cleanup)
                path = Path(d.name) / "ledger.sqlite"
                ledger = Ledger(path)
                ledger.configure(WEEK, Policy(protect=True, review=10))
                ledger.observe(WEEK, Reading(1, 650, 35))
                writer = sqlite3.connect(path, isolation_level=None)
                writer.row_factory = sqlite3.Row
                self.addCleanup(writer.close)
                writer.execute("BEGIN IMMEDIATE")
                if case == "denial":
                    writer.execute("INSERT INTO quota_access VALUES(?, 10, 1)", (WEEK.key(),))
                else:
                    other = replace(TASK, operation="other")
                    self.assertEqual(
                        pl.place_in(writer, other, (option(n=25, task=other),), 10, reserve=True)["state"],
                        "reserved")
                released = {"done": False}
                open_db = sqlite3.connect

                class ReleaseOnBusy(sqlite3.Connection):
                    def execute(self, sql, *params):
                        if sql == "BEGIN IMMEDIATE" and not released["done"]:
                            try:
                                return super().execute(sql, *params)
                            except sqlite3.OperationalError as error:
                                if error.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                                    released["done"] = True
                                    writer.commit()
                                raise
                        return super().execute(sql, *params)

                with (patch.object(rt.sqlite3, "connect", partial(open_db, factory=ReleaseOnBusy)),
                      patch.object(rt, "lock_step", partial(rt.lock_step, short=True))):
                    out = place(ledger, TASK, (option(n=3),), 10, reserve=True)
                self.assertTrue(released["done"])
                self.assertEqual(out["state"], "waiting")
                self.assertEqual(out["reasons"][option().route.key()], expected_reason)
                with transaction(path) as db:
                    expected_rows = 0 if case == "denial" else 1
                    self.assertEqual(db.execute("SELECT count(*) FROM placements").fetchone()[0], expected_rows)
                    self.assertEqual(db.execute("SELECT count(*) FROM portions").fetchone()[0], expected_rows)

        # Distinguish failure before lock acquisition from failure at commit: never retry the body.
        for stage in ("before_lock", "commit"):
            with self.subTest(stage=stage):
                d = TemporaryDirectory()
                self.addCleanup(d.cleanup)
                path = Path(d.name) / "ledger.sqlite"
                ledger = Ledger(path)
                ledger.configure(WEEK, Policy(protect=True, review=10))
                ledger.observe(WEEK, Reading(1, 650, 35))
                calls = Mock(wraps=pl.place_in)
                open_db = sqlite3.connect

                class FailStage(sqlite3.Connection):
                    def execute(self, sql, *params):
                        if stage == "before_lock" and sql == "BEGIN IMMEDIATE":
                            raise busy()
                        return super().execute(sql, *params)

                    def __exit__(self, *exc):
                        if stage == "commit" and exc[0] is None:
                            super().rollback()
                            raise busy()
                        return super().__exit__(*exc)

                with (patch.object(pl, "place_in", calls),
                      patch.object(rt.sqlite3, "connect", partial(open_db, factory=FailStage)),
                      self.assertRaises(sqlite3.OperationalError)):
                    place(ledger, TASK, (option(n=3),), 10, reserve=True)
                self.assertEqual(calls.call_count, 0 if stage == "before_lock" else 1)
                with transaction(path) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM placements").fetchone()[0], 0)
                    self.assertEqual(db.execute("SELECT count(*) FROM portions").fetchone()[0], 0)

    def test_wrong_review_role_cannot_skip_independence(self):
        role = replace(REVIEW, purpose="work")
        self.assertEqual(self.book(role, replace(option(task=role), independent=False))["state"], "waiting")

    def test_review_first_and_official_reconciliation(self):
        self.book(TASK, option(n=7))
        self.book(REVIEW, option(n=10, task=REVIEW))
        self.assertEqual(self.db.balance(WEEK, 10).available, 18)
        self.db.settle(REVIEW.key(), {WEEK: 8}, 11)
        self.db.settle(REVIEW.key(), {WEEK: 8}, 11)
        self.assertEqual(self.db.balance(WEEK, 11).protected, 2)
        self.assertEqual(self.db.balance(WEEK, 11).available, 18)
        # 8 confirmed for review, 2 units of unrelated consumption.
        fresh = Reading(12, 640, 25)
        for _ in range(2):
            self.db.observe(WEEK, fresh, reflected=(REVIEW.key(),))
        balance = self.db.balance(WEEK, 13)
        self.assertEqual((balance.unreflected, balance.available), (7, 16))
        with self.assertRaises(ValueError):
            self.db.observe(WEEK, fresh, reflected=(TASK.key(),))
        with self.assertRaises(ValueError):
            self.db.settle(REVIEW.key(), {WEEK: 0}, 13)

    def test_advisory_and_real_denial_and_local_cap(self):
        # A rounded display or a missing estimate is not a new hard stop.
        self.db.configure(WEEK, Policy())
        self.db.observe(WEEK, Reading(3, 20, 0))
        self.assertTrue(self.book(TASK, option())["warning"])
        self.db.observe(WEEK, Reading(15, 20, 0, blocked=True))
        job = replace(TASK, operation="next")
        self.assertEqual(self.book(job, option(task=job), at=16)["state"], "waiting")
        self.db.observe(WEEK, Reading(17, 25, None))
        self.assertEqual(self.book(job, option(task=job), at=30)["state"], "waiting")
        self.db.observe(WEEK, Reading(31, 50, 29))
        self.assertEqual(self.book(job, option(task=job), at=33)["state"], "reserved")
        self.db.configure(WEEK, Policy(cap=6))
        self.assertEqual(self.db.balance(WEEK, 60).local_left, 0)

    def test_host_ceiling_and_emergency_include_overrun_and_benchmark(self):
        self.db.configure(WEEK, Policy(cap=10, emergency=4))
        bench = replace(TASK, purpose="benchmark", operation="trial")
        opt = replace(option(n=5, task=bench), proof=None)
        self.assertEqual(self.book(bench, opt)["state"], "waiting")
        self.assertEqual(self.book(bench, opt, pin=opt.route.key())["state"], "reserved")
        self.db.settle(bench.key(), {WEEK: 6}, 11)
        self.db.observe(WEEK, Reading(12, 600, 30), reflected=(bench.key(),))
        self.assertEqual(self.book(TASK, option(n=1), at=13)["state"], "waiting")
        emergency = replace(TASK, purpose="emergency")
        self.assertEqual(self.book(emergency, option(n=4, task=emergency), at=14)["state"], "reserved")
        self.assertEqual(self.db.balance(WEEK, 14).local_left, 0)

    def test_session_recovery_week_expiry_and_late_report(self):
        self.db.configure(SHORT, Policy(protect=True))
        opt = replace(option(), needs=(Need(WEEK, 3), Need(SHORT, 1)))
        self.assertEqual(self.book(TASK, opt)["state"], "waiting")
        self.assertEqual(self.db.balance(WEEK, 10).unreflected, 0)
        self.db.observe(SHORT, Reading(10, 100, 9))
        self.db.observe(WEEK, Reading(11, 620, None))
        self.assertEqual(self.book(TASK, opt, at=12)["state"], "waiting")
        self.assertFalse(self.db.observe(WEEK, Reading(9, 500, 30)))
        self.db.observe(WEEK, Reading(13, 600, 20))
        self.assertEqual(self.book(TASK, opt, at=15)["state"], "reserved")
        self.assertTrue(self.db.balance(WEEK, 600).blocked)
        self.assertEqual(self.db.balance(WEEK, 700).state, "period")
        following = replace(WEEK, start=700, end=1400)
        self.db.configure(following, Policy(protect=True))
        self.assertTrue(self.db.balance(following, 705).blocked)
        self.db.observe(following, Reading(710, 1200, 23))
        self.db.settle(TASK.key(), {WEEK: 4, SHORT: 2}, 711)
        self.db.observe(WEEK, Reading(90, 650, 1))
        self.assertEqual(self.db.balance(following, 712).available, 23)
        self.assertEqual(self.book(TASK, option(w=following), at=712)["state"], "existing")
        with self.assertRaises(ValueError):
            self.db.configure(replace(WEEK, end=701), Policy())
        with self.assertRaises(ValueError):
            self.db.observe(following, Reading(100, 900, 99))

    def cross(self, *, purpose="work", used=None, at=705, launched=True, policy=Policy(protect=True), **changes):
        """Book 3 in WEEK, optionally start and settle it, then open the next period with 30 left."""
        job = replace(TASK, purpose=purpose, suite=REVIEW.suite if purpose == "review" else SUITE)
        self.assertEqual(self.book(job, option(task=job))["state"], "reserved")
        if launched:
            with transaction(self.path) as db:
                launch_in(db, job.key(), 20)
        if used is not None:
            self.db.settle(job.key(), {WEEK: used}, at)
        following = replace(WEEK, start=700, end=1400, **changes)
        self.db.configure(following, policy)
        self.db.observe(following, Reading(702, 1300, 30))
        return job.key(), following

    def test_run_across_the_boundary_is_held_until_reconciled(self):
        op, following = self.cross()
        balance = self.db.balance(following, 703)
        self.assertEqual((balance.unreflected, balance.unattributed, balance.available), (3, 3, 27))
        with self.assertRaises(ValueError):
            self.db.observe(following, Reading(704, 1300, 26), reflected=(op,))
        # Usage above the estimate stays deducted until an official value covers it.
        self.db.settle(op, {WEEK: 5}, 705)
        self.assertEqual(Ledger(self.path).balance(following, 706).available, 25)
        with self.assertRaises(ValueError):
            self.db.observe(following, Reading(704, 1300, 26), reflected=(op,))
        for _ in range(2):
            self.db.observe(following, Reading(710, 1300, 26), reflected=(op,))
        balance = self.db.balance(following, 711)
        self.assertEqual((balance.unreflected, balance.available), (0, 26))

    def test_late_report_leaves_the_new_cap_only_with_proof_of_an_earlier_end(self):
        op, following = self.cross(used=4, policy=Policy(cap=10, protect=True))
        def state():
            b = self.db.balance(following, 720)
            return b.local_left, b.unattributed
        self.assertEqual(state(), (6, 4))
        # The official value alone neither attributes the usage nor refunds the cap.
        self.db.observe(following, Reading(710, 1300, 30), reflected=(op,))
        self.assertEqual(state(), (6, 4))
        for ended, evidence, at in ((699, "", 712), (699, "unknown", 712), (713, "log", 712),
                                    (19, "log", 712), (706, "log", 712)):
            with self.subTest(ended=ended, evidence=evidence), self.assertRaises(ValueError):
                self.db.close_run(op, ended, evidence, at)
        for _ in range(2):
            self.db.close_run(op, 699, "log", 712)
        self.assertEqual(state(), (10, 0))
        with self.assertRaises(ValueError):
            self.db.close_run(op, 698, "log", 713)

    def test_usage_at_or_after_the_boundary_stays_in_both_caps(self):
        op, following = self.cross(used=4, policy=Policy(cap=10))
        self.db.close_run(op, 700, "log", 712)
        balance = self.db.balance(following, 720)
        self.assertEqual((balance.local_left, balance.unattributed), (6, 0))
        # A later period is unaffected once the settlement and the end precede it.
        third = replace(following, start=1400, end=2100)
        self.db.configure(third, Policy(cap=10))
        self.assertEqual(self.db.balance(third, 1400).local_left, 10)

    def test_unsettled_run_follows_every_period_until_its_end_is_confirmed(self):
        op, following = self.cross(policy=Policy(cap=10))
        third = replace(following, start=1400, end=2100)
        self.db.configure(third, Policy(cap=10))
        lefts = lambda: [self.db.balance(w, w.start).local_left for w in (following, third)]  # noqa: E731
        self.assertEqual(lefts(), [7, 7])
        with self.assertRaises(ValueError):
            self.db.close_run(op, 1402, "log", 1401)  # not over yet when confirmed
        self.db.close_run(op, 800, "log", 1401)
        self.assertEqual(lefts(), [7, 10])
        self.assertEqual(self.db.balance(WEEK, 1401).unreflected, 3)  # usage itself is still unconfirmed

    def test_only_a_started_run_without_an_earlier_settlement_is_held(self):
        for label, options in (("unstarted", dict(launched=False)), ("start unknown", dict(launched=False, used=3)),
                               ("settled before", dict(used=3, at=600)), ("no usage", dict(used=0)),
                               ("other pool", dict(pool="else"))):
            with self.subTest(label):
                self.setUp()
                op, following = self.cross(**options)
                self.assertEqual(self.db.balance(following, 703).available, 30)
                if not options.get("launched", True):
                    with self.assertRaises(ValueError):
                        self.db.close_run(op, 690, "log", 712)
        with transaction(self.path) as db, self.assertRaises(ValueError):
            launch_in(db, "unbooked", 20)

    def test_carried_review_does_not_release_the_new_review_share(self):
        _, following = self.cross(purpose="review", policy=Policy(protect=True, review=10))
        self.assertEqual(self.db.balance(following, 703).available, 17)
        self.assertEqual(self.db.balance(following, 703, "review").available, 27)

    def test_changed_unit_holds_new_bookings_until_attributed(self):
        for cap, after_official in ((None, "reserved"), (10, "waiting")):
            with self.subTest(cap=cap):
                self.setUp()
                op, following = self.cross(unit="calls", policy=Policy(cap=cap, protect=True))
                self.db.settle(op, {WEEK: 3}, 705)
                def attempt(name, at):
                    job = replace(TASK, operation=name)
                    return self.book(job, option(following, task=job), at=at)["state"]
                self.assertEqual(attempt("one", 706), "waiting")
                self.db.observe(following, Reading(710, 1300, 26), reflected=(op,))
                self.assertEqual(attempt("two", 711), after_official)
                self.db.close_run(op, 699, "log", 712)
                self.assertEqual(attempt("three", 713), "reserved")

    def test_end_and_settlement_keep_their_order_in_any_arrival(self):
        def launch(op, at):
            with transaction(self.path) as db:
                launch_in(db, op, at)
        for settled, accepted in ((20, False), (650, False), (698, False), (699, True), (705, True)):
            for first in ("close", "settle"):
                with self.subTest(settled=settled, first=first):
                    self.setUp()
                    self.book(TASK, option())
                    op = TASK.key()
                    launch(op, 20)
                    close = lambda: self.db.close_run(op, 699, "log", 705)  # noqa: E731
                    settle = lambda: self.db.settle(op, {WEEK: 3}, settled)  # noqa: E731
                    calls = [close, settle] if first == "close" else [settle, close]
                    if accepted:
                        for call in calls * 2:
                            call()
                    else:  # The first record stands and its replay is harmless. The other one is refused.
                        for _ in range(2):
                            calls[0]()
                            with self.assertRaises(ValueError):
                                calls[1]()
                    # Refusing a settlement leaves the reservation, never a free share.
                    self.assertEqual(self.db.balance(WEEK, 60).unreflected, 3)
                    with self.assertRaises(ValueError):
                        launch(op, 21)
                    launch(op, 20)

    def test_settlement_stamped_before_the_start_cannot_place_the_usage(self):
        def run(settled, policy=Policy(cap=10, protect=True)):
            self.setUp()
            self.book(TASK, option())
            with transaction(self.path) as db:
                launch_in(db, TASK.key(), 690)
            for _ in range(2):
                self.db.settle(TASK.key(), {WEEK: 3}, settled)
            later = [replace(WEEK, start=700 * n, end=700 * (n + 1)) for n in (1, 2)]
            for w in later:
                self.db.configure(w, policy)
                self.db.observe(w, Reading(w.start + 1, w.end, 30))
            return TASK.key(), *later
        def rooms(*windows):
            return [(b.local_left, b.available, b.unattributed)
                    for b in (self.db.balance(w, w.start + 10) for w in windows)]
        held, free = (7, 7, 3), (10, 10, 0)

        op, second, third = run(690)  # ordinary clock: settled in the old period
        self.assertEqual(rooms(second, third), [free, free])
        op, second, third = run(680)
        self.assertEqual(rooms(second, third), [held, held])
        for ended, at in ((689, 712), (713, 712)):
            with self.subTest(ended=ended), self.assertRaises(ValueError):
                self.db.close_run(op, ended, "log", at)
        for _ in range(2):
            self.db.close_run(op, 690, "log", 712)
        self.assertEqual(rooms(second, third), [free, free])
        self.db.settle(op, {WEEK: 3}, 680)  # a replay after the recovery is still harmless
        with self.assertRaises(ValueError):
            self.db.settle(op, {WEEK: 4}, 680)

        op, second, third = run(680)  # confirmed to reach the next period
        self.db.close_run(op, 701, "log", 712)
        self.assertEqual(rooms(second, third), [(7, 7, 0), free])

        op, second, third = run(680)  # an official value bounds the usage for later periods only
        self.db.observe(second, Reading(720, 1400, 27), reflected=(op,))
        self.assertEqual(rooms(second, third), [held, free])

    def test_reconciliation_cannot_precede_usage_even_after_a_clock_fault(self):
        for end_first in (True, False):
            with self.subTest(end_first=end_first):
                self.setUp()
                op, following = self.cross(launched=False, policy=Policy(cap=10, protect=True))
                with transaction(self.path) as db:
                    launch_in(db, op, 695)
                self.db.settle(op, {WEEK: 3}, 690)
                with self.assertRaises(ValueError):
                    self.db.observe(WEEK, Reading(692, 700, 27), reflected=(op,))
                def close():
                    self.db.close_run(op, 750, "log", 760)
                def reflect(at=720):
                    self.db.observe(following, Reading(at, 1300, 27), reflected=(op,))
                first, second = (close, reflect) if end_first else (reflect, close)
                first()
                with self.assertRaises(ValueError):
                    second()
                before = self.db.balance(following, 761)
                self.assertEqual((before.local_left, before.unreflected), (7, 3 if end_first else 0))
                if end_first:
                    reflect(750)
                    self.assertEqual(self.db.balance(following, 761).unreflected, 0)

    def test_legacy_writers_cannot_backdate_a_confirmed_run(self):
        op, following = self.cross(policy=Policy(cap=10, protect=True))
        self.db.close_run(op, 750, "log", 760)
        with self.assertRaises(sqlite3.IntegrityError), transaction(self.path) as db:
            db.execute("UPDATE portions SET actual=1,settled=650 WHERE op=?", (op,))
        self.assertEqual(self.db.balance(following, 761).local_left, 7)
        self.db.settle(op, {WEEK: 4}, 750)
        self.assertEqual(self.db.balance(following, 761).local_left, 6)

    def test_advisory_unit_change_does_not_impose_a_cap(self):
        _, following = self.cross(unit="calls", policy=Policy())
        self.db.observe(following, Reading(715, 1300, None))
        job = replace(TASK, operation="next")
        self.assertEqual(self.book(job, option(following, task=job), at=720)["state"], "reserved")
        self.db.observe(following, Reading(725, 1300, 10, blocked=True))
        self.assertTrue(self.db.balance(following, 730).blocked)

    def test_start_cannot_follow_its_settlement(self):
        self.book(TASK, option())
        self.db.settle(TASK.key(), {WEEK: 0}, 15)  # proved not started
        with transaction(self.path) as db, self.assertRaises(ValueError):
            launch_in(db, TASK.key(), 16)

    def test_racing_end_and_earlier_settlement_accept_exactly_one(self):
        for _ in range(8):
            self.setUp()
            self.book(TASK, option())
            op, gate = TASK.key(), Barrier(2)
            with transaction(self.path) as db:
                launch_in(db, op, 20)
            def attempt(call):
                gate.wait()
                try:
                    call()
                    return True
                except ValueError:
                    return False
            with ThreadPoolExecutor(2) as pool:
                done = list(pool.map(attempt, (lambda: self.db.close_run(op, 699, "log", 705),
                                               lambda: self.db.settle(op, {WEEK: 3}, 650))))
            self.assertEqual(sum(done), 1)

    def test_confirmed_usage_in_another_unit_waits_for_a_later_period(self):
        op, following = self.cross(unit="calls", used=3, policy=Policy(cap=10, protect=True))
        self.db.close_run(op, 700, "log", 712)  # also spent in this period
        def attempt(name, w, at):
            job = replace(TASK, operation=name)
            item = option(w, task=job)
            item = replace(item, approved_until=2000, proof=replace(item.proof, expires_at=2000))
            got = self.book(job, item, at=at)
            return got["state"], *got.get("reasons", {}).values()
        self.assertEqual(attempt("one", following, 713), ("waiting", "carried-unit"))
        self.db.observe(following, Reading(720, 1300, 26), reflected=(op,))
        balance = self.db.balance(following, 721)
        self.assertEqual((balance.blocked, balance.unmatched, balance.local_left), (True, True, 10))
        self.assertEqual(attempt("two", following, 721), ("waiting", "carried-unit"))
        with self.assertRaises(ValueError):  # Evidence cannot be rewritten to end the wait.
            self.db.close_run(op, 699, "log", 722)
        # A higher cap is not a conversion. Only the period after both times is free.
        self.db.configure(following, Policy(cap=1000, protect=True))
        self.assertEqual(attempt("three", following, 723), ("waiting", "carried-unit"))
        third = replace(following, start=1400, end=2100)
        self.db.configure(third, Policy(cap=10, protect=True))
        self.db.observe(third, Reading(1400, 2000, 26))
        with self.subTest("provider denial keeps its own reason"):
            self.db.observe(third, Reading(1401, 2000, 26, blocked=True))
            self.assertEqual(attempt("four", third, 1402), ("waiting", "provider"))
            self.db.observe(third, Reading(1403, 2000, 26))
        self.assertEqual(attempt("five", third, 1404)[0], "reserved")

    def test_wait_reason_names_the_condition_that_binds_first(self):
        def wait(policy, *readings, at=720):
            self.setUp()
            _, following = self.cross(unit="calls", used=3, policy=policy)
            with transaction(self.path) as db:
                db.execute("UPDATE allowance SET reading=NULL WHERE k=?", (following.key(),))
            for reading in readings:
                self.db.observe(following, reading)
            job = replace(TASK, operation="next")
            got = self.book(job, option(following, task=job), at=at)
            self.assertTrue(self.db.balance(following, at).unmatched)
            return list(got["reasons"].values())
        cap, protected = Policy(cap=10), Policy(cap=10, protect=True)
        denial = Reading(710, 1300, 30, blocked=True)
        for label, policy, readings, expected in (
                ("no value needed", cap, (), "carried-unit"),
                ("expired value not needed", cap, (Reading(710, 715, 30),), "carried-unit"),
                ("fresh value", protected, (Reading(710, 1300, 30),), "carried-unit"),
                ("value required", protected, (), "missing"),
                ("expired value required", protected, (Reading(710, 715, 30),), "stale"),
                ("denied", cap, (denial,), "provider"),
                ("denied and protected", protected, (denial,), "provider"),
                # As without a carried unit: a failed probe keeps the denial and reports the missing value.
                ("denied, then unreadable", cap, (denial, Reading(711, 1300, None)), "missing")):
            with self.subTest(label):
                self.assertEqual(wait(policy, *readings), [expected])

    def test_confirmed_zero_usage_needs_no_attribution_in_another_unit(self):
        _, following = self.cross(used=0, unit="calls")
        job = replace(TASK, operation="next")
        self.assertEqual(self.book(job, option(following, task=job), at=706)["state"], "reserved")

    def test_parent_child_and_shared_budget_all_or_nothing(self):
        parent = replace(WEEK, source="harness", pool="parent", unit="calls")
        self.db.configure(parent, Policy(cap=1))
        a = replace(option(), needs=(Need(WEEK, 3), Need(parent, 1)))
        self.book(TASK, a)
        next_job = replace(TASK, operation="second")
        self.assertEqual(self.book(next_job, replace(a, task=next_job))["state"], "waiting")
        self.assertEqual(self.db.balance(WEEK, 10).available, 22)
        with self.assertRaises(ValueError):
            self.db.settle(TASK.key(), {WEEK: 1}, 12)
        self.db.settle(TASK.key(), {WEEK: 0, parent: 0}, 12)  # proved not started
        self.assertEqual(self.db.balance(parent, 13).available, 1)
        self.assertEqual(self.db.balance(WEEK, 13).available, 25)

    def test_retry_conflict_cancelled_grant_and_new_contract(self):
        self.assertEqual(self.book(TASK, replace(option(), approved_until=10))["state"], "waiting")
        self.assertEqual(self.book(TASK, option())["state"], "reserved")
        other = replace(TASK, target="new-sha")
        self.assertEqual(self.book(other, option())["state"], "conflict")
        other = replace(TASK, contract="other")
        self.assertEqual(self.book(other, option())["state"], "waiting")
        alt = replace(WEEK, contract="other")
        self.db.configure(alt, Policy(cap=8))
        self.assertEqual(self.book(other, option(w=alt, task=other))["state"], "reserved")
        self.assertEqual(self.db.balance(WEEK, 10).available, 22)

    def test_different_model_or_stage_requires_rebenchmark_auto_only(self):
        a = option()
        b = option(name="b", elapsed=300)
        for ch in (dict(model="new"), dict(epoch="v2"), dict(constraints="changed")):
            new = replace(a, route=replace(a.route, **ch))
            data = place(self.db, TASK, (new, b), 10)
            self.assertEqual(data["route"], b.route.key())
            self.assertEqual(data["reasons"][new.route.key()], "benchmark-route")
            self.assertEqual(data["retest"], [new.route.key()])
        self.assertEqual(place(self.db, REVIEW, (replace(a, task=REVIEW),), 10)["state"], "waiting")
        self.assertEqual(place(self.db, TASK, (a,), 10, pin=b.route.key())["state"], "waiting")
        self.assertEqual(self.book(TASK, new, pin=new.route.key())["state"], "reserved")
        self.assertEqual(self.db.balance(WEEK, 10).available, 22)

    def test_accuracy_then_pressure_and_latency_under_equal_conditions(self):
        a = option(n=6, elapsed=50)
        b = option(n=3, name="b", elapsed=300)
        c = option(n=1, name="c", correct=2, elapsed=10)
        self.assertEqual(place(self.db, TASK, (a, b, c), 10)["route"], b.route.key())
        self.assertEqual(place(self.db, TASK, (replace(a, needs=b.needs), b, c), 10)["route"], a.route.key())
        busy = replace(b, needs=(Need(WEEK, 3, upcoming=30),))
        self.assertEqual(place(self.db, TASK, (busy, a), 10)["route"], a.route.key())
        self.assertTrue(place(self.db, TASK, (busy,), 10)["warning"])
        strict = replace(TASK, min_correct=3)
        self.assertEqual(place(self.db, strict, (replace(c, task=strict),), 10)["state"], "waiting")
        self.assertEqual(self.db.balance(WEEK, 10).unreflected, 0)

    def test_no_pinned_escape_or_silent_reassignment(self):
        for n, expected in [(0, "benchmark-required"), (1, "quality")]:
            a = option(correct=n)
            result = self.book(TASK, a, pin=a.route.key())
            self.assertEqual(result["reasons"][a.route.key()], expected)
        self.assertEqual(self.book(replace(TASK, target="changed"), option())["state"], "waiting")
        self.book(TASK, option())
        replay = self.book(TASK, option(name="b"))
        self.assertEqual((replay["route"], replay["receipt"]), (option().route.key(), "unconfirmed"))
        self.db.settle(TASK.key(), {WEEK: 1}, 14)
        self.assertEqual(self.book(TASK, option(), at=15)["receipt"], "settled")

    def test_observed_pace_rebalances_without_daily_cap(self):
        self.assertIsNone(self.db.forecast(WEEK, 0, 5))
        self.book(TASK, option(n=5))
        self.db.settle(TASK.key(), {WEEK: 5}, 15)
        future = self.db.forecast(WEEK, 0, 100)
        self.assertEqual(future, dict(observed=5, projected=30, until=700, shortfall=10))
        later = replace(TASK, operation="second")
        a = replace(option(task=later), needs=(Need(WEEK, 3, future["projected"]),))
        other = replace(WEEK, source="alternate")
        self.db.configure(other, Policy(cap=12))
        b = option(other, 3, "b", task=later)
        self.assertEqual(place(self.db, later, (a, b), 100)["route"], b.route.key())
        result = self.book(later, a, at=100)
        self.assertTrue(result["warning"])
        self.assertEqual(result["state"], "reserved")

    def test_rebenchmark_new_generation_for_only_the_measured_stage(self):
        old = option()
        fallback = option(name="fallback", elapsed=500)
        generation = replace(old.route, epoch="2")
        new = replace(old, route=generation)
        before = place(self.db, TASK, [new, fallback], 15)
        self.assertEqual(before["route"], fallback.route.key())
        self.assertEqual(before["retest"], [generation.key()])
        verified = replace(new, proof=replace(old.proof, route_key=generation.key(), judged_at=16))
        after = place(self.db, TASK, [verified, fallback], 17)
        self.assertEqual(after["route"], generation.key())
        self.assertEqual(after["retest"], [])
        other = place(self.db, REVIEW, [replace(verified, task=REVIEW)], 18)
        self.assertEqual(other["retest"], [generation.key()])

    def test_t3_projection_and_fallback_to_another_approved_provider(self):
        payload = dict(checkedAt="2026-12-24T00:00:00Z", windows=[
            dict(id="secondary", kind="weekly", label="Weekly", usedPercent=65, resetsAt="2026-12-31T00:00:00Z")])
        reading = read_limits(payload, "a", "codex")
        row, = reading["windows"]
        start = reading["checked_ms"]
        quota = Window("org", "plan", "acct", "shared", row["kind"], start, row["reset_ms"], "bp")
        self.db.configure(quota, Policy(protect=True, review=1000))
        self.db.observe(quota, window_reading(reading, "secondary", quota, start+60000))
        with self.assertRaises(ValueError):
            window_reading(reading, "secondary", replace(quota, end=quota.end+1), start+60000)
        self.assertIsNone(window_reading(reading, "missing", quota, start+60000).remaining)
        a = option(quota, n=2600)
        alt = replace(quota, source="other")
        self.db.configure(alt, Policy(cap=7000))
        b = option(alt, n=1200, name="b")
        driver = replace(b.route, provider="anthropic")
        b = replace(b, route=driver, proof=replace(b.proof, route_key=driver.key()))
        def current(o):
            return replace(o, approved_until=start+60000, proof=replace(o.proof, judged_at=start, expires_at=start+60000))
        result = self.book(TASK, current(a), current(b), at=start+1)
        self.assertEqual(result["route"], driver.key())
        self.assertEqual(self.db.balance(quota, start+2).available, 2500)
        self.assertEqual(self.db.balance(alt, start+2).available, 5800)

    def test_place_commit_busy_with_reader_lock_rolls_back_without_retry(self):
        from unittest.mock import Mock, patch
        import placement as pl
        import runtime as rt

        open_ = sqlite3.connect
        reader = open_(self.path, isolation_level=None)
        self.addCleanup(reader.close)
        real_place_in = pl.place_in

        def place_in_then_hold_reader(*args, **kwargs):
            result = real_place_in(*args, **kwargs)
            reader.execute("BEGIN")
            reader.execute("SELECT * FROM placements").fetchall()
            return result

        def connect(path, **kwargs):
            return open_(path, **{**kwargs, "timeout": 0.025})

        calls = Mock(side_effect=place_in_then_hold_reader)
        with (patch.object(pl, "place_in", calls),
              patch.object(rt.sqlite3, "connect", connect)):
            with self.assertRaises(sqlite3.OperationalError) as raised:
                self.book(TASK, option())
        self.assertEqual(raised.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
        calls.assert_called_once()
        reader.rollback()
        with transaction(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM placements").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM portions").fetchone()[0], 0)
        self.assertEqual(self.db.balance(WEEK, 11).unreflected, 0)
        self.assertEqual(self.book(TASK, option())["state"], "reserved")

    def test_place_clock_callable_rechecks_expiry_after_lock_wait(self):
        from functools import partial
        from unittest.mock import patch
        import runtime as rt

        for case, after_wait, expected_state, expected_reason in (
                ("expired", 12, "waiting", "permission"),
                ("within_limit", 11, "reserved", None)):
            with self.subTest(case=case):
                d = TemporaryDirectory()
                self.addCleanup(d.cleanup)
                path = Path(d.name) / "ledger.sqlite"
                ledger = Ledger(path)
                ledger.configure(WEEK, Policy(protect=True, review=10))
                ledger.observe(WEEK, Reading(1, 650, 35))
                approved_until = 11 if case == "expired" else 12
                opt = replace(option(n=3), approved_until=approved_until)

                writer = sqlite3.connect(path, isolation_level=None)
                self.addCleanup(writer.close)
                writer.execute("BEGIN IMMEDIATE")

                now = [10]
                released = {"done": False}
                reads = []
                open_db = sqlite3.connect

                def clock():
                    reads.append((released["done"], now[0]))
                    return now[0]

                class ReleaseOnBusy(sqlite3.Connection):
                    def execute(self, sql, *params):
                        if sql == "BEGIN IMMEDIATE" and not released["done"]:
                            try:
                                return super().execute(sql, *params)
                            except sqlite3.OperationalError as error:
                                if error.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                                    now[0] = after_wait
                                    released["done"] = True
                                    writer.rollback()
                                raise
                        return super().execute(sql, *params)

                with (patch.object(rt.sqlite3, "connect", partial(open_db, factory=ReleaseOnBusy)),
                      patch.object(rt, "lock_step", partial(rt.lock_step, short=True))):
                    out = place(ledger, TASK, [opt], clock, reserve=True)

                self.assertTrue(released["done"])
                self.assertEqual(reads, [(True, after_wait)])
                self.assertEqual(out["state"], expected_state)
                with transaction(path) as db:
                    if expected_state == "waiting":
                        self.assertEqual(out["reasons"][opt.route.key()], expected_reason)
                        self.assertEqual(db.execute("SELECT count(*) FROM placements").fetchone()[0], 0)
                        self.assertEqual(db.execute("SELECT count(*) FROM portions").fetchone()[0], 0)
                    else:
                        self.assertEqual([row[0] for row in db.execute("SELECT booked FROM placements").fetchall()],
                                         [after_wait])
                        self.assertEqual(db.execute("SELECT count(*) FROM portions").fetchone()[0], 1)
                if expected_state == "reserved":
                    replay = place(ledger, TASK, [opt], lambda: 15, reserve=True)
                    self.assertEqual(replay, dict(state="existing", route=opt.route.key(), receipt="unconfirmed"))
                    with transaction(path) as db:
                        self.assertEqual(db.execute("SELECT count(*) FROM placements").fetchone()[0], 1)
                        self.assertEqual(db.execute("SELECT count(*) FROM portions").fetchone()[0], 1)

    def test_place_clock_callable_backward_clock_and_invalid_values(self):
        # Backward clock cannot bypass an explicit provider denial and matches integer now.
        self.db.observe(WEEK, Reading(20, 650, 35, blocked=True))
        expected = place(self.db, TASK, [option()], 10, reserve=True)
        out = place(self.db, TASK, [option()], lambda: 10, reserve=True)
        self.assertEqual(out, expected)
        self.assertEqual(out["state"], "waiting")
        self.assertTrue(self.db.balance(WEEK, 10).refused)
        with transaction(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM placements").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM portions").fetchone()[0], 0)

        # Invalid clock outputs are rejected without leaving a reservation or portion.
        self.db.observe(WEEK, Reading(25, 650, 35))
        for bad in (None, True, False, -1, "10", 10.5):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                place(self.db, TASK, [option()], lambda v=bad: v, reserve=True)
        # Clock callable also runs in preview (reserve=False) and propagates errors cleanly.
        ticks = []
        preview = place(self.db, TASK, [replace(option(), approved_until=30)],
                        lambda: ticks.append(25) or 25, reserve=False)
        self.assertEqual((preview["state"], ticks), ("preview", [25]))
        with self.assertRaisesRegex(RuntimeError, "clock failed"):
            place(self.db, TASK, [option()], lambda: (_ for _ in ()).throw(RuntimeError("clock failed")),
                  reserve=True)
        with transaction(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM placements").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM portions").fetchone()[0], 0)
