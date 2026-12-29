"""Offline checks of the browser-result judge. The records below are fictional."""
from copy import deepcopy
import json
from pathlib import Path
import unittest

from evidence import verify_run

EXPECTED = json.loads((Path(__file__).parent / "results.json").read_text(encoding="utf-8"))


def fixture():
    clean, low = {"violations": []}, {"violations": [["color-contrast", 3]]}
    raw = {"calendar": [], "preview": [], "errors": [],
           "media": [dict(zip(("mode", "width", "kind", "poster"), row)) for row in EXPECTED["media"]],
           "noDailyData": {"main": 0, "errors": ["TypeError"]}}
    events = []
    for width, theme in EXPECTED["conditions"]:
        raw["calendar"].append(dict(width=width, theme=theme, focus=9, changed=9 * (theme == "light"),
                                    restored=0, overflow=0, keptFocus=False, focusTarget="BODY", recovered=True,
                                    audit=low, trialContrast=clean, restoredContrast=low))
        raw["preview"].append(dict(width=width, theme=theme, checks=EXPECTED["previewChecks"], maxOverflow=0,
                                   missing=clean, known=clean))
        for index in range(EXPECTED["previewChecks"] + 2):
            events.append(dict(product="sample", screen="one", theme=theme, component="Button", state="ready",
                               action="inspect", ok=index != 0, eventId=f"{width}-{theme}-{index}"))
    return raw, deepcopy(EXPECTED["scan"]), events


class Judge(unittest.TestCase):
    def test_complete_record(self):
        self.assertEqual(verify_run(*fixture(), EXPECTED), [])

    def test_each_missing_or_changed_observation_is_named(self):
        changes = [
            (lambda r, s, e: r["calendar"].pop(), "calendar conditions"),
            (lambda r, s, e: r["preview"].reverse(), "preview conditions"),
            (lambda r, s, e: r["calendar"][0].update(changed=0), "1280 light theme scope"),
            (lambda r, s, e: r["calendar"][2].update(changed=4), "1280 dark theme scope"),
            (lambda r, s, e: r["calendar"][1].update(restored=1), "390 light restoration"),
            (lambda r, s, e: r["calendar"][0].update(keptFocus=True), "1280 light focus defect"),
            (lambda r, s, e: r["calendar"][0].update(audit={"violations": []}), "1280 light contrast defect"),
            (lambda r, s, e: r["calendar"][3].update(overflow=2), "390 dark overflow"),
            (lambda r, s, e: r["preview"][0].update(checks=36), "1280 light preview states"),
            (lambda r, s, e: r["media"].pop(), "media"),
            (lambda r, s, e: r["noDailyData"].update(main=1), "empty input defect"),
            (lambda r, s, e: r["errors"].append("TypeError"), "page errors"),
            (lambda r, s, e: s["counts"].update(Badge=9), "scan"),
            (lambda r, s, e: e.append(e[0]), "observations"),
        ]
        for change, name in changes:
            with self.subTest(name):
                records = deepcopy(fixture())
                change(*records)
                self.assertIn(name, verify_run(*records, EXPECTED))


if __name__ == "__main__":
    unittest.main(verbosity=2)
