"""Offline. Read pinned public data or use the self-contained positive control.

Only synthetic host inputs can reserve local test quota. No external model or tool is run.
"""
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "experiments/routing_oss"), str(ROOT / "unharness")]
from inspect_log import project
from allowance import Ledger, Policy, Window
from benchmarks import Evidence, Suite, Trial
from continuation import Route
from placement import Candidate, Need, Task, place, scopes_match
from t3_limits import read_limits, window_reading


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


STAGES = {"plan": "planning", "execute": "implementation", "verify": "verification"}
EXECUTE = dict(kind="execute", model="gpt-5.6-terra", effort="medium", skills=["tdd"])
SUITE = Suite("implementation", "corpus-1", "tool-1", "rubric-1", ("1",), ("1",), "tokens")
TASK = Task("org", "plan", "repo", "op", "tree-1", "work", SUITE, 1)
START = 1798070400000  # 2026-12-24T00:00:00Z
NOW = START + 5000
WEEK = Window("org", "plan", "account", "shared", "weekly", START, START + 604800000, "bp")
PARENT = replace(WEEK, source="parent", pool="delegation", unit="calls")
# Synthetic supervisor's declaration, kept outside the candidate and evaluation log.
REQUIRED = (Need(WEEK, 300), Need(PARENT, 1))


def upstream(router, inspect):
    check(sha256(router).hexdigest() == "a6176edb9a4cc90a9539ccada0659def705dd6963dfe56ae5f9c6618fdaa00e8",
          "router fixture")
    check(sha256(inspect).hexdigest() == "c93f1468e69e66d6f27330013052df882dfd9f3dd4ab438b70d2ca0ed9f1b57f",
          "Inspect fixture")
    stages = json.loads(router)["decision"]["selected"]["plan"]["stages"]
    log = json.loads(inspect)
    row, = project(log, run_id="XmHATth6rmyTfFuHGKdQRd", task="popularity",
                   model="ollama/gemma3", output_model="gemma3", cases=("1",))
    matched = [s for s in stages if (STAGES[s["kind"]], s["model"]) ==
               (log["eval"]["task"], log["samples"][0]["output"]["model"])]
    check(not matched, "unexpected match")
    action, = (s for s in stages if s["kind"] == "execute")
    check(action == EXECUTE, "unexpected plan")
    return action, dict(stages=len(stages), sample_ms=row.sample_ms, tokens=row.tokens,
                        same_stage_and_model=len(matched))


def route(stage):
    constraints = json.dumps([stage["effort"], stage["skills"], "tool-1", "isolated"])
    return Route("openai", stage["model"], "offline", constraints, "test-generation-1")


def synthetic_log():
    # One independent mock log. No data from the popularity benchmark is its score.
    model = "fixture/" + EXECUTE["model"]
    output = dict(model=EXECUTE["model"], usage=dict(total_tokens=40))
    case = dict(id=1, uuid="attempt-b", epoch=1, total_time=1.5, scores=dict(match=dict(value="C")),
                output=output, model_usage={model: dict(total_tokens=40)},
                events=[dict(event="model", model=model, output=output)])
    return dict(version=2, status="success", eval=dict(run_id="evaluation", task="implementation", model=model),
                results=dict(completed_samples=1, total_samples=1), samples=[case])


def bind(log, *, receipt="attempt-b", verdict=True, millis=2200):
    # Host manifest fixed before evaluating the candidate, never taken from the chosen route.
    expected = route(EXECUTE)
    row, = project(log, run_id="evaluation", task=SUITE.stage, model="fixture/" + expected.model,
                   output_model=expected.model, cases=SUITE.cases)
    check(receipt == "attempt-b" == log["samples"][0]["uuid"], "attempt")
    result = row.bind(independent_match=verdict, time_to_receipt_ms=millis)
    # Host has a separate record of a failed first attempt, including its spend.
    trial = Trial.from_attempts(result.case, result.correct, result.elapsed_ms, [11, result.usage])
    return Evidence(SUITE, expected.key(), expected.model, START + 2200, START + 60000, True, (trial,))


def setup(db):
    snapshot = read_limits(dict(checkedAt="2026-12-24T00:00:00Z", windows=[
        dict(id="secondary", kind="weekly", usedPercent=65, resetsAt="2026-12-31T00:00:00Z",
             providerIds=["openai"], modelIds=[EXECUTE["model"]])]), EXECUTE["model"], "openai")
    db.configure(WEEK, Policy(review=1000, protect=True))
    db.observe(WEEK, window_reading(snapshot, "secondary", WEEK, START + 60000))
    db.configure(PARENT, Policy(cap=1))


def compare(db, stage):
    setup(db)
    check(STAGES[stage["kind"]] == SUITE.stage, "stage")
    log = synthetic_log()
    proof = bind(log)
    candidate = Candidate(TASK, route(stage), proof, REQUIRED, START + 60000)
    mismatches = []
    for kw in [dict(receipt="attempt-a"), dict(verdict=False), dict(millis=1499)]:
        try:
            bind(log, **kw)
        except ValueError as e:
            mismatches.append(str(e))
    check(mismatches == ["attempt", "check", "receipt"], "wrong receipt accepted")
    reasons = {}
    for label, changed in (
        ("stage", replace(proof, suite=replace(SUITE, stage="verification"))),
        ("revision", replace(proof, suite=replace(SUITE, revision="old"))),
        ("generation", replace(proof, route_key=replace(candidate.route, epoch="old").key())),
        ("effort", replace(proof, route_key=route(dict(stage, effort="high")).key())),
        ("skills", replace(proof, route_key=route(dict(stage, skills=[])).key())),
        ("independence", replace(proof, independent=False)),
        ("unmeasured", None),
        ("permission", proof),
    ):
        option = replace(candidate, proof=changed, approved_until=NOW if label == "permission" else NOW+1)
        result = place(db, TASK, [option], NOW, reserve=True)
        check(result["state"] == "waiting", label)
        reasons[label] = result["reasons"][option.route.key()]

    def attempt(option):
        # Narrow comparison for one task. Independent source of required scopes and amounts.
        key = option.route.key()
        reply = place(db, option.task, [option], NOW, reserve=True, required_by_route={key: REQUIRED})
        return ("scope-mismatch" if reply.get("reasons", {}).get(key) == "scope-mismatch"
                else reply["state"])

    def available():
        return [db.balance(w, NOW).available for w in (WEEK, PARENT)]

    before = available()
    first = attempt(candidate)
    retry = attempt(candidate)
    pending = available()
    job = replace(candidate, task=replace(TASK, operation="op-2"))
    full = attempt(job)
    omitted = replace(job, needs=(REQUIRED[0],))
    # Preview the same incomplete candidate without the host check. Never commit it.
    unchecked = place(db, job.task, [omitted], NOW)["state"]
    guarded = [attempt(omitted), attempt(replace(job, needs=(REQUIRED[1],))),
               attempt(replace(job, needs=(Need(WEEK, 1), REQUIRED[1])))]
    check(available() == pending, "side effect on rejection")
    for _ in range(2):
        db.settle(TASK.key(), {WEEK: 220, PARENT: 1}, NOW)
    return dict(receipt_rejections=mismatches, denied=reasons, evaluated_tokens=proof.trials[0].usage,
                first=first, retry=retry, full=full, missing_parent_preview=unchecked,
                guarded=guarded, before=before, pending=pending, settled=available())


def main(args):
    stage, source = EXECUTE, None
    if args == ["--stdin"]:
        stage, source = upstream(*(entry.encode() for entry in json.load(sys.stdin)))
    elif args:
        check(len(args) == 2, "expected Agent Router and Inspect AI JSON paths")
        stage, source = upstream(*(Path(p).read_bytes() for p in args))
    with TemporaryDirectory() as folder:
        result = compare(Ledger(Path(folder) / "sandbox.db"), stage)
    print(json.dumps(dict(upstream=source, synthetic=result), indent=2))


if __name__ == "__main__":
    main(sys.argv[1:])
