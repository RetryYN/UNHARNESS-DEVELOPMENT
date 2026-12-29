"""Capacity bounds and an independent check of the unchanged Node replay."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

from overload_bound import admission_prefix, fifo_prefix, fifo_witness


class Capacity(unittest.TestCase):
    def test_fifo_deadline_and_minimum_capacity(self):
        prefix = fifo_prefix()
        self.assertEqual([prefix[t] for t in (19, 20, 25, 26)], [0, 12, 39, 40])
        # Eight more disjoint 20-second intervals follow the given prefix.
        self.assertEqual(prefix[19] + 8*40, fifo_witness()["completed"])
        self.assertLess(prefix[25] + 8*40, 360)
        self.assertEqual(fifo_witness(seconds=187)["last"], 186)
        self.assertEqual(fifo_witness(seconds=187)["pending"], 0)
        self.assertEqual(fifo_witness(cap=44)["pending"], 8)
        self.assertEqual(fifo_witness(cap=45)["pending"], 0)

    def test_new_and_continuing_request_order(self):
        self.assertEqual(admission_prefix((18, 9, 0), new_first=True), 27)
        self.assertEqual(admission_prefix((18, 9, 0), new_first=False), 22)
        self.assertEqual(admission_prefix((6, 12, 6), new_first=False), 24)
        # This variant changes read 5; it is NOT the original FIFO policy.
        self.assertEqual(admission_prefix((18, 0, 12), new_first=True, tail_wait=2), 30)

    @unittest.skipUnless(shutil.which("node"), "Node 24 required for cross-check")
    def test_node_fifo(self):
        script = """
import {holdout} from './insight_stability.mjs'
import {createPlanner} from '../../modules/insight/joint.mjs'
import geometry from '../../modules/insight/geometry.example.json' with {type:'json'}
import {rollingDrain} from '../../modules/insight/rolling.mjs'
const p=createPlanner(geometry)
const r=p.replay(holdout().overload[0],{...p.fixed,net:18,db:18},{trace:true,drain:rollingDrain(1)})
console.log(JSON.stringify({first_write:r.timeline.findIndex(x=>x.stock>0),
  first_drain:r.timeline.findIndex(x=>x.drained>0),completed:r.finished,pending:r.bad,
  last:r.timeline.findLastIndex(x=>x.drained>0)}))
"""
        output = subprocess.check_output(["node", "--input-type=module", "-e", script],
                                         cwd=Path(__file__).parent, text=True)
        self.assertEqual(json.loads(output), fifo_witness())
