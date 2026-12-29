"""Two-port probe for AT-22. A unique fit never discharges AT-33."""
from infer73 import Engine, label

HYPOTHESES = {(): "10/16", ("link",): "8/16", ("receiver",): "10/8",
              ("link","receiver"): "8/8"}


class Limits(Engine):
    """Use the 73 planner on three aggregate readings and one section counter."""
    initial = ("delivered","dropped","pending")
    orders = {"forward": ("sender_loss","sink_dropped"),
              "reverse": ("sink_dropped","sender_loss"),
              "shared": ("sink_dropped","sender_loss"),
              "time": ("sender_loss","sink_dropped")}

    def __init__(self, rows, maximum):
        self.ratio = 1
        self.candidates = tuple(h for h in HYPOTHESES if len(h) <= maximum)
        self.outputs = {h: counters(rows[HYPOTHESES[h]]) for h in self.candidates}


def counters(row):
    sink = row.get("sink_dropped")
    return {**{k:row[k] for k in Limits.initial}, "sink_dropped":sink,
            "sender_loss":row["dropped"]-sink if sink is not None else None}


def isolate_capacity(catalogue, row, restore):
    """restore is a controlled rerun, not a lookup of the injected answer."""
    small, broad = Limits(catalogue,1), Limits(catalogue,2)
    limited = small.infer(counters(row).get,budget=1)
    search = broad.infer(counters(row).get,budget=1)
    live = tuple(search["distribution"])
    trace = dict(aggregate=[label(c) for c in search["stage"][0][1]],
                 prior_first=label(limited["first"]) if limited["first"] is not None else None,
                 seen=search["seen"], one=[label(c) for c in limited["distribution"]],
                 expanded={label(h):p for h,p in search["distribution"].items()},
                 mode=search["mode"], scope="link 8/10, receiver 8/16")
    if search["status"] == "missing":
        return dict(trace,status="missing",next="区間別の廃棄を取得")
    if len(live)>1 and restore is not None:
        def output(h, factor):
            reduced = tuple(x for x in h if x!=factor)
            return broad.outputs[reduced]
        def diversity(factor):
            return len({tuple(output(h,factor).values()) for h in live})
        factor = max(("link","receiver"),key=diversity)
        if diversity(factor)>1:
            observed = counters(restore(factor))
            trace["intervention"] = dict(restored=factor, observed=observed)
            if None in observed.values():
                return dict(trace,status="missing",next="介入後の区間を再測定")
            live = tuple(h for h in live if output(h,factor)==observed)
    status = "candidate" if len(live)==1 else "ambiguous" if live else "unmodeled"
    return dict(trace,status=status,remaining=list(map(label,live)))


def check_contract(row, expected):
    # Missing counts must not be treated as healthy, even if all modeled paths agree.
    missing = [k for k in expected if row.get(k) is None]
    wrong = [k for k,v in expected.items() if row.get(k) is not None and row[k]!=v]
    return dict(status="contradiction" if wrong else "missing" if missing else "match",
                missing=missing, wrong=wrong)
