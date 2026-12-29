"""Replay only the losses attributable to isolated senders."""
import unittest

from engine import load_cartridge
from recovery import compare


class Recovery(unittest.TestCase):
    def test_same_volume_reduces_loss_but_takes_longer(self):
        pack = load_cartridge("unharness")
        outage = pack["events"][pack["review"]["retry"]]
        cases = compare(pack["model"], outage)["cases"]
        c, a, b = (cases[k] for k in ("control", "immediate", "spread"))
        self.assertEqual(a["retried_mb"], b["retried_mb"])
        self.assertEqual((a["retried_mb"], c["post_dropped_mb"], a["post_dropped_mb"],
                          b["post_dropped_mb"], a["clear_after_s"], b["clear_after_s"]),
                         (75, 12, 80, 40, 15, 25))

    def test_do_not_attribute_transit_loss_to_sender(self):
        model = load_cartridge("unharness")["model"]
        with self.assertRaisesRegex(ValueError, "complete isolation"):
            compare(model, {"start": 10, "end": 25, "fail": ["primary"]})
