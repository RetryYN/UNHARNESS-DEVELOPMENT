"""Counterexamples to treating the first search result as local evidence."""
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Observation:
    source: str
    measured: bool | None
    target: tuple[str, str, str] = ("app", "v2", "linux")
    kind: str = "observation"
    current: bool = True


def assess(rows, target, planned, kind="observation"):
    """Check a single binary claim against an independently supplied observation set."""
    if not planned or not all(planned):
        raise ValueError("missing observation set")
    observed = set()
    values = set()
    incomplete = False
    for r in rows:
        if r.target != target or r.kind != kind or r.current is not True:
            continue
        if not r.source or type(r.measured) is not bool:
            incomplete = True
            continue
        observed.add(r.source)
        values.add(r.measured)
    if len(values) > 1:
        return "conflict"
    if incomplete or not planned <= observed:
        return "unknown"
    return "supported" if True in values else "refuted"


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
