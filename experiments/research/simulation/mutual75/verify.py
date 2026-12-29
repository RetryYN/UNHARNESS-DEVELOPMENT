"""Offline replay of the recorded comparison. Does not invoke P."""
from hashlib import sha256

import build
from predict import ORDERS, cases, key, rank
from run import compare_scan, load, score
from optional_inputs import source as model_source
import json
import sys
from pathlib import Path


def verify(results, controls):
    result = json.loads(Path(results).read_bytes())
    expected = load("predicted")
    if not (set(expected["runs"])==set(result["tests"])=={key(n,a,s) for n,a,_,s in cases()}):
        raise ValueError("verify invariant failed")
    if not (len(result["tests"])==63):
        raise ValueError("verify invariant failed")
    if not (score(result["tests"],expected["runs"])==dict(first_comparison=dict(match=39,missing=24),different={})):
        raise ValueError("verify invariant failed")
    if not (result["different"]=={}):
        raise ValueError("verify invariant failed")
    if not (rank(result["tests"])==rank(expected["runs"])==dict(Forward=9,Reverse=3,Mixed=6)):
        raise ValueError("verify invariant failed")
    # A missing case key or a missing failure index may never match.
    for k in ("Forward-5-5","Forward-9-9"):
        actual = result["tests"][k].copy()
        actual.pop("case")
        if not (compare_scan(actual,expected["runs"][k])["status"]=="missing"):
            raise ValueError("verify invariant failed")
    for version,count in (("original",657),("repaired",0)):
        raw = load(version)
        src = result[version]["source"]
        if not (sha256(build.project(raw).encode()).hexdigest()==src["Input.p"]):
            raise ValueError("verify invariant failed")
        if not (sha256(model_source("mutual75/Contract.p").read_bytes()).hexdigest()==src["Contract.p"]):
            raise ValueError("verify invariant failed")
        if len(raw["data"]) != 219 or len(raw["pairs"]) != 9:
            raise ValueError("incomplete panel")
        census = result[version]["census"]
        if not ((census["checked"],census["violations"],census["authorized"])==(1971,count,0)):
            raise ValueError("verify invariant failed")
        if not (all(v[0]=="1" for v in raw["data"].values())):
            raise ValueError("verify invariant failed")
        if not (set(raw["data"].values())==({"100000111"} if count else {"100000000"})):
            raise ValueError("verify invariant failed")
    if not (result["witness"]["reproduced"] is True):
        raise ValueError("verify invariant failed")
    if not (result["witness"]["replay_exit"]==0):
        raise ValueError("verify invariant failed")
    control = json.loads(Path(controls).read_bytes())
    for kind in ("choice","fixed"):
        for n in ORDERS:
            for args in ((5,5),(5,)):
                r=control[kind]["rows"][f"{n}/{args}"]
                cut = kind=="choice" and args==(5,5) and n!="Reverse"
                if not (r["end"]==("truncated" if cut else "violation")):
                    raise ValueError("verify invariant failed")
    print("OK: original and repaired P inputs, 63 forecasts, replay, 12 controls")


if __name__=="__main__":
    verify(*sys.argv[1:])
