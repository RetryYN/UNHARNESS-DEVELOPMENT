"""Local placement checks only. No provider, credential, model call or live account."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from allowance import Ledger, Policy, Reading, Window
from benchmarks import Evidence, Suite, Trial
from continuation import Route
from placement import Candidate, Need, ReviewPlan, Task, place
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
