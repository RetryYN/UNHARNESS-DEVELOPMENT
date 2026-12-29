"""Small timing models, independent of the experiments and any scheduler."""
from math import isfinite
from statistics import median

POINTS = ((1024,1),(1024,32),(128,32),(128,1))


def calls(n, width):
    if type(n) is not int or type(width) is not int or min(n,width)<1:
        raise ValueError("positive record count and batch width required")
    return (n+width-1)//width


def fit(data):
    """Two nonnegative rates, minimizing squared relative errors."""
    rows = []
    for (n,w),t in data.items():
        if not isfinite(t) or t<=0:
            raise ValueError("positive finite time required")
        rows.append((n/t, calls(n,w)/t))
    a = sum(x*x for x,y in rows)
    b = sum(x*y for x,y in rows)
    c = sum(y*y for x,y in rows)
    d = sum(x for x,y in rows)
    e = sum(y for x,y in rows)
    det = a*c-b*b
    if det<=1e-12*a*c:
        raise ValueError("vary calls per record")
    p,q = (c*d-b*e)/det, (a*e-b*d)/det
    if p<0:
        return 0.,e/c
    if q<0:
        return d/a,0.
    return p,q


def predict(rates,n,width):
    p,q = rates
    return p*n+q*calls(n,width)


def recommend(rates,n,widths,base=4,target=.2):
    limit = (1-target)*predict(rates,n,base)
    return min((w for w in widths if w>base and predict(rates,n,w)<=limit),default=None)


def calibrate(read_time):
    """read_time(n,width) supplies the time in one common unit per point."""
    return fit({point: read_time(*point) for point in POINTS})


def estimate(past,success,limit=10):
    """past is sorted by completion time, each record is (gate OK, remaining s)."""
    if not past or type(limit) is not int or limit<1:
        raise ValueError("completed records and a positive history limit required")
    history = past[-limit:]
    return median([s for ok,s in history if ok==success] or [s for _,s in history])
