"""Check labeled synthetic text and extracted relations."""
from hashlib import sha256
import re

from doc36 import extract

HOLD = ("held-a", "held-b")


def assess(trials):
    stats = dict(n=0, expected=0, match=0, missed=0, wrong=0, spurious=0, abstained=0)
    actual = {}
    for key, text, label in trials:
        result = actual[key] = extract(text)
        stats["n"] += 1
        stats["expected"] += label is not None
        if label is None:
            stats["spurious" if result is not None else "abstained"] += 1
        elif result is None:
            stats["missed"] += 1
        else:
            stats["match" if result == label else "wrong"] += 1
    return {"counts": stats, "output": actual}


def marked(lines):
    return {str(i): text for i, text in enumerate(lines, 1)
            if re.search(r"\d+\s*(回|件|shard)", text)}


def source_rows(metadata, texts):
    rows = {"train": [], "held": []}
    for key, source in metadata.items():
        lines = texts[key]
        if key in HOLD and set(lines) != {str(n) for n, _, _ in source["lines"]}:
            raise ValueError("candidate set changed")
        for n, checksum, expected in source["lines"]:
            s = lines[str(n)]
            if sha256(s.encode()).hexdigest() != checksum:
                raise ValueError(f"changed source text {key} L{n}")
            rows["held" if key in HOLD else "train"].append((f"{key}/{n}", s, expected))
    return rows


def score(answers, texts):
    trials = source_rows(answers["docs"], texts)
    trials["artificial"] = [(f"case{i}", s, label)
                            for i,(s,label) in enumerate(answers["artificial"], 1)]
    return {k:assess(t) for k,t in trials.items()}
