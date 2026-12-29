"""Count false allows and stops on synthetic pull requests. actions.json holds no real PR, version or CI run."""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
INPUT = json.loads((HERE / "actions.json").read_text("utf8"))
RECORDS = INPUT["records"]


def snapshots():
    def group(name):
        row = INPUT["snapshots"][name]
        return {"base": row["base"], "pulls": [RECORDS[k] for k in row["pulls"]]}
    return tuple(map(group, ("old", "changed", "current")))


def baseline(row):
    runs = row.get("checks")
    if runs == []:
        return False
    if not runs or len(runs) != 1 or runs[0]["head"] != row["head"]:
        return None
    return {"success": True, "failure": False}.get(runs[0]["conclusion"])


def score(pairs):
    denied = [got for expected, got in pairs if not expected]
    allowed = [got for expected, got in pairs if expected]
    return {"false_allow": [denied.count(True), len(denied)],
            "false_stop": [allowed.count(False), len(allowed)],
            "unknown": [sum(got is None for _, got in pairs), len(pairs)]}


def extract(folder):
    """Copy the checker of this checkout. The copy runs apart from the module that prepares the answers."""
    for name in ("pr_check.py", "ci_coverage.py", "check_registry.py"):
        (Path(folder) / name).write_bytes((ROOT / "experiments/independent" / name).read_bytes())
