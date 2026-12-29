"""Compare two real diagnostic paths against two separately generated reference tables."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from cases import HERE, baseline, development, run_one
from unharness76 import isolate_capacity

SEALED = "ff41be20074e83a5ea006c4f3e54c512e825c67e0d6718d3789778d96695f603"


def metrics(trial, expected):
    pairs = list(zip(trial,expected,strict=True))
    indices = [i for i,(row,ref) in enumerate(pairs) if row!=ref]
    return dict(matches=len(pairs)-len(indices),mismatches=indices,
                statuses=dict(sorted(Counter(x[0] for x in trial).items())),
                exceptions=sum(x[0].startswith("error:") for x in trial),
                false_unique=sum(x[0]=="candidate" and x[:2]!=r[:2] for x,r in pairs),
                missed_unique=sum(r[0]=="candidate" and x[:2]!=r[:2] for x,r in pairs),
                missed_contradiction=sum(r[0]=="unmodeled" and x[0]!=r[0] for x,r in pairs),
                probes=sum(x[2]!="none" for x in trial))


def compare(samples, refs):
    p = refs["p"]["outcomes"]
    tla = refs["tlc"]["outcomes"]
    if p!=tla or len(samples)!=len(p) or refs["p"]["checked"]!=len(p):
        raise ValueError("missing or conflicting reference answers; hold scoring")
    before=[run_one(baseline,c) for c in samples]
    after=[run_one(isolate_capacity,c) for c in samples]
    old,new=metrics(before,p),metrics(after,p)
    return dict(n=len(samples),old=old,new=new,
                regressions=sorted(set(new["mismatches"])-set(old["mismatches"])),
                expected=dict(sorted(Counter(x[0] for x in p).items())),
                outputs=dict(old=before,new=after))


def inputs(name):
    if name=="dev":
        saved=json.loads((HERE/"dev.json").read_text())
        examples=development()
        if saved["cases"]!=examples or saved["old"]!=[run_one(baseline,c) for c in examples]:
            raise ValueError("development inputs or baseline changed")
        return examples
    payload=(HERE/"holdout.json").read_bytes()
    if sha256(payload).hexdigest()!=SEALED:
        raise ValueError("holdout has changed")
    samples=json.loads(payload)
    if len(samples)!=48 or len(set(json.dumps(c,sort_keys=True) for c in samples))!=48:
        raise ValueError("invalid holdout size")
    return samples


if __name__=="__main__":
    ap=argparse.ArgumentParser()
    ap.add_argument("group",choices=("dev","holdout"))
    group=ap.parse_args().group
    output=compare(inputs(group),json.loads((HERE/f"ref-{group}.json").read_text()))
    print(json.dumps(output,separators=(",",":")))
