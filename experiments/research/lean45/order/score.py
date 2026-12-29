"""Compare timing samples in half-units. Default replay inputs are synthetic."""
from collections import Counter
from fractions import Fraction
from itertools import combinations
from statistics import median

from pathlib import Path
import sys

_RESEARCH = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_RESEARCH / "lean45/minimum"))
from cost import POINTS
from cost import calls
from trial import ARMS, BASE, OTHERS, SETS, TASKS, WIDTHS, forecast



def synthetic(n, width):
    """Integer units for replay checks. These are not processor measurements."""
    return 3*n + 12*calls(n,width)


def sample(loads, arm="cycle"):
    paired = arm in ("blocks","abba")
    widths = [v for w in OTHERS for v in (BASE,w)] if paired else WIDTHS
    return [[[synthetic(n,w)]*(4 if paired else 7) for w in widths]
            for _ in TASKS for n in loads]


def difference(base,changed):
    # Relative savings, absolute savings. Equality at 5 and 20 percent counts.
    return ((base-changed)/base,base-changed)


def from_times(times):
    d = dict(zip(WIDTHS,times,strict=True))
    return {w:difference(d[BASE],d[w]) for w in OTHERS}


def truth(arm,raw):
    paired = arm in ("blocks","abba")
    count,reps = (16,4) if paired else (9,7)
    if len(raw)!=count or any(len(xs)!=reps or any(type(x)!=int or x<1 for x in xs) for xs in raw):
        raise ValueError("invalid times")
    times = [int(2*median(xs)) for xs in raw]
    if paired:
        return {w:difference(times[2*i],times[2*i+1]) for i,w in enumerate(OTHERS)}
    return from_times(times)


def direction(rate):
    return int(rate>=.05)-int(rate<=-.05)


def choose(table):
    return min((w for w,(rate,_) in table.items() if w>BASE and rate>=.2),default=None)


def hit(estimate,actual):
    return 5*abs(estimate-actual)<=actual


def mark(counts,pred,actual):
    goal,plan = choose(actual),choose(pred)
    counts["loads"] += 1
    counts["possible"] += goal is not None
    counts["feasible_hit"] += (plan is None)==(goal is None)
    counts["exact"] += plan==goal
    counts["minimum"] += plan is not None and plan==goal
    counts["correct_pass"] += plan is None and goal is None
    counts["miss"] += plan is None and goal is not None
    counts["always6"] += goal==6
    counts["always12"] += goal==12
    if plan is not None:
        rate = actual[plan][0]
        counts["violate"] += rate<.2
        counts["worse"] += rate<0
        counts["excess"] += rate>=.2 and plan!=goal
    for w,(rate,gain) in actual.items():
        guess,value = pred[w]
        label = direction(rate)
        counts["comparisons"] += 1
        counts["direction"] += label==direction(guess)
        counts["by_width"] += label==(1 if w>BASE else -1)
        tag = {1:"better",0:"flat",-1:"slower"}[label]
        counts[tag] += 1
        counts[tag+"_hit"] += label==direction(guess)
        if label==1:
            counts["improved"] += 1
            counts["saved_hit"] += hit(value,gain)


def frequency(labels):
    return max(Counter(labels).values())


def overlap(gains):
    # Pick a left endpoint where the most closed intervals [0.8g,1.2g] meet.
    i = best = 0
    ordered = sorted(gains)
    for j,x in enumerate(ordered):
        while 3*ordered[i]<2*x:
            i += 1
        best = max(best,j-i+1)
    return best


def best_q(loads,rows):
    # Post-hoc. One nonnegative q per task. The p*n terms cancel.
    scales = []
    for n,trials in zip(loads,rows,strict=True):
        for w in OTHERS:
            change = calls(n,BASE)-calls(n,w)
            if change>0:
                scales.extend(Fraction(r[w][1],change) for r in trials if r[w][0]>=.05)
    return overlap(scales)


def midpoint(rows):
    return {w:tuple(median(r[w][k] for r in rows) for k in range(2)) for w in OTHERS}


def evaluate(pred,observations):
    score,repeat,ceiling,history,held = [Counter() for _ in range(5)]
    spread = []
    for branch,rows in zip(pred,observations,strict=True):
        prior = midpoint(rows[:3])
        for i,row in enumerate(rows):
            mark(score,branch,row)
            if i>=3:
                mark(history,prior,row)
                mark(held,branch,row)
        goals = [choose(r) for r in rows]
        ceiling["exact"] += frequency(goals)
        ceiling["feasible_hit"] += frequency([v is not None for v in goals])
        repeat["vary"] += len(set(goals))>1
        repeat["possible_vary"] += len({v is None for v in goals})>1
        for x,y in combinations(goals,2):
            repeat["pairs"] += 1
            repeat["exact"] += x==y
            repeat["feasible_hit"] += (x is None)==(y is None)
        for w in OTHERS:
            rates = [row[w][0] for row in rows]
            m = median(rates)
            spread.append(100*median(abs(v-m) for v in rates))
            labels = list(map(direction,rates))
            ceiling["direction"] += frequency(labels)
            gains = [g for row in rows for rate,g in [row[w]] if rate>=.05]
            ceiling["saved_hit"] += overlap(gains)
            for a,b in combinations(labels,2):
                repeat["directions"] += 1
                repeat["direction"] += a==b
            for a,b in combinations(gains,2):
                repeat["gains"] += 2
                repeat["saved_hit"] += hit(a,b)+hit(b,a)
    repeat["mad_pp"] = round(median(spread),5)
    return dict(model=score,agreement=repeat,upper=ceiling,history=history,held=held)


def common(pred,left,right):
    out = Counter()
    for estimate,a,b in zip(pred,left,right,strict=True):
        for x,y in zip(a,b,strict=True):
            for w in OTHERS:
                if min(x[w][0],y[w][0])>=.05:
                    out["n"] += 1
                    out["before"] += hit(estimate[w][1],x[w][1])
                    out["after"] += hit(estimate[w][1],y[w][1])
                    out["both"] += hit(estimate[w][1],x[w][1]) and hit(estimate[w][1],y[w][1])
    return out


def panel(lock,p,runs=None):
    if runs is None:
        runs = [dict(panel=p, repeat=r, python="synthetic",
                     ns={a:sample(SETS[p],a) for a in ARMS}) for r in range(6)]
    if len(runs) != 6:
        raise ValueError("missing runs")
    for r,row in enumerate(runs):
        if (row["panel"],row["repeat"],row["python"])!=(p,r,lock["python"]):
            raise ValueError("wrong run")
        if set(row["ns"])!=set(ARMS) or any(len(v)!=64 for v in row["ns"].values()):
            raise ValueError("missing arm or load")
    pred = [from_times([2*t for t in lock["forecast"][s][8*p+i]]) for s in TASKS for i in range(8)]
    data = {arm:[[truth(arm,r["ns"][arm][j]) for r in runs] for j in range(64)] for arm in ARMS}
    result = {a:evaluate(pred,rows) for a,rows in data.items()}
    result["common"] = {a+"-"+b:common(pred,data[a],data[b]) for a,b in
                        (("group","cycle"),("blocks","abba"),("spread","cycle"),("spread","abba"))}
    result["tasks"] = {s:{a:evaluate(pred[8*i:8*i+8],rows[8*i:8*i+8]) for a,rows in data.items()}
                       for i,s in enumerate(TASKS)}
    result["posthoc_q"] = {a:[best_q(SETS[p],rows[j:j+8]) for j in range(0,64,8)]
                            for a,rows in data.items()}
    return result


def replay():
    samples = {s:[[synthetic(n,w)]*7 for n,w in POINTS] for s in TASKS}
    lock = dict(python="synthetic",calibration=samples,forecast=forecast(samples))
    if lock["forecast"]!=forecast(lock["calibration"]):
        raise ValueError("forecast mismatch")
    return [panel(lock,p) for p in (0,1)]
