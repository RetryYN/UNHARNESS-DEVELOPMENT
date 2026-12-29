import unittest

from slot_queue import Snapshot, estimate, score


class QueueForecast(unittest.TestCase):
    def test_free_slot_ignores_occupied_slots(self):
        snap = Snapshot(2, 0, 1, 8)
        self.assertEqual(estimate(snap, 22, 12), 0)
        self.assertEqual(estimate(snap, 22, 12, "no_free"), 14)

    def test_fifo_batches_and_delayed_retry(self):
        snap = Snapshot(2, 5, 0, 8)
        self.assertEqual(estimate(snap, 22, 12), 38)
        self.assertEqual(estimate(snap, 22, 12, "no_queue"), 14)
        self.assertEqual(estimate(snap, 22, 12, "no_time"), 46)
        self.assertEqual(estimate(snap._replace(ahead=1), 22, 12), 14)
        self.assertEqual(estimate(snap._replace(capacity=4), 22, 12), 26)

    def test_deadline_and_hidden_service(self):
        # The forecast sees the request timestamp, never the later slot claim.
        row = [2, 2, 16, 9, 3, 0, 0, 3, 16]
        result = score([row])
        self.assertEqual(result["planned"]["hit"], 1)
        self.assertEqual(result["nominal"]["missed"], 1)
        self.assertEqual(result["nominal"]["mae_ms"], 6)
        row[-1] = 17
        self.assertEqual(score([row])["planned"]["false_ready"], 1)

    def test_invalid_time_and_capacity_are_not_scored(self):
        for row in ([2, 2, 16, 9, 3, 0, 0, 3, 2], [2, 2, 16, 9, 3, 0, 3, 3, 16]):
            with self.assertRaises(ValueError):
                score([row])

    def test_request_time_can_be_replaced_without_using_actual_delay(self):
        snap = Snapshot(2, 2, 0, 2)
        for request in (2, 8, 13):
            self.assertEqual(estimate(snap._replace(request_ms=request), 22, 12, "typical_time"), 26)
