"""Exact retry checks use scripted acquire results, not scheduler timing."""
import unittest
from unittest.mock import MagicMock, call, patch

from slot_wait_probe import observe


PLAN = {"shared": True, "hold_ms": 2, "timeout_ms": 1000, "pause_ms": 1, "retries": 2}


class SlotWait(unittest.TestCase):
    def test_real_slot_and_independent_control(self):
        for shared in (True, False):
            plan = {**PLAN, "shared": shared, "timeout_ms": 1000 if shared else 0}
            result = observe(plan)
            self.assertEqual(result["rows"], ["A", "B"])
            self.assertGreaterEqual(result["release_ms"], plan["hold_ms"])
            self.assertEqual(len(result["attempts"]), 1)
            first = result["attempts"][0]
            self.assertTrue(first["ok"])
            self.assertEqual(first["start_ms"], 0)
            self.assertGreaterEqual(first["end_ms"], plan["hold_ms"] if shared else 0)

    def test_retry_limit_and_stop_after_first_success(self):
        for outcomes in ([False, True], [False, False, False]):
            slot = MagicMock()
            slot.acquire.side_effect = outcomes
            with patch("slot_wait_probe.Lock", return_value=slot):
                result = observe({**PLAN, "timeout_ms": 7})
            attempts = result["attempts"]
            self.assertEqual([a["ok"] for a in attempts], outcomes)
            self.assertEqual(slot.acquire.call_args_list, [call(timeout=0.007)] * len(outcomes))
            self.assertEqual(result["rows"], ["A", "B"] if outcomes[-1] else ["A"])
            self.assertEqual(slot.release.call_count, int(outcomes[-1]))
            for prev, current in zip(attempts, attempts[1:]):
                self.assertGreaterEqual(current["start_ms"] - prev["end_ms"], PLAN["pause_ms"])

    def test_worker_error_propagates_after_owner_releases(self):
        slot = MagicMock()
        slot.acquire.side_effect = RuntimeError("acquire failed")
        with patch("slot_wait_probe.Lock", return_value=slot):
            with self.assertRaisesRegex(RuntimeError, "acquire failed"):
                observe(PLAN)
        slot.__exit__.assert_called_once()
        slot.release.assert_not_called()

    def test_operation_only(self):
        with self.assertRaises(ValueError):
            observe({**PLAN, "prediction": False})
