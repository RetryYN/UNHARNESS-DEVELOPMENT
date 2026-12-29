"""Compare like-for-like observations only. Units and hypotheses belong to each probe."""


def matching(predictions, observed):
    """Retain all explanations consistent with measured fields. None means missing."""
    known = [(key, value) for key, value in observed.items() if value is not None]
    return [name for name, predicted in predictions.items()
            if all(predicted.get(key) == value for key, value in known)]


def diagnose(predictions, observed):
    """The caller orders potential measurements from cheapest to most invasive."""
    names = matching(predictions, observed)
    if not names:
        status, followup = "hold:unmodeled", "check_input_and_model"
    elif len(names) == 1 and any(value is not None for value in observed.values()):
        status, followup = "candidate", None
    else:
        missing = all(value is None for value in observed.values())
        status = "hold:missing" if missing else "hold:ambiguous"
        first = predictions[names[0]]
        followup = next((key for key, value in first.items() if value is not None
                         and all(predictions[n].get(key) is not None for n in names)
                         and (len(names) == 1 or any(predictions[n][key] != value for n in names[1:]))),
                        "extend_measurement")
    return {"observed": observed, "status": status, "candidates": names, "next": followup}


def contrast(reference, predicted, *, exclude=None):
    """Which measured differences survive projection? Accuracy is scored separately."""
    if exclude:
        return {"status": "out_of_scope", "reason": exclude}
    left, right = reference
    a, b = predicted
    fields = left.keys() | right.keys()
    unseen = {k for k in fields if left.get(k) is None or right.get(k) is None}
    changed = {k for k in fields - unseen if left[k] != right[k]}
    split = {k for k in changed if a.get(k) is not None and b.get(k) is not None and a[k] != b[k]}
    if not changed:
        status = "unobservable"
    elif not split:
        status = "missing"
    elif changed != split or unseen:
        status = "partial"
    else:
        status = "represented"
    return {"status": status, "distinguished": sorted(split),
            "collapsed": sorted(changed - split), "unobserved": sorted(unseen)}
