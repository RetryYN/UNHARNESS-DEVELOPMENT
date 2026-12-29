"""Summarize two synthetic panels using only relative times."""
import json

def prepare(health, history, previous):
    """Return relative durations without persisting any workflow or run identifiers."""
    known = set(previous)
    if len(known) != 174 or len(previous) != 174:
        raise ValueError("known IDs")
    result = {}
    for label, runs, count in (("code-health", health, 0), ("harness-check", history, 174)):
        if len(runs)!=200 or len({r["id"] for r in runs})!=200:
            raise ValueError("expected 200 individual runs")
        if [r["id"] in known for r in runs] != [True]*count+[False]*(200-count):
            raise ValueError("used observation in holdout")
        if len({r["workflow"] for r in runs})!=1 or any(
            (r["event"],r["branch"])!=("push","main") for r in runs
        ):
            raise ValueError("mixed panel")
        origin = runs[0]["created"]
        result[label] = [[r["created"]-origin,r["end"]-origin] for r in runs]
    return result


def example():
    def runs(offset):
        return [dict(id=offset+i, workflow=offset, event="push", branch="main",
                     created=i*30, end=i*30+40+(i*7)%19) for i in range(200)]
    return prepare(runs(200), runs(0), list(range(174)))


if __name__ == "__main__":
    print(json.dumps(example(), separators=(",", ":")))
