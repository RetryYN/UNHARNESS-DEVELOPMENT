"""Separate unfamiliar source detection from errors worth escalating."""
from itertools import product

from shift33 import CAPS, FILES, POLICIES, TRAIN


def counts(alarms, wrong):
    n = len(wrong)
    flagged = sum(alarms)
    caught = sum(a and b for a, b in zip(alarms, wrong, strict=True))
    missed = sum(wrong)-caught
    return dict(n=n, wrong=sum(wrong), flagged=flagged, caught=caught,
                false_alarm=flagged-caught, missed=missed, kept=n-flagged,
                kept_pct=round(100*(n-flagged)/n, 2) if n else None,
                error_pct_kept=round(100*missed/(n-flagged), 2) if n>flagged else None)


def summarize(rows):
    def test(group, field):
        return {method: counts([r[method] for r in group], [r[field] for r in group])
                for method in ("load", "policy", "either", "flip", "any")}
    return dict(decision=test(rows, "wrong"),
                amount=test([r for r in rows if r["improved"]], "off"))


def score(plan, actual):
    rows, loads, foreign = [], [], []
    for src, dst, policy in product(FILES, FILES, POLICIES):
        forecast = plan["models"][src]["gain"]
        flags = plan["predictions"][f"{src}/{dst}/{policy}"]
        outcomes = actual[f"{dst}/{policy}"]
        if len(flags) != TRAIN or len(forecast) != len(CAPS):
            raise ValueError("incomplete forecast")
        for alarm, gains in zip(flags, outcomes, strict=True):
            novel = alarm["novel"]
            unseen = alarm["unseen"]
            if unseen != (policy != "LRU"):
                raise ValueError("wrong policy")
            if policy == "LRU":
                loads.append(novel)
                foreign.append(src != dst)
            for pred, truth, flip, pilot in zip(forecast, gains, alarm["flip"], alarm["early"],
                                               strict=True):
                if flip != ((pred >= .05) != (pilot >= .05)):
                    raise ValueError("inconsistent decision")
                rows.append(dict(load=novel, policy=unseen, either=novel or unseen,
                                 flip=flip, any=novel or unseen or flip,
                                 wrong=(pred >= .05) != (truth >= .05), improved=truth >= .05,
                                 off=abs(pred-truth) > .20*truth+1e-12, foreign=src != dst))
    strata = {}
    for shifted, unseen in product((False, True), repeat=2):
        group = [r for r in rows if (r["foreign"], r["policy"]) == (shifted, unseen)]
        key = ("cross" if shifted else "same") + "/" + ("FIFO" if unseen else "LRU")
        strata[key] = summarize(group)
    return dict(series_change=counts(loads, foreign), pooled=summarize(rows), strata=strata)
