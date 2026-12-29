"""Four independent synthetic trials of the same assignment."""
from pathlib import Path
import unittest

from crew_events import handover, inventory, observe


SCOPE = dict(goal="compat-v1", version="v1", generation=1)


def stamp(second):
    return f"2026-12-28T00:00:{second:02d}Z"


def sample(trial):
    def row(second, event, **fields):
        return dict(SCOPE, trial=trial, at=stamp(second), event=event, **fields)

    return [
        row(0, "begin"),
        row(1, "ready", job="J", eligible={"A": True, "B": False}),
        row(2, "assigned", job="J", role="A"),
        row(3, "request", request="J", to="A", received_at=stamp(5)),
        row(8, "started", job="J", role="A"),
        row(9, "waiting", job="J", role="A", reason="review"),
        row(10, "returned", job="J", role="A", id="r1"),
        row(14, "reply", request="J", to="A", closes=["J"], return_id="r1"),
        row(15, "end"),
    ]


def read(events, trial="1", role="A"):
    return observe(events, **SCOPE, trial=trial, job="J", role=role)


class Trial(unittest.TestCase):
    def test_four_trials_and_eligibility(self):
        trials = [sample(t) for t in "1234"]
        for i, trial in enumerate(trials):
            started = trial.pop(4)
            rows = sum(trials, [])
            for j, t in enumerate("1234"):
                result = read(rows, t)
                self.assertIs(result["eligible"], True)
                self.assertEqual(result["delivery_s"], 2)
                self.assertEqual(result["start_wait_s"], None if i == j else 3)
                self.assertEqual(result["return_wait_s"], 4)
            trial.insert(4, started)
        self.assertIs(read(rows, role="B")["eligible"], False)
        self.assertIsNone(read(rows, role="C")["eligible"])

    def test_assignment_and_delivery_are_not_start(self):
        rows = sample("1")
        self.assertIsNone(read(rows[:3])["at"]["sent"])
        sent = read(rows[:4])
        self.assertIsNotNone(sent["at"]["received"])
        self.assertIsNone(sent["at"]["started"])
        self.assertIsNone(sent["start_wait_s"])
        del rows[3]["received_at"]
        self.assertIsNone(read(rows)["delivery_s"])
        self.assertIsNone(read(rows)["start_wait_s"])
        rows[3]["received_at"] = stamp(8)
        self.assertEqual(read(rows)["start_wait_s"], 0)

    def test_only_receipt_of_this_return_counts(self):
        rows = sample("1")
        self.assertIsNone(read(rows[:7])["return_wait_s"])
        for change in (dict(return_id="old"), dict(request="K"), dict(closes=["K"]), dict(to="B"), dict(generation=2),
                       dict(version="old"), dict(goal="other"), dict(at="invalid")):
            with self.subTest(change):
                self.assertIsNone(read(rows[:7] + [dict(rows[7], **change)])["return_wait_s"])
        self.assertIsNone(read(rows + [dict(rows[7], at=stamp(13))])["return_wait_s"])
        with self.assertRaises(ValueError):
            read(rows[:7] + [dict(rows[7], at=stamp(9))])

    def test_other_observations_cannot_fill_gaps(self):
        rows = sample("1")
        rows.pop(4)
        rows.pop()
        rows.pop()
        for event in ("verdict", "hold", "release", "handling", "owner", "patrol"):
            rows.append(dict(SCOPE, trial="1", event=event, request="J", role="A", at=stamp(14)))
        result = read(rows)
        self.assertIsNone(result["at"]["started"])
        self.assertIsNone(result["at"]["return_received"])

    def test_existing_inventory_requires_a_closed_window(self):
        rows = sample("1")
        self.assertEqual(inventory(rows[:-1], "1", ["A"])[0], {})
        changes, reasons = inventory(rows + sample("2"), "1", ["A"])
        self.assertEqual([r["event"] for group in changes.values() for r in group],
                         ["begin", "ready", "assigned", "started", "waiting", "returned", "end"])
        self.assertIn("review", reasons)

    def test_inventory_skips_rows_of_another_shape(self):
        rows = sample("1") + sample("2")
        broken = [None, "row", [], {"trial": "1"}, {"trial": "1", "event": ["begin"]}]
        self.assertEqual(inventory(broken + rows, "1", ["A"]), inventory(rows, "1", ["A"]))


def fact(second, event, **fields):
    return dict(SCOPE, trial="1", at=stamp(second), event=event, **fields)


def next_step(rows, job="J"):
    return handover(rows, trial="1", goal=SCOPE["goal"], version=SCOPE["version"], job=job)


STORED = fact(1, "stored", request="J", to="A")
SENT = fact(1, "request", request="J", to="A", received_at=stamp(2))
STOP = fact(6, "released", job="J", role="A", proof="run ended", remaining=["tests"])


class Handover(unittest.TestCase):
    """The five cases of the request, after a commander has lost its memory."""
    def test_stored_without_a_notice_is_not_ordered_again(self):
        self.assertEqual(read([STORED])["at"], read([])["at"])  # observe cannot tell this from nothing.
        self.assertEqual(next_step([]), dict(action="order"))
        self.assertEqual(next_step([STORED]), dict(action="notify", to=["A"]))
        self.assertEqual(next_step([dict(STORED, generation=2)])["action"], "notify")

    def test_fetched_by_another_route_is_held(self):
        for event in ("fetched", "started"):
            rows = [STORED, fact(3, event, job="J", role="A")]
            self.assertEqual(next_step(rows), dict(action="wait", holders=["A"]), event)

    def test_not_fetched_gets_the_same_request(self):
        rows = [STORED, fact(9, "unfetched", request="J", to="A")]
        self.assertEqual(next_step(rows), dict(action="notify", to=["A"]))

    def test_change_of_assignee_after_receipt(self):
        self.assertEqual(next_step([SENT])["action"], "wait")
        for broken in (dict(STOP, proof=""), dict(STOP, role="B"), {k: v for k, v in STOP.items() if k != "remaining"}):
            self.assertEqual(next_step([SENT, broken])["action"], "wait", broken)
        self.assertEqual(next_step([SENT, STOP]), dict(action="reassign", remaining=["tests"]))
        again = fact(7, "started", job="J", role="A")
        self.assertEqual(next_step([SENT, STOP, again]), dict(action="wait", holders=["A"]))
        rows = [SENT, STOP, fact(7, "stored", request="J2", to="B", continues="J")]
        self.assertEqual(next_step(rows), dict(action="moved", to=["J2"], returns=[]))
        self.assertEqual(next_step(rows, "J2"), dict(action="notify", to=["B"]))
        late = fact(9, "returned", job="J", role="A", id="old")
        self.assertEqual(next_step(rows + [late]), dict(action="moved", to=["J2"], returns=["old"]))

    def test_late_arrival_after_a_saved_verdict(self):
        saved = [SENT, fact(3, "returned", job="J", role="A", id="r1"),
                 fact(4, "reply", request="J", to="A", closes=["J"], return_id="r1")]
        self.assertEqual(next_step(saved[:2]), dict(action="collect", returns=["r1"]))
        late = saved + [fact(9, "returned", job="J", role="A", id="r2")]
        self.assertIsNone(read(late)["at"]["returned"])  # The timing view loses the saved return.
        self.assertEqual(next_step(late), dict(action="done", used="r1", ignored=["r2"], moved=[]))
        for other, action in ((dict(return_id="r9"), "check"), (dict(closes=["K"]), "collect"), (dict(to="B"), "collect")):
            self.assertEqual(next_step(saved[:2] + [dict(saved[2], **other)])["action"], action, other)

    def test_a_stop_counts_only_after_the_last_sign_of_holding(self):
        for rows in ([dict(SENT, received_at=stamp(8)), STOP], [dict(SENT, received_at=stamp(6)), STOP],
                     [SENT, STOP, dict(fact(9, "started", job="J", role="A"), at=None)], [SENT, dict(STOP, at=None)],
                     [STORED, STOP, fact(8, "request", request="J", to="A")]):
            self.assertEqual(next_step(rows)["action"], "wait", rows)

    def test_each_holder_needs_its_own_proof_and_remaining_work(self):
        for rows in ([SENT, dict(STOP, remaining=None), dict(STOP, role="B")],
                     [SENT, dict(STOP, proof=" ", remaining=[" "])], [SENT, dict(STOP, remaining=[" "])],
                     [SENT, STOP, fact(3, "started", job="J", role="B")], [STOP]):
            self.assertEqual(next_step(rows)["action"], "wait", rows)

    def test_a_receipt_needs_its_return_from_the_same_assignee(self):
        rows = sample("1")
        self.assertEqual(next_step(rows)["action"], "done")
        self.assertEqual(next_step(rows[:7] + [dict(rows[7], to="B")])["action"], "collect")
        bare = [{k: v for k, v in r.items() if k not in ("id", "return_id")} for r in rows]
        self.assertEqual(next_step(bare)["action"], "check")
        self.assertEqual(next_step(rows[:6] + rows[7:])["action"], "check")  # The return itself is missing.


STATES = ("一致", "不一致", "欠落", "空白", "矛盾")
FIELDS = {"done": {"担当": (1, "role"), "宛先": (2, "to"), "依頼ID": (2, "request"), "返却ID": (2, "return_id"),
                   "時刻": (2, "at")},
          "reassign": {"担当": (1, "role"), "宛先": (0, "to"), "依頼ID": (0, "request"), "時刻": (1, "at")}}
SCOPES = ("trial", "goal", "version")
for scene, index in (("done", 2), ("reassign", 0)):
    FIELDS[scene]["範囲"] = (index, "version")  # The test below runs these cells for each of SCOPES.
OTHER = {"担当": "B", "宛先": "B", "依頼ID": "K", "返却ID": "r9", "時刻": stamp(0), "範囲": "other"}


def vary(scene, item, state, scope_field=None):
    """The complete records of one scene, with one item changed."""
    rows = [dict(SENT), fact(3, "returned", job="J", role="A", id="r1"),
            fact(4, "reply", request="J", to="A", closes=["J"], return_id="r1")] if scene == "done" else [
            dict(SENT), dict(STOP)]
    index, field = FIELDS[scene][item]
    field = scope_field or field
    row = rows[index]
    if state == "不一致":
        row[field] = OTHER[item]
    elif state == "欠落":
        del row[field]
    elif state == "空白":
        row[field] = " "
    elif state == "矛盾" and item == "返却ID":
        rows.append(dict(rows[1], role="B"))
    elif state == "矛盾" and item == "時刻":
        rows.append(dict(row, at=stamp(2)) if scene == "done" else fact(9, "started", job="J", role="A"))
    elif state == "矛盾":
        row.update({"担当": {"to": "B"}, "宛先": {"role": "B"}, "依頼ID": {"job": "K"}}[item])
    return rows


class Table(unittest.TestCase):
    def test_every_cell_of_the_table_in_the_document(self):
        lines = Path(__file__).with_name("crew_events.md").read_text(encoding="utf-8").splitlines()
        table = [[c.strip() for c in line.strip("|").split("|")] for line in lines
                 if line.startswith(("| done:", "| reassign:"))]
        cells = 0
        for label, *expected in table:
            scene, item = label.split(": ")
            for state, action in zip(STATES, expected, strict=True):
                if action != "—":
                    cells += 1
                    for field in SCOPES if item == "範囲" else (None,):
                        with self.subTest(scene=scene, item=item, state=state, field=field):
                            self.assertEqual(next_step(vary(scene, item, state, field))["action"], action)
        self.assertEqual(cells, sum(len(items) for items in FIELDS.values()) * len(STATES) - 2)  # No 範囲 conflict.

    def test_a_record_that_cannot_be_placed_is_not_dropped(self):
        for rows in ([dict(SENT, to=None), dict(STOP, role=None)], [dict(SENT, job="K")],
                     [dict(STORED, request="  ")], [STORED, fact(3, "stored", request="J2", to="B", continues=" ")]):
            self.assertEqual(next_step(rows)["action"], "check", rows)
        self.assertEqual(next_step([dict(SENT, job="K")], "K")["action"], "check")

    def test_a_record_with_part_of_its_scope_missing_stops_a_new_order(self):
        for field in SCOPES:
            drop = lambda row: {k: v for k, v in row.items() if k != field}
            late = drop(fact(9, "started", job="J", role="A"))
            moved = drop(fact(7, "stored", request="J2", to="B", continues="J"))
            for rows in ([drop(SENT)], [SENT, STOP, late], [SENT, STOP, moved]):
                self.assertEqual(next_step(rows)["action"], "check", (field, rows))
            other = dict.fromkeys(SCOPES, "other")
            for named_elsewhere in (k for k in SCOPES if k != field):  # Clearly another trial or version.
                row = drop(dict(SENT, **{named_elsewhere: other[named_elsewhere]}))
                self.assertEqual(next_step([row]), dict(action="order"), (field, named_elsewhere))
            self.assertEqual(next_step([drop(SENT)], "K"), dict(action="order"))


if __name__ == "__main__":
    unittest.main()
