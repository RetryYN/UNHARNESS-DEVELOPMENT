"""Finite structural model for synthetic local measurements."""
from collections import defaultdict
from functools import lru_cache
from itertools import combinations
from math import fsum

FACTORS = ("intake", "restart", "charge", "notify", "display", "late",
           "failover", "shared", "leak", "waiting")
INITIAL = ("requests", "billed", "signals")
FORWARD = ("routes", "attempts", "released", "final", "pending", "stale", "delivered")
REVERSE = ("delivered", "final", "released", "attempts", "stale", "pending", "routes")
SHARED = ("pending", "routes", "released", "attempts", "delivered", "final", "stale")
TIME = ("stale", "released", "attempts", "pending", "final", "delivered", "routes")
ORDERS = dict(forward=FORWARD, reverse=REVERSE, shared=SHARED, time=TIME)
STRATEGIES = (*ORDERS, "meet")
FIELDS = INITIAL + FORWARD


def worlds(limit=2):
    return tuple(c for size in range(limit+1) for c in combinations(FACTORS, size))


def simulate(factors):
    """Output counts, independent of the SQLite implementation and stored keys."""
    f = set(factors)
    if not f.issubset(FACTORS):
        raise ValueError("unknown factor")
    routes = 0 if "shared" in f else 2 - ("failover" in f)
    requests = 1 + ("intake" in f)
    admitted = requests if routes and "waiting" not in f else 0
    pending = admitted if "leak" in f else 0
    attempts = (admitted - pending) * (1 + ("restart" in f))
    delivered = attempts * (1 + ("notify" in f))
    return dict(requests=requests, routes=routes, pending=pending, attempts=attempts,
                released=attempts, final=attempts, stale=int(bool(attempts) and "late" in f),
                delivered=delivered, billed=attempts * (1 + ("charge" in f)),
                signals=delivered * (1 + ("display" in f)))


def label(c):
    return "+".join(c) or "ok"


def weight(c, ratio):
    # Per-world likelihood multiplier for each additional active factor.
    return ratio ** len(c)


class Engine:
    initial = INITIAL
    orders = ORDERS

    def __init__(self, limit=2, ratio=1):
        if not 0 <= limit <= len(FACTORS) or not 0 < ratio <= 1:
            raise ValueError("invalid model")
        self.ratio = ratio
        self.candidates = worlds(limit)
        self.outputs = {c: simulate(c) for c in self.candidates}

    def distribution(self, candidates):
        total = fsum(weight(c, self.ratio) for c in candidates)
        return {c: weight(c, self.ratio) / total for c in candidates}

    def partitions(self, pool, field):
        parts = defaultdict(list)
        for c in pool:
            parts[self.outputs[c][field]].append(c)
        return {v: tuple(part) for v, part in parts.items()}

    def next_field(self, pool, mode, index):
        # Ask only questions that can distinguish at least two live explanations.
        if mode == "meet":
            left, right = self.orders["forward"], self.orders["reverse"]
            if index % 2:
                left, right = right, left
            order = tuple(dict.fromkeys(x for pair in zip(left, right) for x in pair))
        else:
            order = self.orders[mode]
        return next((k for k in order if len(self.partitions(pool, k)) > 1), None)

    @lru_cache(maxsize=2048)
    def planning(self, pool, mode, budget, index=0):
        """Maximize expected top-1 accuracy. Count probe reads before breaking ties."""
        field = self.next_field(pool, mode, index) if budget else None
        if not field:
            return (max((weight(c, self.ratio) for c in pool), default=0), 0, 1)
        mass = fsum(weight(c, self.ratio) for c in pool)
        future = [self.planning(part, mode, budget-1, index+1)
                  for part in self.partitions(pool, field).values()]
        return (fsum(a for a, _, _ in future), mass + fsum(b for _, b, _ in future),
                1 + sum(n for _, _, n in future))

    def choose(self, pool, budget):
        scores = {m: self.planning(pool, m, budget) for m in STRATEGIES}
        mode = max(scores, key=lambda m: (round(scores[m][0], 12), -round(scores[m][1], 12)))
        return mode, sum(k for _, _, k in scores.values())

    def infer(self, measure, mode="auto", budget=2, width=None):
        """measure(field) is the only observation port. Never pass a fault id."""
        if mode not in (*STRATEGIES, "auto") or not 0 <= budget <= len(self.orders["forward"]):
            raise ValueError("mode or budget")
        if width is not None and width < 1:
            raise ValueError("width")
        seen, trace = {}, []
        pool = self.candidates

        def filter_by(fields, step):
            nonlocal pool
            values = {f: measure(f) for f in fields}
            seen.update(values)
            pool = tuple(c for c in pool if all(v is None or self.outputs[c][k] == v
                                                 for k, v in values.items()))
            trace.append((step, pool))

        filter_by(self.initial, "initial")
        if width is not None:
            pool = pool[:width]
            trace.append(("early_cut", pool))
        chosen, cost = self.choose(pool, budget) if mode == "auto" else (mode, 0)
        missing = any(x is None for x in seen.values())
        for i in range(budget):
            if missing:
                break
            field = self.next_field(pool, chosen, i)
            if not field:
                break
            filter_by((field,), field)
            missing = seen[field] is None
        status = ("missing" if missing else "unmodeled" if not pool else
                  "ambiguous" if len(pool) > 1 else "unique")
        return dict(mode=chosen, planning_nodes=cost, seen=seen, stage=trace,
                    distribution=self.distribution(pool), status=status,
                    first=pool[0] if pool else None)

    def intervention(self, result, factor):
        """E[Y(do(factor=off)) - Y | observed]. Keep other assignments unchanged."""
        if factor not in FACTORS:
            raise ValueError(factor)
        dist = result["distribution"]
        if not dist or result["status"] == "missing":
            return None
        deltas = {}
        for c in dist:
            off = tuple(x for x in c if x != factor)
            deltas[c] = {k: self.outputs[off][k] - self.outputs[c][k] for k in FIELDS}
        return dict(change_probability=fsum(p for c, p in dist.items() if any(deltas[c].values())),
                    mean={k: fsum(p*deltas[c][k] for c,p in dist.items()) for k in FIELDS})

    def explain(self, result):
        return dict(mode=result["mode"], seen=result["seen"], status=result["status"],
                    planning_nodes=result["planning_nodes"],
                    stages=[dict(step=s, remaining=list(map(label, pool)))
                            for s, pool in result["stage"]],
                    candidates={label(c): p for c, p in result["distribution"].items()},
                    interventions={f:self.intervention(result,f) for f in FACTORS},
                    review=result["status"] != "unique")
