"""Score two frozen submissions. Optional local inputs verify candidate hashes."""
from hashlib import sha256
import json

OPS = {"calls", "per_unit", "cap", "run_bound", "width", "union", "max", "all"}


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def load(raw):
    return json.loads(raw, object_pairs_hook=unique)


def verify_rows(hashes, rows):
    """Hash the body after the ID and one space, preserving all other spaces."""
    found = {}
    for row in rows:
        if row.startswith(" "):  # unscored context
            continue
        key, sep, body = row[1:].partition(" ")
        if not row.startswith("*") or not sep or key in found:
            raise ValueError("invalid or repeated target")
        found[key] = sha256(body.encode()).hexdigest()
    if found != hashes:
        raise ValueError("candidate keys or body hashes changed")


def score(labels, predictions):
    if not isinstance(predictions, dict) or labels.keys() != predictions.keys():
        raise ValueError("prediction keys differ from labels")
    stats = dict(n=len(labels), expected=0, match=0, missed=0, wrong=0, spurious=0, abstained=0)
    errors = {}
    for key, expected in labels.items():
        got = predictions[key]
        for value in (got, expected):
            if value is not None and not (
                isinstance(value, list) and len(value) == 2 and isinstance(value[0], str)
                and value[0] in OPS and type(value[1]) is int and value[1] >= 0
            ):
                raise ValueError(f"invalid relation at {key}")
        stats["expected"] += expected is not None
        if expected is None:
            verdict = "abstained" if got is None else "spurious"
        elif got is None:
            verdict = "missed"
        else:
            verdict = "match" if expected == got else "wrong"
        stats[verdict] += 1
        if got != expected:
            errors[key] = verdict
    return {"counts": stats, "errors": errors}


def replay(predictions_folder, inputs=None):
    files = ("extra.json", "pred_line.json", "pred_context.json")
    raw = {name: (predictions_folder / name).read_bytes() for name in files}
    report = {"sha256": {name: sha256(data).hexdigest() for name, data in raw.items()}}
    metadata = load(raw["extra.json"])
    targets = unique((f"{doc}/{n}", (digest, label)) for doc, spec in metadata.items()
                     for n, digest, label in spec["lines"])
    hashes = {key: digest for key, (digest, _) in targets.items()}
    labels = {key: label for key, (_, label) in targets.items()}
    predictions = {}
    for mode in ("line", "context"):
        if inputs is not None:
            rows = (row for path in inputs.glob(f"{mode}extra*.txt")
                    for row in path.read_text(encoding="utf-8").splitlines())
            verify_rows(hashes, rows)
        predictions[mode] = load(raw[f"pred_{mode}.json"])
        report[mode] = score(labels, predictions[mode])
    report["disagreements"] = [k for k in labels if predictions["line"][k] != predictions["context"][k]]
    return report
