"""Independent capacity check for the 360-reply fixture. Tick 179 is the last slot.
All six foreground operations cost one request and one DB slot each. Since network
and DB width are both 18, only the head of the ready FIFO can be served each tick.
"""
from itertools import product
import json
import sys


def tick(state, take):
    queue, future, pending, completed = state
    if take > min(pending, 18):
        raise ValueError("not yet written or insufficient DB slots")
    queue += future[0]
    served = queue[:18-take]
    next_tick = tuple(op+1 for op in served if op not in (2, 6))
    after_input = tuple(3 for op in served if op == 2)
    future = future[1]+next_tick, future[2], after_input
    return queue[18-take:], future, pending-take+served.count(4), completed+take


def fifo_prefix():
    """All feasible drain choices through tick 26 with unchanged arrivals.
    Fewer than 20 ticks elapse, so the rolling cap equals 40 total here.
    The first 60 arrivals are ready on 11, 12, 13. The next wave starts at 31.
    """
    states = {((), ((1,)*20,)*3, 0, 0)}
    bounds = {}
    for t in range(11, 27):
        states = {tick(s, n) for s in states for n in range(min(18, s[2], 40-s[3])+1)}
        bounds[t] = max(s[3] for s in states)
    return bounds


def fifo_witness(cap=40, seconds=180):
    """Exhibit a feasible schedule with immediate draining. No clock reset on a wave."""
    state = (), ((), (), ()), 0, 0
    processed = []
    first_write = last = None
    for t in range(seconds):
        if t in range(11, 112, 20):
            q, f, p, d = state
            state = q, tuple((1,)*20+slot for slot in f), p, d
        n = min(state[2], 18, cap-sum(processed[-19:]))
        state = tick(state, n)
        if state[2] > 200:
            raise ValueError("queue would overflow")
        if first_write is None and state[2]:
            first_write = t
        if n:
            last = t
        processed.append(n)
    q, future, pending, done = state
    if q or any(future) or pending+done != 360:
        raise ValueError("foreground still running")
    return dict(first_write=first_write, first_drain=next(i for i,n in enumerate(processed) if n),
                completed=done, pending=pending, last=last)


def admission_prefix(early, *, new_first, tail_wait=0):
    """Only release the given first requests on 11..13. Check all drains on 17..19.
    Hold all later arrivals outside this prefix. A changed order of read 5 is a
    separate scenario. Count downstream work only, not UI completion at tick 19.

    A general bound with FIFO after admission: at most 27 jobs can finish read 3
    by tick 16 since their first two reads consume 54 slots by tick 13. To beat
    27, some write must occur on tick 18. All z writes by tick 16 enqueue read 5
    by 17, ahead of that write, so at most 54-z slots on 17..19 can be used for
    read 3, write and drain. At most 27+z of those operations precede tick 17,
    hence 3*N <= 81. With deferral instead, just 5*18 slots on 15..19 can serve
    these three operations, so N <= 30. Neither bound assumes a load forecast.
    """
    if len(early) != 3 or any(not 0 <= count <= 18 for count in early) or tail_wait not in (0, 2):
        raise ValueError("unsupported prefix")
    states = {((), ((), (), ()), 0, 0)}
    for t in range(11, 20):
        next_states = set()
        for q, f, p, d in states:
            new = (1,)*early[t-11] if t <= 13 else ()
            f = ((new+f[0] if new_first else f[0]+new), f[1], f[2])
            for n in range(min(18, p)+1):
                nq, nf, np, nd = tick((q, f, p, d), n)
                if tail_wait == 2 and t >= 16:
                    # Delay newly generated read 5 only. Never move a previously due read.
                    due = nf[0][:len(f[1])]
                    generated = nf[0][len(f[1]):]
                    nf = (due+tuple(op for op in generated if op != 5),
                          nf[1], nf[2]+(5,)*generated.count(5))
                next_states.add((nq, nf, np, nd))
        states = next_states
    return max(d for _, _, _, d in states)


def restricted_search(new_first):
    """Try 19^3 admission counts; later arrivals could influence queue order and
    are excluded. This search is not the proof of the general 27-job bound.
    """
    best = -1
    for early in product(range(19), repeat=3):
        if sum(early) <= best:
            continue
        count = admission_prefix(early, new_first=new_first)
        if count > best:
            best, witness = count, early
    return dict(best=best, admissions=witness)


if __name__ == "__main__":
    if "--search" in sys.argv:
        print(json.dumps(dict(new_first=restricted_search(True), followup_first=restricted_search(False))))
    print(json.dumps(dict(prefix=fifo_prefix(), fifo=fifo_witness(),
                          wider=fifo_witness(cap=45), longer=fifo_witness(seconds=187),
                          new_first=admission_prefix((18,9,0), new_first=True),
                          followup_first=admission_prefix((18,9,0), new_first=False),
                          deferred=admission_prefix((18,0,12), new_first=True, tail_wait=2))))
