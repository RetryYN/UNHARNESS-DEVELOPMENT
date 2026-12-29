import unittest

import cause31 as model


def metrics(cpu, vm, calls=3):
    return dict(cpu=cpu, vm=vm, calls=calls)


class CauseTest(unittest.TestCase):
    def setUp(self):
        self.ref = {"": metrics(100, 100), "R": metrics(300, 300, 9),
                    "S": metrics(500, 900), "F": metrics(500, 150)}

    def test_joint_counterfactual(self):
        self.assertEqual(model.compose(self.ref, "RSF"), metrics(2700, 2850, 9))
        decision = model.infer(self.ref, metrics(1500, 450, 9))
        self.assertEqual((decision["mask"], decision["first"]), ("RF", "F"))

    def test_indistinguishable_cpu(self):
        a, b = [model.diagnose(self.ref, self.ref[k]) for k in "SF"]
        self.assertEqual(a["time"], b["time"])
        self.assertEqual((a["detail"]["mask"], b["detail"]["mask"]), ("S","F"))

    def test_no_change(self):
        self.assertEqual(model.infer(self.ref, self.ref[""])["first"], "")


    def test_hold_conflict(self):
        import cause31_hold
        unknown = metrics(500, 450)
        self.assertTrue(cause31_hold.predict(self.ref, unknown)["hold"])
        self.assertFalse(cause31_hold.predict(self.ref, self.ref["F"])["hold"])
