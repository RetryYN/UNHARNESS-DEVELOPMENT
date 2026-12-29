"""Data-only cartridges. A decision is a local candidate, never authority to act."""
from copy import deepcopy
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PACKS = HERE / "packs"
sys.path.insert(0, str(HERE.parents[1] / "tools"))

from design_views import read, require
from routes import select_entry, blockers
from process_plan import compile_plan
from flow import simulate


def text(value):
    return isinstance(value, str) and bool(value) and value.strip() == value and value.isprintable()


def named(values):
    return (isinstance(values, list) and bool(values) and all(map(text, values))
            and len(set(values)) == len(values))


def load_cartridge(name, directory=PACKS):
    require(isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9_-]*", name), "invalid pack id")
    path = directory / (name + ".json")
    require(not path.is_symlink(), "pack must be a local file")
    pack = read(path)
    validate(pack)
    require(pack["id"] == name, "file and cartridge IDs differ")
    return pack


def validate(pack):
    fields = {"format", "id", "revision", "title", "action", "note", "limit", "rules",
              "common", "entries", "labels", "model", "events", "plan", "cases"}
    require(isinstance(pack, dict) and set(pack) - {"paced", "review"} == fields and pack["format"] == "cartridge/1",
            "unknown or incomplete cartridge")
    require(type(pack["revision"]) is int and pack["revision"] > 0
            and all(text(pack[k]) for k in ("id", "title", "action", "note", "limit")), "bad metadata")
    kinds = set()
    require(isinstance(pack["rules"], list) and pack["rules"], "no evidence rules")
    for rule in pack["rules"]:
        require(isinstance(rule, dict) and rule.keys() == {"kind", "label", "keys", "minimum"}
                and text(rule["kind"]) and text(rule["label"]) and rule["kind"] not in kinds
                and named(rule["keys"]) and type(rule["minimum"]) is int
                and 0 < rule["minimum"] <= len(rule["keys"]), "invalid evidence threshold or identity")
        kinds.add(rule["kind"])
    require(isinstance(pack["cases"], list) and pack["cases"], "missing acceptance examples")
    for case in pack["cases"]:
        require(isinstance(case, dict) and case.keys() == {"label", "facts", "expect"}
                and text(case["label"]) and case["expect"] in ("hold", "ready")
                and isinstance(case["facts"], list) and all(
                    isinstance(f, list) and len(f) == 2 and all(map(text, f)) for f in case["facts"]),
                "malformed acceptance example")
    require(named([case["label"] for case in pack["cases"]])
            and {case["expect"] for case in pack["cases"]} == {"ready", "hold"},
            "expected unique positive and negative cases")
    require(named(pack["common"]) and isinstance(pack["entries"], dict) and pack["entries"],
            "missing shared conditions or routes")
    conditions = set(pack["common"])
    for name, extra in pack["entries"].items():
        require(text(name) and named(extra) and not set(extra).intersection(pack["common"]),
                "invalid route or redundant common guard")
        conditions.update(extra)
    labels = pack["labels"]
    require(isinstance(labels, dict) and set(labels) == conditions and all(map(text, labels.values())),
            "missing or unused route conditions")
    require(isinstance(pack["plan"], dict) and isinstance(pack["plan"].get("design"), dict),
            "missing plan or design scope")
    model = pack["model"]
    require(isinstance(model, dict) and set(model) == {"links", "sink", "service", "buffer", "seconds", "sources"}
            and isinstance(model["links"], list) and all(isinstance(link, dict)
                and link.keys() <= {"a", "b", "id", "domain", "capacity"} for link in model["links"]),
            "invalid flow definition")
    require(isinstance(pack["events"], dict) and pack["events"] and all(
        text(k) and isinstance(v, dict) and v.keys() <= {"fail", "domains", "start", "end", "switch", "switch_scope"}
        for k, v in pack["events"].items()), "invalid flow events")


def paths(pack):
    return {key: frozenset(pack["common"]).union(needs) for key, needs in pack["entries"].items()}


def decide(cartridge, target, revision, evidence, *, unavailable=()):
    """Verified snapshot in one cartridge. Count distinct keys for one object and version."""
    validate(cartridge)
    if not text(target) or type(revision) is not int or revision <= 0 or not isinstance(evidence, list):
        return {"status": "deny", "reason": "invalid snapshot"}
    if not isinstance(unavailable, (list, tuple, set, frozenset)) or not all(map(text, unavailable)):
        return {"status": "deny", "reason": "invalid outage"}
    entry = select_entry(paths(cartridge), unavailable)
    seen = set()
    for e in evidence:
        if not (isinstance(e, dict) and e.keys() == {"target", "revision", "kind", "key"}
                and all(text(e[k]) for k in ("target", "kind", "key"))
                and type(e["revision"]) is int and e["revision"] > 0):
            return {"status": "deny", "reason": "invalid evidence"}
        if (e["target"], e["revision"]) == (target, revision):
            seen.add((e["kind"], e["key"]))
    short = {}
    for r in cartridge["rules"]:
        count = sum((r["kind"], k) in seen for k in r["keys"])
        if count < r["minimum"]:
            short[r["kind"]] = r["minimum"] - count
    return {"status": "ready" if entry and not short else "hold", "entry": entry, "missing": short}


class Trial:
    """One serial, in-memory experiment. Bind a rule version before observing a target."""

    def __init__(self, pack, target, revision):
        validate(pack)
        require(text(target) and type(revision) is int and revision > 0, "bad trial scope")
        self._pack = deepcopy(pack)
        self.target, self.revision = target, revision
        self.records = []

    def revise(self, revision):
        require(type(revision) is int and revision > self.revision, "version must advance")
        self.revision = revision

    def attempt(self, pack, target, revision, evidence, *, unavailable=()):
        # Verify scope even when a receipt already exists. Each snapshot is complete.
        validate(pack)
        if pack != self._pack or target != self.target or revision != self.revision:
            return "stale"
        status = decide(pack, target, revision, evidence, unavailable=unavailable)["status"]
        if status != "ready":
            return status
        if self.records and self.records[-1] == revision:
            return "replay"
        self.records.append(revision)
        return "recorded"


def facts(pack, target, revision):
    return [{"target": target, "revision": revision, "kind": r["kind"], "key": key}
            for r in pack["rules"] for key in r["keys"]]


def check_examples(pack):
    rows = []
    for case in pack["cases"]:
        inputs = [{"target": "test", "revision": 1, "kind": k, "key": v} for k, v in case["facts"]]
        actual = decide(pack, "test", 1, inputs)["status"]
        rows.append({"label": case["label"], "expected": case["expect"], "actual": actual,
                     "match": actual == case["expect"]})
    return rows


def replay(pack):
    """Drop a common prerequisite, recover, redeliver, advance and send old evidence."""
    run = Trial(pack, "sample", 1)
    old = facts(pack, "sample", 1)
    states = [run.attempt(pack, "sample", 1, old, unavailable=pack["common"][:1]),
              run.attempt(pack, "sample", 1, old), run.attempt(pack, "sample", 1, old)]
    run.revise(2)
    states.extend([run.attempt(pack, "sample", 1, old), run.attempt(pack, "sample", 2, old),
                   run.attempt(pack, "sample", 2, facts(pack, "sample", 2))])
    return {"states": states, "revisions": run.records,
            "match": states == ["hold", "recorded", "replay", "stale", "hold", "recorded"]
            and run.records == [1, 2]}


def planning(pack, risks=()):
    config = {**pack["plan"], "project": pack["title"]}
    require(isinstance(config.get("risks"), list), "risks must be a list")
    for risk in risks:
        if risk not in config["risks"]:
            config["risks"] = [*config["risks"], risk]
    return compile_plan(config)


def flow_rows(pack):
    flows = []
    for label, event in pack["events"].items():
        values = simulate(pack["model"], event)
        flows.append({"label": label, **{k: values[k] for k in (
            "total", "delivered", "dropped", "pending", "peak", "max_delivered_wait_s")}})
    if "paced" in pack:
        require("平常・送信を分散" not in pack["events"], "reserved paced scenario")
        # The alternative may defer available work but cannot pull future arrivals forward.
        from fractions import Fraction
        paced, model = pack["paced"], pack["model"]
        require(isinstance(paced, dict) and paced.keys() == model["sources"].keys(), "different sources")
        values = simulate({**model, "sources": paced}, {})
        for key, original in model["sources"].items():
            credit = 0
            alt = paced[key]
            for t in range(model["seconds"]):
                credit += Fraction(str(original[t % len(original)])) - Fraction(str(alt[t % len(alt)]))
                require(credit >= 0, "alternative used future work")
            require(credit == 0, "alternative changed volume")
        flows.append({"label": "平常・送信を分散", **{k: values[k] for k in (
            "total", "delivered", "dropped", "pending", "peak", "max_delivered_wait_s")}})
    return flows


def model_report(pack, *, risks=()):
    """No execution. Keep incomplete design, counterexamples and evidence separate."""
    validate(pack)
    plan = planning(pack, risks)
    entries = paths(pack)
    checks = check_examples(pack)
    sources = facts(pack, "sample", 1)
    samples = []
    # Exhaustive enumeration is for the small offline viewer only.
    if len(sources) <= 12:
        for mask in range(1 << len(sources)):
            active = [f for i, f in enumerate(sources) if mask & (1 << i)]
            samples.append({"mask": mask, "status": decide(pack, "sample", 1, active)["status"]})
    flows = flow_rows(pack)
    # Do not enumerate exponential failure subsets on large third-party fixtures.
    cuts = blockers(entries) if len(pack["labels"]) <= 12 else []
    try:
        release = planning(pack, [*risks, "release"])
    except ValueError as error:
        # A conflicting omission in the hypothetical deployment must not break the current plan.
        release = {"error": str(error)}
    return {**{k: pack[k] for k in ("id", "revision", "title", "action", "note", "limit", "rules", "labels")},
            "routes": {k: sorted(v) for k, v in entries.items()}, "cuts": cuts, "samples": samples,
            "flows": flows, "checks": checks, "replay": replay(pack), "plan": plan,
            "releasePlan": release,
            "probe": {"status": "unverified", "observed": {}, "limits": "隔離試験は未実施です。"}}
