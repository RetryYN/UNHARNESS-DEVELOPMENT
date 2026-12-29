"""Bridge the local evidence pair to the existing single-host Guard."""
from datetime import datetime
from hashlib import sha256
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "exec_guard"))
from guard import Guard


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate field")
    return result


def encode(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def read_pair(folder):
    # Local trusted output directories, never a URL or a path supplied in a record.
    return tuple((folder / name).read_bytes() for name in ("summary.json", "evidence.json"))


def digest(request, pair):
    return sha256(encode([request, *[sha256(raw).hexdigest() for raw in pair]])).hexdigest()


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def inspect_pair(request, pair):
    """One pull per publication. Only explicit local cases can discharge a check."""
    try:
        return _inspect(request, pair)
    except (OverflowError, RecursionError) as exc:
        raise ValueError("evidence exceeds numeric or nesting limits") from exc


def _inspect(request, pair):
    summary, evidence = (json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique) for raw in pair)
    require(isinstance(summary, dict) and isinstance(evidence, dict), "expected two JSON objects")
    encode([summary, evidence])  # Reject non-finite JSON numbers even in unused fields.
    require(isinstance(summary["pulls"], list), "pulls")
    pull, = summary["pulls"]
    require(summary["base"] == pull["base"] == request["base"] and
            pull["head"] == request["head"] and pull["tree"] == request["tree"] and
            type(pull["pr"]) is int and pull["pr"] == request["pr"], "target")
    require(pull["state"] == "complete", "completion")
    expected = request["suites"]
    items = pull["suites"]
    require(isinstance(items, list) and expected and
            sorted(item["suite"] for item in items) == sorted(expected), "coverage")
    runs = evidence["runs"]
    require(isinstance(runs, list), "runs")
    # Without an attempt ID, only an explicitly different suite is separable.
    for row in runs:
        require(isinstance(row, dict), "run")
        if "attempt" not in row:
            suite = row.get("suite")
            require(isinstance(suite, str) and suite.strip() and suite not in expected, "unassigned")
    runs = [row for row in runs if "attempt" in row]
    count, saved = 0, 0
    for item in items:
        suite = item["suite"]
        env, cases = expected[suite]
        require(item["ci"] != "failed", "CI failure")
        require(item["action"] in ("ran", "same-tree-suite-env") and
                item["state"] == item["local"] == "passed", "verdict")
        row, = [r for r in runs if r["attempt"] == item["attempt"]]
        require(isinstance(row["attempt"], str) and row["attempt"].strip() and
                row["source"] == "local-trial", "attempt")
        start, end = (datetime.fromisoformat(row[k]) for k in ("at", "ended"))
        require(start.tzinfo and end.tzinfo and end >= start, "timestamps")
        require(row["tree"] == request["tree"] and row["suite"] == suite, "run key")
        require(encode(row["env"]) == encode(env), "environment")
        # The independent check will adjudicate overlapping histories. Do not choose a winner here.
        require(not any(other is not row and other["tree"] == request["tree"] and
                        other["suite"] == suite and encode(other["env"]) == encode(env)
                        for other in runs), "ambiguous")
        require(row["clean"] is True and type(row["exit"]) is int and row["exit"] == 0, "exit")
        require(isinstance(row["selected"], list) and cases and len(set(cases)) == len(cases) and
                sorted(row["selected"]) == sorted(cases), "selection")
        require(sorted(row["events"]) == sorted([case, "pass"] for case in cases), "events")
        seconds = row.get("seconds")
        require(seconds is None or (type(seconds) in (float, int) and
                                    math.isfinite(seconds) and seconds >= 0), "time")
        if item["action"] == "same-tree-suite-env":
            require(item["saved"] == seconds, "saved")
            count += 1
            saved += seconds or 0
    return count, saved


def machine_check(request, pair):
    inspect_pair(request, pair)
    return dict(name="fixture", result="pass", evidenceId=digest(request, pair))


class EvidenceGuard(Guard):
    def __init__(self, root, requests, issued):
        super().__init__(root)
        self.issued = issued
        self.requests = requests  # Trusted current requirements, independent of the output files.

    def _snapshot(self, db, plan):
        try:
            previous = super()._snapshot(db, plan)
            if previous is None:
                return None
            operation = plan["operation"]
            request = self.requests[operation]
            pair = read_pair(self.root / operation)
            return (*previous, digest(request, pair))
        except (OSError, KeyError, TypeError, ValueError, OverflowError, RecursionError):
            # Let Guard commit its clock observation even if the record vanished.
            return None

    def _check(self, plan, snapshot):
        operation = plan["operation"]
        request = self.requests[operation]
        authority = json.loads(snapshot[0])
        if encode(authority) != self.issued[operation]:
            return False
        check, = authority["input"]["machine"]["checks"]
        require(snapshot[-1] == check["evidenceId"], "digest")
        if any(request[k] != plan[k] for k in ("operation", "base", "head", "tree", "generation", "actor")):
            return False
        return super()._check(plan, snapshot)
