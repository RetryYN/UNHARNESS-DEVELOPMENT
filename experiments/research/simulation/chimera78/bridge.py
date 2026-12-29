"""80. Join the AT-22/32/33 report and re-evaluate each predicted AT-33 start."""
import json
import model
import unharness74 as u
import unharness76 as v76
import verify74 as v


def projected(available, absent):
    # 74 supplies one finish and retries after the parent phase, the child phase
    # and at the end. A stop or an alive notice is not evidence of an exit.
    enabled = available and not set(absent).intersection({"manager","ledger","permission"})
    parts = ["F"]
    for role, symbol, special, stale in (("parent","P","other_parent","Y"),
                                         ("child","C","old_child","X")):
        if role not in absent and role+"_alive" not in absent:
            parts.append(stale if special in absent else symbol)
        if enabled:
            parts.append("R")
    if enabled:
        parts.append("R")
    return dict(groups=parts, spare="reserved" not in absent, until=len(parts), weight=1)


def integrated(frozen, raw, variant):
    if variant not in ("linear", "chimera"):
        raise ValueError("unknown predictor")
    base = v76.integrated(frozen, raw)
    if base.get("execution_authorized") is not False or base.get("adopted") is not None:
        raise ValueError("scope changed")
    if not base["validation"]["measurement_checks_passed"]:
        return dict(report=base, variant=variant, recheck=None)
    table = v.forecast_rows(frozen)
    predictions = {}
    for key in sorted(v._keys(frozen)):
        name, idx, _ = key.rsplit("/",2)
        row = projected(u.reachable(table[name]), u.GAPS[int(idx)])
        if variant == "linear":
            time = model.linear(row)
        else:
            time, = model.chimera(row)["possible"]
        predictions[key] = int(time>0)
    if set(predictions)!=set(raw["ledger"]):
        raise ValueError("unpaired receiver observations")
    errors = [key for key,t in predictions.items() if t!=raw["ledger"][key][0]]
    if errors:
        raise ValueError(("changed decisions", errors))
    return dict(report=base, variant=variant, recheck=dict(
        total=len(predictions), starts=sum(predictions.values()), differences=errors))


def check():
    frozen = u.frozen()
    raw = v.synthetic()
    original = v76.integrated(frozen, raw)
    summary = {}
    for name in ("linear","chimera"):
        compared = integrated(frozen,raw,name)
        if compared["report"]!=original or compared["recheck"] is None:
            raise ValueError(("changed views or missing replay",name))
        summary[name] = compared["recheck"]
    return summary


if __name__=="__main__":
    print(json.dumps(check(),sort_keys=True))
