"""SimGrid S4U. Four senders at tied times, two assignments to sender positions."""
from collections import Counter
import json
import os
import subprocess
import sys


def worker(inputs):
    import simgrid as sg
    e = sg.Engine(["delivery"])
    host = e.netzone_root.add_host("local","1Gf")
    e.netzone_root.seal()
    box = e.mailbox_by_name_or_create("same_tick")
    traces = []

    def send(position):
        for i,groups in enumerate(inputs):
            for t,group in enumerate(groups,1):
                if position<len(group):
                    sg.this_actor.sleep_until(12*i+t)
                    box.put((i,t,group[position]),0)

    def receive():
        for i,groups in enumerate(inputs):
            trace = []
            for t,group in enumerate(groups,1):
                seen = ""
                for _ in group:
                    case,tick,event = box.get()
                    if (case,tick)!=(i,t) or sg.Engine.clock!=12*i+t:
                        raise ValueError("lost message or drift")
                    seen += event
                if sorted(seen)!=sorted(group):
                    raise ValueError("multiset changed")
                trace.append(seen)
            traces.append(trace)

    for n in range(4):
        e.add_actor("sender"+str(n),host,send,n)
    e.add_actor("receiver",host,receive)
    e.run()
    if len(traces)!=len(inputs):
        raise ValueError("incomplete S4U run")
    return traces


def verify():
    import grade
    from receipt import receipts
    from predict import predict

    rows = grade.rows("holdout")+grade.rows("fresh81")
    sequences = [r["groups"] for r in rows]+[[s[::-1] for s in r["groups"]] for r in rows]
    cmd = [os.environ.get("SIMGRID_PYTHON",sys.executable),__file__,"--worker"]
    traces = json.loads(subprocess.check_output(cmd,input=json.dumps(sequences),
                                                timeout=60,text=True))
    totals = Counter()
    witnesses = []
    for i,row in enumerate(rows):
        ticks = []
        for path in (traces[i],traces[i+len(rows)]):
            t = receipts(path,row["spare"],row["until"])
            state = predict(row)
            replies = []
            while state["ask"]:
                q = state["ask"]
                replies.append(grade.earlier(path[q["group"]-1],*q["before"]))
                state = predict(row,replies=replies)
            if str(t) not in state["first"]:
                raise ValueError((row,path,state,t))
            totals.update(traces=1, messages=sum(map(len,path)),
                          resolved=int(state["status"]=="certain"),
                          review=int(state["status"]!="certain"))
            ticks.append(t)
        changed = ticks[0]!=ticks[1]
        totals.update(start_time_changed=int(changed),start_boolean_changed=int(bool(ticks[0])!=bool(ticks[1])))
        if changed and len(witnesses)<3:
            witnesses.append(dict(index=i,paths=[traces[i],traces[i+len(rows)]],first=ticks))
    return dict(totals=dict(totals),examples=witnesses)


if __name__=="__main__":
    print(json.dumps(worker(json.load(sys.stdin)) if "--worker" in sys.argv else verify(),indent=2))
