"""AT-22 evidence checks before the frozen 74/75 integrated replay."""

import unharness74 as u
import verify74 as v
from diagnose74 import HYPOTHESES, Limits
from diagnosis import matching
from infer73 import label

REQUIRED = (*Limits.initial, "sink_dropped")
FACTORS = ("link", "receiver")


def counts(row):
    # Never subtract an unmeasured total from a measured component.
    values = {k:row.get(k) for k in REQUIRED}
    if any(x is not None and (type(x) is not int or x < 0) for x in values.values()):
        raise ValueError("nonnegative integer or missing counter expected")
    return values


def isolate_capacity(catalogue, row, restore=None):
    """All supplied evidence matters, even when one aggregate identifies one hypothesis."""
    table = {h:counts(catalogue[key]) for h,key in HYPOTHESES.items()}
    if any(None in item.values() for item in table.values()):
        raise ValueError("incomplete prediction")
    first = counts(row)
    aggregate = matching(table,{k:first[k] for k in Limits.initial})
    trace = dict(aggregate=list(map(label,aggregate)),seen=first,stages=[])

    def inspect(phase, predictions, evidence):
        live = matching(predictions,evidence)
        gaps = [k for k,x in evidence.items() if x is None]
        trace["stages"].append(dict(phase=phase,compatible=list(map(label,live)),missing=gaps,
           excluded={label(h):[k for k,val in evidence.items() if val is not None and val!=pred[k]]
                     for h,pred in predictions.items() if h not in live}))
        if not live:
            return live, "unmodeled"
        if gaps:
            return live, "missing"
        return live, "candidate" if len(live)==1 else "ambiguous"

    live,status = inspect("initial",table,first)
    if status=="ambiguous" and restore is not None:
        # Keep the original hypothesis keys when projecting a controlled intervention.
        projected = {f:{h:table[tuple(k for k in h if k!=f)] for h in live} for f in FACTORS}
        def diversity(f):
            return len({tuple(r[k] for k in REQUIRED) for r in projected[f].values()})
        factor = max(FACTORS,key=diversity)
        if diversity(factor)>1:
            observation = counts(restore(factor))
            trace["intervention"] = dict(restored=factor,observed=observation)
            live,status = inspect(factor, projected[factor], observation)
    if status=="missing":
        return dict(trace,status=status,remaining=[],next="再測定",fields=trace["stages"][-1]["missing"])
    return dict(trace,status=status,remaining=list(map(label,live)))


def capacity_diagnosis(frozen, controls):
    table = {key:dict(zip(u.FLOW,vector,strict=True)) for key,vector in frozen["contrasts"].items()}
    measured = v.unroll(controls)
    if set(measured)!=set(table):
        raise ValueError("unpaired controls")
    results = {}
    for h,key in HYPOTHESES.items():
        def restore(factor):
            return measured[HYPOTHESES[tuple(x for x in h if x!=factor)]]
        # Truth is only used to select a replayed intervention and then score it.
        full = isolate_capacity(table,measured[key],restore)
        reduced = isolate_capacity(table,dict(measured[key],sink_dropped=None))
        results[key] = dict(truth=label(h),correct=full["remaining"]==[label(h)],
                            without_section=reduced["status"],**full)
    return results


def integrated(frozen, raw):
    """Validate paired synthetic evidence before computing results."""
    if raw["wire_columns"]!=list(v.WIRE) or raw["forecast_sha256"]!=u.digest(frozen):
        raise ValueError("unpaired measurements")
    diag = capacity_diagnosis(frozen,raw["controls"])
    if not all(row["correct"] for row in diag.values()):
        return dict(scenario="unharness-76",validation=dict(at22=diag,measurement_checks_passed=False),
                    next="確認できなかった対照の観測とモデルを照合",adopted=None,
                    review_candidates=[],execution_authorized=False)
    report = v.integrated(frozen,raw)
    report["scenario"]="unharness-76"
    report["validation"]["at22"]=diag
    return report



if __name__ == "__main__":
    print(u.encoded(integrated(u.frozen(), v.synthetic())))
