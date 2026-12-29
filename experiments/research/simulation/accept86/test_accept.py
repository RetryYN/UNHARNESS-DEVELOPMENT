"""Checks for the research branch. No remote access or CPU timing."""
from itertools import product
import unittest
import accept
from barrier import reschedule
from check90 import mask
import ci86
import cpu86
import engine91 as engine
import lock89
import review92


class Acceptance(unittest.TestCase):
    def test_strict_threshold(self):
        self.assertFalse(cpu86.summary([True]*80+[False]*20)["passed"])
        self.assertTrue(cpu86.summary([True]*81+[False]*19)["passed"])
        self.assertTrue(cpu86.hit(-8,-10))
        self.assertFalse(cpu86.hit(1,0))
        self.assertFalse(cpu86.hit(-10,10))

    def test_missing_case_cannot_pass(self):
        cases = accept.inputs()
        obs = {accept.token(d): {} for d in cases}
        pred = obs.copy()
        obs.pop(next(iter(obs)))
        with self.assertRaises(ValueError):
            accept.designs(pred, obs)

    def test_deny_extra_facts(self):
        with self.assertRaises(ValueError):
            engine.propose(dict(accept.read("example"), result="success"))

    def test_new_tag_handles_overtaking_and_drop(self):
        for i,arrival in ((47,15),(125,None)):
            d=accept.read("reveal90")[i]
            d.pop("family")
            fixed,c=engine.resolve(d,ordered=True)
            self.assertEqual(fixed[0][-1],arrival)
            from replay86 import run
            self.assertEqual(engine.joint.rows(fixed, next(iter(c))), run(d))

    def test_future_runs_hidden(self):
        seq=[[i*100,i*100+10+i%10] for i in range(55)]
        model,forecast=ci86.walk(seq,30)
        for _,row in enumerate(seq[38:]):
            row[1]+=5000
        changed,after=ci86.walk(seq,30)
        self.assertEqual((model,forecast[:9]),(changed,after[:9]))

    def test_in_flight_records(self):
        done,busy=ci86.features([(1,5,0),(2,6,1),(6,7,2),(3,8,1)],6)
        self.assertEqual(done,[(5,4,0)])
        self.assertEqual(busy,2)

    def test_sqlite_limit(self):
        self.assertEqual(lock89.predict(15,5,3),dict(ok=True,attempts=4,elapsed_ms=15))
        self.assertFalse(lock89.predict(16,5,3)["ok"])
        from random import Random
        expected = lock89.forecast()
        order = list(expected["plans"])
        Random(8901).shuffle(order)
        records = {}
        for k, case in expected["plans"].items():
            ticks = []
            hold = case["hold_ms"]
            for i in range(case["retries"] + 1):
                t = i * case["pause_ms"]
                ticks.append(dict(start_ms=t, end_ms=t, ok=t >= hold))
                if t >= hold:
                    break
            rows = ["A", "B"] if ticks[-1]["ok"] else ["A"]
            records[k] = dict(attempts=ticks, rows=rows, release_ms=hold)
        measured = dict(sources=expected["sources"], order=order, records=records)
        self.assertTrue(lock89.score(expected, measured)["all"]["passed"])
        with self.assertRaises(ValueError):
            lock89.score(expected, dict(measured, order=order[::-1]))

    def test_separate_panels(self):
        import prepare_ci
        for key, seq in prepare_ci.example().items():
            self.assertEqual(len(seq), 200)
            self.assertEqual(seq[0][0], 0)
            self.assertIn("test", ci86.score(seq, ci86.SPLITS[key]))
        with self.assertRaises(ValueError):
            prepare_ci.prepare([], [], [1] * 174)

    def test_review_only(self):
        d=accept.read("example")
        a=engine.propose(d,True,protect=True)
        self.assertFalse(a["execution_authorized"])
        self.assertEqual(a["status"],"review")
        self.assertEqual(a["possible_orders"],120)
        self.assertEqual(a["matching_orders"],70)
        self.assertEqual(a,engine.propose(dict(d,messages=list(reversed(d["messages"]))),True,protect=True))
        self.assertEqual(review92.ask(d)["question"],[12,"P1","V1"])
        self.assertEqual(review92.ask(d,False)["status"],"certain")

    def test_preexisting_start_survives_withdrawal(self):
        d=dict(accept.read("example"),spare=True,messages=[[8,"C"],[9,"P"],[12,"R"],[12,"V"]])
        for defer,protect,expected in ((False,False,"base"),(True,False,"none"),(True,True,"base")):
            v=engine.propose(d,defer,True,protect=protect)
            self.assertEqual(v["action_if_unique"],expected)

    def test_local_order_contract(self):
        # Every five-event batch over the relevant alphabet. X/Y are inert.
        for seq in product("PCDVR",repeat=5):
            seen=[(11,e) for e in seq]
            actual=engine.before_revoke(seen)
            self.assertEqual(actual,reschedule(dict(messages=seen))["messages"])
            self.assertEqual([i for i,e in enumerate(seq) if e=="V"],
                             [i for i,(_,e) in enumerate(actual) if e=="V"])
            self.assertEqual([e for _,e in actual if e!="R"],[e for e in seq if e!="R"])

    def test_review_panel(self):
        self.assertEqual(review92.retrospective(),accept.read("review92"))


if __name__=="__main__":
    unittest.main()
