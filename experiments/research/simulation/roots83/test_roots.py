import unittest

from diagnose import CAT, compatible, signatures
from isolate import peel
from review import review


class Roots(unittest.TestCase):
    def test_first_unresolved_boundary(self):
        entry = dict(requests=1,billed=2,signals=4,attempts=2)
        self.assertEqual(review(entry)["next_counter"],"delivered")
        answer = review(dict(entry,delivered=2,final=2))
        self.assertEqual(answer["focus"],[("restart","display")])
        self.assertEqual([x["boundary"] for x in answer["local_growth"]],["restart","display"])
        self.assertEqual([x["boundary"] for x in answer["inherited"]],["charge","notify"])
        self.assertEqual(review(dict(entry,delivered=4))["focus"],[("restart","notify")])
        self.assertFalse(answer["execution_authorized"])

    def test_multiplicity_is_not_multiple_causes(self):
        result = review(CAT.outputs[("restart",)])
        self.assertEqual(result["visible"],[("restart",)])
        self.assertEqual(len(result["inherited"]),3)
        self.assertEqual(result["boundaries"]["restart"]["at"],"AT-10")

    def test_missing_contradiction_and_bad_type(self):
        entry = dict(requests=1,billed=2,signals=4)
        self.assertEqual(review(dict(entry,delivered=None))["status"],"missing")
        self.assertEqual(review(dict(entry,attempts=0))["status"],"unmodeled")
        self.assertEqual(review(dict(entry,attempts=2,final=1))["status"],"unmodeled")
        self.assertRaises(ValueError,review,dict(entry,stale=True))
        self.assertRaises(ValueError,review,dict(entry,hidden="restart"))

    def test_wait_is_a_gate(self):
        result = review(CAT.outputs[("waiting",)])
        self.assertEqual(result["focus"],[("waiting",)])
        self.assertEqual(result["boundaries"]["waiting"]["step"],"12")
        self.assertIn("leak",result["masked_possible"])
        self.assertNotIn("leak",result["boundaries"])

    def test_no_replay_no_claim(self):
        row = CAT.outputs[("shared","waiting")]
        self.assertEqual(peel(row,None)["status"],"masked")
        self.assertEqual(peel(row,lambda k:row)["status"],"not_isolated")
        self.assertEqual(peel(row,lambda k:{})["status"],"missing")
        self.assertEqual(peel(row,lambda k:dict(row,pending=21))["status"],"unmodeled")

    def test_signature_is_not_injection(self):
        row = CAT.outputs[("restart","shared","waiting")]
        self.assertEqual(row,CAT.outputs[("shared",)])
        result = review(row)
        self.assertGreater(result["possible_assignments"],1)
        self.assertEqual(signatures(compatible(row),1),[("shared",)])

    def test_interventions_are_selective(self):
        data = CAT.outputs
        initial = data[("restart","shared","leak","waiting")]
        cases = {"shared":("restart","leak","waiting"), "waiting":("restart","leak"),"leak":("restart",)}
        result = peel(initial,lambda k:data[cases[k]])
        self.assertEqual([t["active"][0] for t in result["trace"]],["shared","waiting","leak","restart"])
        self.assertEqual(result["status"],"model_complete")


if __name__=="__main__":
    unittest.main()
