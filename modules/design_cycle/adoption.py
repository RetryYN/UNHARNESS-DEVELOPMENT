"""Paired, offline comparison of proposed component changes. Never applies changes."""
import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys

import cycle
import engine
from engine import read, require, text
from incident_lookup import lookup
from process_plan import RESEARCH_ROUTES


def fingerprint(value):
    # Preserve key order: priority among alternative routes is significant.
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, allow_nan=False,
                                     separators=(",", ":")).encode()).hexdigest()


def changed(contract, delta):
    """Only behavior/capacity may vary; never the test oracle or offered work."""
    require(isinstance(delta, dict) and delta.keys() <=
            {"manual", "rules", "capacity", "service", "buffer"}, "unsupported design delta")
    require(type(delta.get("manual", False)) is bool, "manual must be boolean")
    candidate = deepcopy(contract)
    rules = delta.get("rules", {})
    require(isinstance(rules, dict) and rules.keys() <= {r["kind"] for r in contract["rules"]},
            "unknown rule")
    for rule in candidate["rules"]:
        if rule["kind"] in rules:
            change = rules[rule["kind"]]
            require(isinstance(change, dict) and change.keys() == {"keys", "minimum"}
                    and engine.named(change["keys"]) and set(change["keys"]) <= set(rule["keys"]),
                    "use the frozen evidence universe")
            rule.update(change)
    model = candidate["model"]
    caps = delta.get("capacity", {})
    require(isinstance(caps, dict) and caps.keys() <= {link["id"] for link in model["links"]},
            "unknown link")
    for link in model["links"]:
        link["capacity"] = caps.get(link["id"], link["capacity"])
    for key in ("service", "buffer"):
        if key in delta:
            model[key] = delta[key]
    engine.validate(candidate)
    return candidate


def replay(trial, frozen, delta):
    candidate = changed(trial, delta)
    manual = delta.get("manual", False)
    wrong = {"unsafe": [], "missed": [], "route": []}
    for case in frozen["cases"]:
        expected = case["expected"]
        actual = engine.decide(candidate, **case["input"])
        if manual:
            actual["status"] = "hold"
        if actual["status"] != expected["status"]:
            kind = "unsafe" if actual["status"] == "ready" else "missed"
        elif actual["entry"] != expected["entry"]:
            kind = "route"
        else:
            continue
        wrong[kind].append(case["id"])
    examples = engine.check_examples(candidate)
    if manual:
        for row in examples:
            row.update(actual="hold", match=row["expected"] == "hold")
    sim = cycle.simulate(candidate, candidate["review"])
    if manual:
        sim["signals"]["late"] = "自動処理を行わず、旧版の要求と証拠も手動確認まで保留"
    incident = lookup(list(sim["signals"]), candidate["review"]["scope"])
    focus = cycle.focus_tests(dict(simulation=sim, incident=incident, id=trial["id"],
                                   revision=trial["revision"]), trial["review"])
    return {"delta": delta, "errorsByType": wrong, "examples": examples,
            "flows": sim["flows"], "goal": sim["goal"], "signals": sim["signals"],
            "retry": sim["retry"], "incident": incident, "focus": focus}


def failures(row):
    return set().union(*row["errorsByType"].values())


def retry_delta(before, after):
    if not before:
        return None
    # Recovery can inject a different amount even though the original workload is fixed.
    if before["loss_by_sender_mb"] != after["loss_by_sender_mb"]:
        return {"comparable": False, "cases": {}}
    cases = {}
    for key in ("immediate", "spread"):
        a, b = before["cases"][key], after["cases"][key]
        cases[key] = {k: b[k] - a[k] for k in ("post_dropped_mb", "final_pending_mb")}
    return {"comparable": True, "cases": cases}


def contrast(before, row, frozen):
    previous, current = failures(before), failures(row)
    row["fixed"] = sorted(previous - current)
    row["introduced"] = sorted(current - previous)
    row["remaining"] = sorted(current & previous)
    row["witnesses"] = []
    for kind, ids in row["errorsByType"].items():
        if ids:
            case = next(c for c in frozen["cases"] if c["id"] == ids[0])
            row["witnesses"].append({"kind": kind, "id": ids[0], "input": case["input"],
                                     "expected": case["expected"]})
    by_label = {f["label"]: f for f in before["flows"]}
    differences = []
    for after in row["flows"]:
        prior = by_label[after["label"]]
        require(prior["total"] == after["total"], "offered volume changed")
        differences.append({"label": after["label"], **{
            k: after[k] - prior[k] for k in ("delivered", "dropped", "pending", "peak")}})
        old_wait, new_wait = prior["max_delivered_wait_s"], after["max_delivered_wait_s"]
        differences[-1]["max_delivered_wait_s"] = (
            None if old_wait is None or new_wait is None else new_wait - old_wait)
    row["flowDelta"] = differences
    retry = row["retryDelta"] = retry_delta(before["retry"], row["retry"])
    feedback = []
    if retry and not retry["comparable"]:
        feedback.append({"step": "observe", "reason": "送信元ごとの再送量が異なるため同量で再検証"})
    elif retry and any(n > 0 for d in retry["cases"].values() for n in d.values()):
        feedback.append({"step": "design", "reason": "復旧後の再送で廃棄・残量が悪化"})
    if current or not all(c["match"] for c in row["examples"]):
        feedback.append({"step": "design", "reason": "成立条件または固定受入例に差。反例を再現して修正"})
    if not row["goal"]["match"] or any(d["dropped"] > 0 or d["pending"] > 0 for d in differences):
        feedback.append({"step": "design", "reason": "平常目標未達または障害時の廃棄・残量が悪化"})
    if any(not q["expect"] for q in row["focus"]):
        feedback.append({"step": "spec", "reason": "要求未決の問いを確認"})
    if frozen["mode"] != "exhaustive":
        feedback.append({"step": "observe", "reason": "境界抽出のみ。未検査の組合せが残る"})
    row["feedback"] = feedback
    row["state"] = "revise" if feedback else "review"


def compare_probe(row, trial, observed):
    """Compare the same five fixtures with an independent temporary Git implementation."""
    if observed["status"] != "matched":
        return {"status": "unverified", "cases": {}}
    candidate = changed(trial, row["delta"])
    omitted_keys = {"clean": None, "modified": "tracked", "untracked": "untracked",
                    "committed": "head", "locked": "unlocked"}
    answers = {}
    for name, omitted in omitted_keys.items():
        facts = [f for f in engine.facts(trial, "sample", 2) if f["key"] != omitted]
        ready = engine.decide(candidate, "sample", 2, facts)["status"] == "ready"
        manual = row["delta"].get("manual", False)
        predicted = [] if manual else (["second", "first"] if ready else ["first"])
        actual = observed["observed"][name]["removed"]
        answers[name] = {"predicted": predicted, "observed": actual, "match": predicted == actual}
    return {"status": "matched" if all(c["match"] for c in answers.values()) else "mismatch",
            "cases": answers}


def run(study, *, probe=False, only=None):
    require(isinstance(study, dict) and study.keys() == {
        "format", "target", "contract", "before", "candidates"
    } and study["format"] == "adoption/1", "expected adoption/1")
    target = study["target"]
    require(isinstance(target, dict) and target.keys() == {
        "product", "channel", "feature", "test", "scope", "beforeRef", "rollback"
    } and all(map(text, target.values())), "invalid comparison target")
    source = study["contract"]
    pack = engine.load_cartridge(source) if isinstance(source, str) else deepcopy(source)
    engine.validate(pack)
    require("parts" not in pack["plan"], "declare candidates only in candidates")
    feature, test = target["feature"], target["test"]
    base_plan = engine.planning(pack)
    require(feature in base_plan["features"] and test in base_plan["features"][feature]["acceptance"],
            "target must match a planned feature and its acceptance test")
    linked = pack.get("review", {}).get("requireExamples", [])
    require(not linked or feature + "/" + test in linked,
            "target does not match this cartridge's required acceptance examples")
    candidates = study["candidates"]
    require(isinstance(candidates, dict) and candidates and all(map(text, candidates)),
            "expected named candidates")
    require(only is None or only in candidates, "unknown candidate")
    result = {"mode": "comparison-only", "target": target, "approved": False, "authorized": False,
              "contract": {"id": pack["id"], "revision": pack["revision"]},
              "before": None, "results": {}, "errors": {}, "observation": None}
    trials = {}
    for key in ([only] if only else candidates):
        try:
            spec = candidates[key]
            require(isinstance(spec, dict) and spec.keys() in (
                {"part", "reason", "revisit"}, {"part", "reason", "revisit", "include", "exclude", "delta"}
            ) and text(spec["reason"]) and text(spec["revisit"]), "invalid decision proposal")
            part = spec["part"]
            require(isinstance(part, dict) and part.keys() == {"source", "ref", "method", "basis", "name"},
                    "invalid part or attempt to change comparison scope")
            plan = engine.planning({**pack, "plan": {**pack["plan"], "parts": [
                {**part, "feature": feature, "tests": [test]}]}})
            info = {"plan": plan["parts"][0], "reason": spec["reason"], "revisit": spec["revisit"],
                    "proposalHash": fingerprint(spec)}
            if part["method"] in RESEARCH_ROUTES:
                require("delta" not in spec, "research or rejection cannot inject a component")
                result["results"][key] = dict(info, state="not-integrated")
                continue
            require("delta" in spec and all(text(spec[k]) for k in ("include", "exclude")),
                    "missing simulation delta or extraction scope")
            require(set(cycle.PHASES) <= plan["steps"].keys(),
                    "plan excludes a comparison phase; no simulation credit")
            require(not probe or "integrate" in plan["steps"],
                    "probe requested without a planned integration step")
            trials[key] = dict(info, include=spec["include"], exclude=spec["exclude"],
                               designGaps=plan["design"]["gaps"])
        except (ValueError, KeyError, TypeError, OSError) as exc:
            result["errors"][key] = str(exc)

    if not trials:
        return result
    # Freeze target examples, matrix, workload, faults and expectations once, before any delta.
    trial, trace = cycle.with_requirements(pack, base_plan)
    cycle.contract(trial)
    import derived_tests
    frozen = derived_tests.derive(trial)
    require(frozen["red"]["detected"] and not frozen["mismatches"]
            and all(c["match"] for c in engine.check_examples(trial)),
            "contract conflicts with acceptance examples or cannot detect its counterexample")
    evidence = engine.facts(trial, "sample", 2)
    require(all(engine.decide(trial, "sample", 2, evidence, unavailable=[key])["status"] == "hold"
                for key in trial["review"]["mandatory"]),
            "contract missing a mandatory shared condition")
    result["contract"].update(hash=fingerprint(trial), trace=trace, limit=trial["limit"],
        beforeHash=fingerprint(study["before"]), targetHash=fingerprint(target),
        matrix=frozen["matrix"], supplemental=frozen["supplemental"],
        cases=frozen["total"], coverage=frozen["mode"], mutation=frozen["red"])
    before = result["before"] = replay(trial, frozen, study["before"])
    if probe:
        require((feature, test, trial["id"], trial["revision"]) ==
                ("F-023", "AT-30", "worktree-rollback", 1)
                and "F-023/AT-30" in trial["review"].get("requireExamples", [])
                and trial["common"] == ["authority"] and trial["entries"] == {"local": ["registry"]}
                and len(trial["rules"]) == 1 and trial["rules"][0]["kind"] == "safe"
                and set(trial["rules"][0]["keys"]) ==
                {"created", "owned", "tracked", "untracked", "head", "idle", "unlocked"}
                and trial["rules"][0]["minimum"] == 7, "no matching reference probe for this contract")
        from worktree_probe import observe
        result["observation"] = observe()
        before["probe"] = compare_probe(before, trial, result["observation"])
    for key, info in trials.items():
        try:
            row = {**info, **replay(trial, frozen, candidates[key]["delta"])}
            contrast(before, row, frozen)
            if info["designGaps"]:
                row["feedback"].append({"step": "design", "reason": "設計未記入 " + str(info["designGaps"])})
                row["state"] = "revise"
            if probe:
                row["probe"] = compare_probe(row, trial, result["observation"])
                if row["probe"]["status"] != "matched":
                    row["feedback"].append({"step": "observe", "reason": "隔離観測との不一致または未確認"})
                    row["state"] = "revise"
            result["results"][key] = row
        except (ValueError, KeyError, TypeError, ArithmeticError, RecursionError) as exc:
            result["errors"][key] = str(exc)
    return result


def summary(report):
    t = report["target"]
    print(t["product"], t["feature"], t["test"], t["scope"])
    if report["before"]:
        print("比較元", t["beforeRef"])
        print("共通入力", report["contract"]["cases"], "件", report["contract"]["coverage"])
        print("範囲", report["contract"]["limit"])
    for key, row in [("導入前", report["before"]), *report["results"].items()]:
        if row is None:
            continue
        if row.get("state") == "not-integrated":
            print(key, row["plan"]["action"])
            continue
        wrong = row["errorsByType"]
        print(key, "過剰許可", len(wrong["unsafe"]), "過剰保留", len(wrong["missed"]),
              "経路差", len(wrong["route"]), "隔離照合", row.get("probe", {}).get("status", "未実施"),
              {"review": "実装検証候補", "revise": "要見直し"}.get(row.get("state"), "比較元"))
        for example in row["examples"]:
            if not example["match"] and row.get("state"):
                print("  固定例", example["label"], example["expected"], "→", example["actual"])
        for item in row.get("feedback", []):
            print(" ", item["step"], "←", item["reason"])
        for diff in row.get("flowDelta", []):
            if any(diff[k] for k in ("dropped", "pending", "peak")):
                print(" ", diff["label"], "廃棄差", diff["dropped"], "残量差", diff["pending"],
                      "最大滞留差", diff["peak"], "MB")
    for key, message in report["errors"].items():
        print(key, message, file=sys.stderr)
    print("比較と判断材料のみ。原版・製品の実証、採用、合流、配備の許可は含みません。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--only", help="compare only this candidate with the baseline")
    parser.add_argument("--probe", action="store_true", help="run isolated AT-30 Git observation")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--record", type=Path, help="create a new draft record; never overwrite")
    args = parser.parse_args()
    try:
        report = run(read(args.input), probe=args.probe, only=args.only)
        if args.record or args.json:
            raw = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2)
        if args.record:
            with args.record.open("x", encoding="utf-8") as out:
                out.write(raw + "\n")
        if args.json:
            print(raw)
        else:
            summary(report)
    except (ValueError, OSError, KeyError, TypeError, ArithmeticError, RecursionError) as exc:
        parser.error(str(exc))
    failed_probe = report["observation"] and report["observation"]["status"] != "matched"
    return 2 if report["errors"] or failed_probe else 0


if __name__ == "__main__":
    raise SystemExit(main())
