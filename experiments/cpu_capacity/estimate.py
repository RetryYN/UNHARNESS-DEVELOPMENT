"""Adjust a CPU budget inquiry using only previously completed observations."""
import json
from math import exp, log
from statistics import median
import sys

from capacity import capacity, positive


def multiplier(recent):
    """Chronological sequence of up to two completed groups, four ratios per group."""
    if type(recent) is not list or len(recent)>2:
        raise ValueError("supply at most two completed groups")
    rows=[]
    for group in recent:
        if type(group) is not list or len(group)!=4:
            raise ValueError("expected four measured/base ratios per group")
        rows.append(median(log(float(positive(x))) for x in group))
    return exp(.75*median(rows)) if rows else 1.0


def estimate(*,recent,**request):
    unadjusted=capacity(**request)
    x=multiplier(recent)
    streams=[dict(s,ms=x*s["ms"]) for s in request["streams"]]
    adjusted=capacity(**dict(request,streams=streams))
    return dict(scale=x,nominal_limit=unadjusted["x_limit"],
                adjusted_range_vs_nominal=[z*x for z in adjusted["x_range"]],
                decision=adjusted)


if __name__=="__main__":
    print(json.dumps(estimate(**json.load(sys.stdin)),indent=2,allow_nan=False))
