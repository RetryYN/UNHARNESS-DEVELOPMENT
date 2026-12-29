"""Exploratory pilot-length test with an identical final 2,000 requests."""

from shift33 import CAPS, FILES, POLICIES, TRAIN, gains, prepare, windows
from shift33_score import counts


def explore(paths, sources, plan):
    if prepare(paths, sources) != plan:
        raise ValueError("forecast mismatch")
    rows = []
    for dst, chunks in windows(paths, sources):
        for w in chunks[TRAIN:]:
            for policy in POLICIES:
                truth = gains(w, policy, 3000)
                for length in (500, 1000, 2000, 3000):
                    pilot = gains(w[:length], policy, 0)
                    distinct = len(set(w[:length]))
                    for src in FILES:
                        model = plan["models"][src]["gain"]
                        for c, p, e, g in zip(CAPS, model, pilot, truth, strict=True):
                            rows.append((length, src != dst, c, (p >= .05) != (e >= .05),
                                         (p >= .05) != (g >= .05), distinct <= c))
    out = {}
    for length in (500, 1000, 2000, 3000):
        subset = [r for r in rows if r[0] == length]
        def report(items, protect=False):
            return counts([r[3] or (protect and r[5]) for r in items], [r[4] for r in items])
        out[str(length)] = dict(pooled=report(subset), protected=report(subset, True),
                                protected_cross=report([r for r in subset if r[1]], True),
                                same=report([r for r in subset if not r[1]]),
                                cross=report([r for r in subset if r[1]]),
                                capacities={str(c): report([r for r in subset if r[2] == c])
                                            for c in CAPS})
    return out
