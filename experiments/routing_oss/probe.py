"""Optional local probes. No downloads, dispatch, accounts or live budget changes."""
import ast
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import sys

from inspect_log import project


def read(folder, name, digest):
    data = (folder / name).read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"different fixture: {name}")
    return data.decode("utf-8")


def compass(folder):
    # Six reviewed, pure functions only. No module imports, entry points, files or account adapters.
    pools = read(folder, "pools.py", "ed01d382e18e93783e89dd6dfcff19f62ae1f675157039b82f004f6783c8edfc")
    rank = read(folder, "rank.py", "9b754fb40e8b40f00be5a9a2522917ff5e67cbb54896c71f156d7a194f60a126")
    names = {"canonical_window_id", "live_dispatch_holds", "_hold_is_newer", "parse_time",
             "renewed_after_reset", "five_axis_order"}
    code = [s for source in (pools, rank) for s in ast.parse(source).body
            if (isinstance(s, ast.FunctionDef) and s.name in names)
            or (isinstance(s, ast.Assign) and isinstance(s.targets[0], ast.Name)
                and s.targets[0].id == "WINDOW_ALIASES")]
    env = dict(datetime=datetime, timedelta=timedelta, timezone=timezone, math=math,
               __builtins__={k: getattr(sys.modules["builtins"], k) for k in
                             ("isinstance", "str", "int", "float", "list", "dict", "bool",
                              "round", "ValueError", "TypeError")})
    exec(compile(ast.Module(body=code, type_ignores=[]), "<fixed-pure-comparators>", "exec"), env)
    def candidate(score, wait, slack, hours):
        return dict(components=dict(pace_slack=slack), score=score, available_in_hours=wait,
                    duration_hours=hours, expected_usd=1)
    def pick(first, second):
        return min(range(2), key=lambda i: env["five_axis_order"]((first, second)[i]))
    one = candidate(1, 0, 0, 1)
    outcomes = [pick(one, candidate(2, 1, 0, 1)), pick(one, candidate(1, 1, 1, 1)),
                pick(one, candidate(1, 0, 1, 2)), pick(one, candidate(1, 0, 0, 0.5))]
    now = datetime(2026, 12, 24, tzinfo=timezone.utc)
    expired = dict(resets_at="2026-12-23T00:00:00Z")
    renewal = env["renewed_after_reset"]
    plain = renewal(dict(hours=168), expired, {}, now)
    assumed = renewal(dict(hours=168), expired, dict(surface_down_at="2026-12-23T01:00:00Z"), now)
    spec = {"windows": {"usage": {}, "five_hour": {}}}
    mapped = [env["canonical_window_id"](spec, k) for k in ("seven_day", "usage-10080m", "usage-300m")]
    holds = env["live_dispatch_holds"]([dict(agent_id="a", dispatch_id="job01"),
                                         dict(agent_id="a", dispatch_id="job02")])
    if (outcomes != [1, 0, 1, 1] or plain is not None or assumed.get("assumed_renewal") is not True
            or assumed["observed_remaining_pct"] != 100 or mapped != ["usage", "usage", "five_hour"]
            or [h["dispatch_id"] for h in holds] != ["job02"]):
        raise ValueError("unexpected AgentCompass decision")
    return dict(order=outcomes, renewal_if_down=assumed["observed_remaining_pct"],
                aliases=mapped, holds=len(holds))


def cycles(folder):
    import yaml
    from jsonschema import Draft202012Validator
    source = read(folder, "protocol.yaml", "0959a50bc38ac895b4b342d6b973e13e4808923d196c72de5ab6d15aa1cb8317")
    doc = yaml.safe_load(source)
    if doc["openapi"] != "3.1.0":
        raise ValueError("unexpected protocol")
    def accepts(kind, item):
        schema = {"components": doc["components"], "$ref": "#/components/schemas/" + kind}
        return Draft202012Validator(schema).is_valid(item)
    base = dict(idempotency_key="trial-000000001", subject=dict(tenant="x", workspace="app"),
                action=dict(kind="llm.completion", name="review"))
    week = dict(amount=300, unit="CREDITS")
    parent = dict(amount=1, unit="TOKENS")
    reserve = "ReservationCreateRequest"
    key = dict(idempotency_key="trial-000000002")
    results = [accepts(reserve, dict(base, estimate=week)), accepts(reserve, dict(base, estimate=parent)),
               accepts("CommitRequest", dict(key, actual=week)), accepts("ReleaseRequest", key),
               accepts("ReservationExtendRequest", dict(key, extend_by_ms=15000)),
               accepts(reserve, dict(base, estimate=[week, parent])),
               accepts(reserve, dict(base, estimate=dict(unit="WEEKLY_PERCENT", amount=3))),
               accepts(reserve, dict(base, estimate=week, second_estimate=parent))]
    if results != [True]*5 + [False]*3:
        raise ValueError(f"unexpected Cycles schema: {results}")
    return results


def inspect_ai(folder):
    checks = ["c93f1468e69e66d6f27330013052df882dfd9f3dd4ab438b70d2ca0ed9f1b57f",
              "85cd23ca8e6f5adba046db1e0d97e9b9a52c604fd3eed0f99bc27d734c308e3b",
              "84fa01055302621c5650f330a502750c29c369229418157cca6984d4659e91ab"]
    outcomes = []
    for i, digest in enumerate(checks):
        log = json.loads(read(folder, f"sample{i}.json", digest))
        # This fixture manifest confirms parser compatibility only, not a trusted benchmark run.
        spec = log["eval"]
        try:
            observations = project(log, run_id=spec["run_id"], task=spec["task"], model=spec["model"],
                                   output_model=log["samples"][0]["output"]["model"],
                                   cases=tuple(str(s["id"]) for s in log["samples"]))
        except ValueError as error:
            outcomes.append(str(error))
        else:
            outcomes.append([vars(o) for o in observations])
    if outcomes != [[dict(case="1", matched=True, sample_ms=2113, tokens=69)], "run", "incomplete"]:
        raise ValueError("unexpected Inspect projection")
    return outcomes


if __name__ == "__main__":
    root = Path(sys.argv[1])
    print(json.dumps(dict(inspect_ai=inspect_ai(root), compass=compass(root), cycles=cycles(root)), indent=2))
