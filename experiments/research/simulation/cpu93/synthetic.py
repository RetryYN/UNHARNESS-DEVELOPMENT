"""Deterministic examples for the CPU experiments. No host timings or historical logs."""
import sys

import cpu86
from synthetic_cpu import grid


def panel(plans):
    rows = []
    for i, plan in enumerate(plans):
        sample = []
        for mode in ("limit", "point"):
            for j in range(3):
                # Vary the demand separately from the budget used for planning.
                ms = plan.get("ms")
                if ms is None:
                    ms = sum(r["ms"] for r in plan["inputs"]["streams"])
                t = round(plan[mode] * ms * (86 + 3 * (i % 10) + j) * 10_000)
                sample.append([mode, plan[mode], t])
        rows.append(sample)
    return dict(order=list(range(len(plans))), samples=rows)


def sample(name, study):
    if name == "../accept86/cpu-pred":
        return cpu86.forecast(grid(cpu86.CAL, 1))
    if name == "../accept86/cpu-obs":
        return dict(samples=grid(cpu86.TEST, 2), python=sys.version)
    if name == "cal93":
        return grid(study.CAL, 3)
    if name == "observed":
        return grid(study.TEST, 4)
    if name == "forecast":
        return study.forecast()
    if name in ("bundles", "bundle-obs"):
        import bundles
        plans = bundles.plans()
        return plans if name == "bundles" else panel(plans)
    import follow
    if name == "follow-cpu":
        return grid(follow.NEW, 9701)
    if name == "follow-plan":
        return dict(reference=follow.original(), plans=follow.targets())
    if name == "follow-bundles":
        return panel(follow.targets())
    raise KeyError(name)
