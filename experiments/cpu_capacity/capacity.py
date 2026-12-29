"""CPU budget inversion. All times in ms per invocation. Never authorizes launch."""
from decimal import Decimal
import json
import sys


def positive(x, allow_zero=False):
    if type(x) not in (int,float):
        raise ValueError("expected a real number")
    v=Decimal(str(x))
    if not v.is_finite() or v<0 or not (allow_zero or v):
        raise ValueError("invalid budget or demand")
    return v


def capacity(*, cores, utilization, background_ms, systems, streams):
    """Each stream is a cost interval times a rate per second per system.
    X multiplies the central cost for the aggregate additional workload.
    """
    if type(systems) is not int or systems<1 or type(streams) is not list or not streams:
        raise ValueError("positive system count and nonempty workload required")
    c,u,b=positive(cores),positive(utilization),positive(background_ms,True)
    if u>1:
        raise ValueError("utilization must be in (0,1]")
    avail=1000*c*u-b
    low=mid=high=Decimal(0)
    for s in streams:
        if type(s) is not dict or set(s)!={"per_sec","ms","x_lo","x_hi"}:
            raise ValueError("specify rate, cost and both multipliers")
        rate,t,lo,hi=[positive(s[k]) for k in ("per_sec","ms","x_lo","x_hi")]
        if not lo<=1<=hi:
            raise ValueError("bounds must contain 1")
        low+=rate*t*lo
        mid+=rate*t
        high+=rate*t*hi
    state=("fits" if systems*high<=avail else
           "over" if systems*low>avail else "measure")
    budget=max(Decimal(0),avail)
    return dict(state=state,execution_authorized=False,remaining_ms=float(avail),
                x_limit=float(avail/(systems*mid)) if avail>0 else None,
                x_range=[float(low/mid),float(high/mid)],
                total_cpu_ms=[float(b+v*systems) for v in (low,mid,high)],
                max_systems=[int(budget//v) for v in (high,mid,low)],
                rate_factor_limit=float(budget/(systems*high)))


if __name__=="__main__":
    print(json.dumps(capacity(**json.load(sys.stdin)),indent=2,allow_nan=False))
