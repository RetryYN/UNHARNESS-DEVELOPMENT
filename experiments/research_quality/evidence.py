"""Counterexamples to treating the first search result as local evidence.

Thin re-export shim for Observation and assess; implementation lives in tools/process_review.py.
"""
from dataclasses import replace
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from process_review import Observation, assess  # noqa: E402,F401


# The query asks if a local behaviour holds for this target. Source IDs refer to
# original observations, so a copy never fills another missing input.
A = Observation("receiver", True)
B = Observation("runner", True)
EXPECTED = {A.source, B.source}
TRIALS = {
    "both": ([A, B], "supported"),
    "both negative": ([replace(A, measured=False), replace(B, measured=False)], "refuted"),
    "empty": ([], "unknown"),
    "reprint": ([A, A], "unknown"),
    "prior version": ([A, replace(B, target=("app", "v1", "linux"))], "unknown"),
    "other OS": ([A, replace(B, target=("app", "v2", "windows"))], "unknown"),
    "other project": ([A, replace(B, target=("cms", "v2", "linux"))], "unknown"),
    "expired": ([A, replace(B, current=False)], "unknown"),
    "only documentation": ([replace(A, kind="manual"), replace(B, kind="manual")], "unknown"),
    "unread": ([A, replace(B, measured=None)], "unknown"),
    "disagreement": ([A, replace(B, measured=False)], "conflict"),
    "contradictory copy": ([A, B, replace(A, measured=False)], "conflict"),
    "negative elsewhere": ([replace(B, target=("app", "v1", "linux"), measured=False), A, B],
                           "supported"),
}


def first(rows):
    if not rows or rows[0].measured is None:
        return "unknown"
    return "supported" if rows[0].measured else "refuted"


if __name__ == "__main__":
    for name, rule in (("first", first), ("scoped", lambda rs: assess(rs, A.target, EXPECTED))):
        wrong = []
        false_support = []
        for key, (rows, expected) in TRIALS.items():
            result = rule(rows)
            if result != expected:
                wrong.append(key)
                if result == "supported":
                    false_support.append(key)
        print(name, len(TRIALS), "wrong", len(wrong), "false support", len(false_support))
