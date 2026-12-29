import unittest
from unittest.mock import patch

import ci


class LeanTest(unittest.TestCase):
    def test_join(self):
        graph = {"a":[], "b":["a"], "c":["a"], ci.FINAL:["b","c"]}
        self.assertEqual(ci.longest(graph,{"a":3,"b":5,"c":9,ci.FINAL:1}),13)

    def test_clock(self):
        j = ci.Job(1,1,"x",10,1,12,"success")
        self.assertEqual([ci.state(j,t) for t in range(10,14)],
                         ["unknown","waiting","started","success"])
        self.assertEqual(ci.state(j,12),ci.state(j._replace(status="failure"),12))

    def test_lean_does_not_consult_non_gate_state(self):
        full = ci.followup()
        real = ci.state
        def restricted(job,t):
            self.assertIn(job.name,ci.GATE["pair"]+ci.GATE["single"])
            return real(job,t)
        with patch.object(ci,"state",side_effect=restricted):
            slim = ci.followup(lean=True)
        for key in ci.GATE:
            score = full[key]["scores"]["gate"]
            self.assertEqual(score["n"],6)
            self.assertEqual(slim[key]["scores"],{"gate":score})

    def test_future_or_equal_clock_cannot_train(self):
        gate, = ci.GATE["single"]
        def row(i,t,end):
            return "push",{gate:[],ci.FINAL:[gate]},[
                ci.Job(i,1,gate,t-5,1,t-1,"success"),
                ci.Job(i,1,ci.FINAL,t,0,end,"success")]
        records = [row(1,10,15),row(2,20,27),row(3,30,38),
                   row(4,40,100),row(5,50,150),row(6,100,107)]
        score = ci.at_gate(records,"single",{6})["scores"]["gate"]
        self.assertEqual(score["mae"],0)

    def test_replay(self):
        index,data = ci.sample(1,8)
        self.assertEqual(ci.extract('{"jobs":{"a":{},"b":{"needs":"a"}}}'),{"a":[],"b":["a"]})
        with self.assertRaises(ValueError):
            ci.panel(index["pair"],data["pair"][1:],index["graphs"])
