"""Use one replay as calibration for a subsequent, independently seeded run."""

from redesign35 import USERS
from redesign35_plan import LIMITS, choose, validate
from redesign35_score import evaluate


def refresh(first, original):
    updated = {}
    for user in USERS:
        times = first["times_us"][user]
        validate(times, 60)
        for limit in LIMITS:
            case = f"{user}/{limit}"
            choices = original[case]["choices"]
            updated[case] = {"choices": {
                "old90": choices["redesign"], "old95": choices["reserve"],
                "new90": choose(times, limit, 90), "new95": choose(times, limit, 95),
                "new100": choose(times, limit, 100)}}
    return updated


def score(first, original, frozen, next_job):
    if frozen != refresh(first, original):
        raise ValueError("inconsistent plan")
    if any(next_job[k] != first[k] for k in ("python", "zlib")):
        raise ValueError("different environment")
    recorded = next_job["times_us"]
    for user in USERS:
        validate(recorded[user], 60)
    def evaluate_subset(subset):
        return evaluate(frozen, recorded, subset,
                        methods=("old90","old95","new90","new95","new100"), baseline="old90")
    summary, cases = evaluate_subset(USERS)
    return dict(summary=summary, cases=cases,
                groups={p:evaluate_subset([p])[0] for p in USERS})
