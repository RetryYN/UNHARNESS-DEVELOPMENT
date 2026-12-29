"""Offline examples for GUI observations, case counts and planned load. No editors or machine probes."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cms_registry import compare_group, group_for
from gui_ag_idle import Display, observe
from gui_delivery import digest
import gui_issue_watch as watch
from gui_notify import ag_check_text, file_signal
import gui_roundtrip as probe
from gui_usage import reconcile_usage
from gui_wake import Branch
import machine_cpu
import machine_soak
import machine_soak_matrix as matrix


def example(name):
    return json.loads(Path(__file__).with_name(name + ".json").read_text(encoding="utf8"))


class Examples(unittest.TestCase):
    def test_visibility_needs_one_matching_row_after_the_checkpoint(self):
        data = example("gui_cases")["idle"]
        code = "bc" * 12
        model = "gemini-fixture"
        reply = "ACK UH-" + code
        first = dict(type="PLANNER_RESPONSE", source="MODEL", status="DONE", model=model,
                     content="armed", step_index=data["checkpoint"])
        system = dict(type="SYSTEM_MESSAGE", source="SYSTEM", status="DONE",
                      content=ag_check_text(code), step_index=data["system"])
        last = first | {"step_index": data["ack"], "content": reply}
        with TemporaryDirectory() as tmp:
            log = Path(tmp) / "fixture.jsonl"
            log.write_bytes(json.dumps(first).encode() + b"\n")
            branch = Branch.capture(log)
            with log.open("ab") as f:
                for row in (system, last):
                    f.write(json.dumps(row).encode() + b"\n")
            for case in data["display"]:
                screen = Display("trial", digest(reply), case["matches"], case["after"])
                result = observe(log, branch, code, model, binding="trial", display=screen)
                self.assertEqual(result["ack"], data["ack"])
                self.assertIs(result["visible"], case["visible"])

    def test_six_directions_require_the_actual_reply(self):
        spec = example("gui_cases")["exchange"]
        self.assertEqual(spec["events"], ["sent", "read", "received"])
        with TemporaryDirectory() as tmp, patch.object(probe.tempfile, "gettempdir", return_value=tmp):
            trial = probe.create()
            with ThreadPoolExecutor(3) as pool:
                joined = list(pool.map(lambda a: probe.probe(trial, "join", a, seconds=5), probe.PEERS))
            rows = probe.probe(trial, "status")["directions"]
            self.assertCountEqual([[r["sender"], r["recipient"]] for r in rows], spec["directions"])
            self.assertTrue(all(not r["received_at"] for r in rows))
            for actor, response in zip(probe.PEERS, joined):
                probe.probe(trial, "reply", actor, response["reply_with"])
            for actor in probe.PEERS:
                probe.probe(trial, "collect", actor)
            received = probe.probe(trial, "status")["directions"]
            self.assertEqual(len(received), 6)
            self.assertTrue(all(r["read_at"] and r["received_at"] for r in received))

    def test_signal_does_not_carry_a_request_or_a_grant(self):
        case = example("gui_cases")["watch"]
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            batch = "fa" * 16
            self.assertTrue(file_signal(folder)(batch))
            self.assertEqual((folder / (batch + ".notice")).read_bytes(), case["marker"].encode())
            self.assertEqual(watch.watch(folder, 1), case["status"] + " " + batch)
            self.assertIs(case["repeat"], False)
            self.assertTrue((folder / "closed").is_file())
            with self.assertRaises(FileExistsError):
                watch.watch(folder, 1)
            with patch.object(watch, "folder_for", return_value=folder):
                self.assertFalse(watch.send_marker("ab" * 12, "ab" * 16))

    def test_missing_usage_and_mismatches_are_unknown(self):
        for case in example("gui_cases")["usage"]:
            actual = reconcile_usage(case["model"], case["reported"], case["observed"])
            self.assertEqual(actual, case["observed"] if case["matched"] else None)

    def test_synthetic_registry_and_shared_omission(self):
        groups = example("cms_registry")["groups"]
        self.assertEqual([g["name"] for g in groups], ["pipeline", "plugin", "installed", "runner"])
        for row in groups:
            tests = row["tests"]
            paths = [test["path"] for test in tests]
            self.assertTrue(all(group_for(path) == row["name"] for path in paths))
            events = [(tuple(test["names"]), "pass") for test in tests]
            for count, status in [(len(tests), "observed"), (len(tests) - 1, "selection_gap")]:
                totals = dict(tests=count, **{"pass": count}, fail=0, cancelled=0, todo=0, skipped=0, suites=0)
                result = compare_group(row["name"], tests, paths[:count], events[:count], totals)
                self.assertEqual(result["status"], status)

    def test_load_plans_replay_without_querying_the_host(self):
        data = example("load_plans")
        gui = data["gui"]
        widths = machine_soak.LIMITS
        rotation = [widths[(i+j) % len(widths)] for i in range(gui["rounds"]) for j in range(len(widths))]
        self.assertEqual(gui["order"], rotation)
        self.assertEqual(gui["period_ms"] * 1_000_000, machine_soak.PERIOD)
        self.assertEqual(gui["jobs"] * len(rotation), gui["total"])
        self.assertEqual(gui["per_direction"] * gui["directions"], gui["total"])
        self.assertEqual(data["continuous"]["order"], rotation)
        self.assertEqual(data["cpu"]["slots"], machine_cpu.WIDTH)
        self.assertEqual(data["cpu"]["cpu_order"], list(machine_cpu.rotations()))
        scenarios = {"paired": (3, ["receiver", "together", "relay"]),
                     "short": (3, ["receiver", "together", "relay", "short"]),
                     "standard": (1, ["receiver"])}
        self.assertCountEqual([p["observer"] for p in data["matrix"]], scenarios)
        for row in data["matrix"]:
            rounds, modes = scenarios[row["observer"]]
            plan = matrix.plan(SimpleNamespace(observer=row["observer"], rounds=rounds, modes=modes))
            self.assertEqual([[name, order] for _, name, order in plan], row["runs"])


if __name__ == "__main__":
    unittest.main()
