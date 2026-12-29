"""Summarize synthetic screen observations without importing browser profiles or user data."""
import argparse
from collections import defaultdict
import json
from pathlib import Path

from prepare import screen_inventory


def read_events(events):
    # One authorized trial. eventId distinguishes multiple occurrences of one operation.
    # Aggregate only observed facts. Without an independent roster, never report a rate.
    observed = defaultdict(set)
    for event in events:
        axes = tuple(event[name] for name in ("product", "screen", "theme", "component", "state", "action"))
        if not all(isinstance(v, str) and v for v in axes) or type(event["ok"]) is not bool:
            raise ValueError("incomplete observation")
        intervention = event.get("intervention")
        if intervention is not None and type(intervention) is not bool:
            raise ValueError("unknown intervention must be null")
        identity = event.get("eventId")
        key = axes[0], event.get("revision"), axes if identity is None else identity
        observed[key].add((axes, event["ok"], intervention))
    uses = defaultdict(set)
    failures = assisted = unknown = conflicts = 0
    for payloads in observed.values():
        if len(payloads) != 1:
            conflicts += 1
            continue
        (axes, ok, intervention), = payloads
        product, screen, _, component, _, _ = axes
        failures += not ok
        assisted += intervention is True
        unknown += intervention is None
        uses[component].add((product, screen))
    return dict(received=len(events), distinct=len(observed), conflicts=conflicts,
                duplicates=len(events) - sum(map(len, observed.values())),
                failed=failures, interventions=assisted, unknownIntervention=unknown,
                screensByComponent={c: len(s) for c, s in sorted(uses.items())})


def sample_events(bindings):
    """One fictional failure and a duplicate delivery, with no actual usage measurements."""
    events = [
        dict(product="sample", revision="example", screen=screen, theme="light",
             component=component, state="ready", action="inspect", eventId=index,
             ok=index != 2, intervention=False)
        for index, (screen, component) in enumerate(sorted(bindings.items()), 1)
    ]
    return [*events, events[0].copy()]


def verify_run(raw, scan, events, expected):
    """Return every unmet condition. A missing or extra observation is not a pass."""
    problems = []

    def check(name, ok):
        if not ok:
            problems.append(name)

    conditions = [tuple(c) for c in expected["conditions"]]
    for group in ("calendar", "preview"):
        check(group + " conditions", [(r["width"], r["theme"]) for r in raw[group]] == conditions)
    for row in raw["calendar"]:
        label = f"{row['width']} {row['theme']} "
        check(label + "theme scope", (row["changed"] > 0) == (row["theme"] == "light"))
        check(label + "restoration", row["restored"] == 0 and row["focus"] > 0)
        # The sample contains these defects. A trial that misses them has lost its positive control.
        check(label + "focus defect", row["focusTarget"] == "BODY" and row["recovered"] and not row["keptFocus"])
        check(label + "contrast defect", [v[0] for v in row["audit"]["violations"]] == ["color-contrast"])
        check(label + "contrast trial", row["trialContrast"]["violations"] == [])
        check(label + "contrast rollback", row["restoredContrast"]["violations"] == row["audit"]["violations"])
        check(label + "overflow", row["overflow"] <= 0)
    for row in raw["preview"]:
        label = f"{row['width']} {row['theme']} preview "
        check(label + "states", row["checks"] == expected["previewChecks"] and row["maxOverflow"] <= 0)
        check(label + "accessibility", not row["missing"]["violations"] and not row["known"]["violations"])
    check("media", [[r["mode"], r["width"], r["kind"], r["poster"]] for r in raw["media"]] == expected["media"])
    check("empty input defect", raw["noDailyData"]["main"] == 0 and raw["noDailyData"]["errors"])
    check("page errors", not raw["errors"])
    check("scan", all(scan[key] == value for key, value in expected["scan"].items()))
    summary = read_events(events)
    check("observations", all(summary[key] == value for key, value in expected["events"].items()))
    return problems


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, help="check the files recorded by replay.sh")
    args = parser.parse_args()
    if args.run:
        raw, scan, events, expected = (
            json.loads((args.run / name).read_text(encoding="utf-8"))
            for name in ("browser.json", "scan.json", "observations.json", "results.json"))
        problems = verify_run(raw, scan, events, expected)
        print(json.dumps({"passed": not problems, "problems": problems}, ensure_ascii=False, indent=2))
        raise SystemExit(bool(problems))
    print(json.dumps({"synthetic": True, **read_events(sample_events(screen_inventory()))},
                     ensure_ascii=False, indent=2))
