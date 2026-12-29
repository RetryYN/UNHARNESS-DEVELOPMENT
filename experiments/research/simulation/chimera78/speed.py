"""Separate timing from scoring. Median batch CPU time in microseconds per prediction."""
import json
import statistics
from time import process_time_ns

import grade
import model
from predict import predict
from follow import plan


def measure(rows, methods, rounds=7):
    def batch(f):
        start = process_time_ns()
        for r in rows:
            f(r)
        return (process_time_ns()-start)/len(rows)/1000

    order = list(methods)
    values = {k:[] for k in order}
    for f in methods.values():
        batch(f)
    for _ in range(rounds):
        for name in order:
            values[name].append(round(batch(methods[name]),3))
        order = order[1:]+order[:1]
    return {k:dict(median_us=statistics.median(v), batches_us=v) for k,v in values.items()}


if __name__=="__main__":
    rows = [dict(groups=list(t), trace=t, spare=s, until=len(t),weight=1)
            for extended in (False,True) for _,_,t,s in model.forecast77.cases(extended)]
    pairs = [(r.pop("trace"),r) for r in rows]
    old = measure(pairs,dict(v77=lambda p:model.forecast77.forecast(p[0],p[1]["spare"]),
        linear=lambda p:model.linear(p[1]),chimera=lambda p:model.chimera(p[1]),
        auto=lambda p:predict(p[1])))
    mixed = measure(grade.rows("fresh81"),dict(chimera=lambda r:predict(r,"chimera"),
                    auto=predict, two_question_plan=plan))
    print(json.dumps(dict(known_order=old, challenge=mixed),indent=2))
