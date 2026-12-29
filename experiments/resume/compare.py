"""Crash and resume one synthetic operation, with the plain driver and with LangGraph."""
from dataclasses import asdict, replace
import json
from pathlib import Path
import sys

import fixture as base

STAGES = ("issue","reserve","recover","decision","publish","check","precommit","committed")
CASES = STAGES + ("revoked","reassigned")


def trial(case, deps, measure=None):
    if measure is None:
        from meter import measure  # Windows x64 only. Another runner can check the results without the costs.
    f = base.Integration()
    f.setUp()
    observations = {}

    def invoke(label, a, crash=None, resume=False):
        log = f.path.with_suffix(".steps")
        log.write_text("", encoding="utf8")
        result, cost = measure(dict(assignment=asdict(a), path=str(f.path), until=f.until,
                                    crash=crash, resume=resume,
                                    pause=case=="pause", deps=deps))
        observations[label] = dict(**cost, calls=log.read_text("utf8").splitlines(),
                                   state=result["state"] if result else "exit71")
        return result

    try:
        h, a, other = f.host, base.MAIN, base.OTHER
        if case == "pause":
            f.assertEqual(invoke("first",a)["state"],"paused")
        else:
            invoke("first",a,case if case in STAGES else "check")
        f.counts("main",int(case=="committed"))
        previous = h.receipt("main")
        successor = None
        if case == "revoked":
            f.assertTrue(h.ledger.record(a,"revoked"))
        if case == "reassigned":
            f.assertEqual(h.desk.stop("main",1),1)
            f.assertTrue(h.offer_successor(a,"c",f.until))
            for fact in ("stopped","revoked","unused"):
                f.assertTrue(h.ledger.record(a,fact))
            replacement = h.ledger.check("main")
            f.assertEqual(replacement.state,"reassigned")
            successor = replacement.assignment
            other = replace(other,worker="a")
        if case != "pause":
            f.assertEqual(invoke("other",other)["state"],"received")
            f.counts("other",1)
        result = invoke("resume",a,resume=True)
        if case in ("revoked","reassigned"):
            f.assertEqual(result["state"],"held")
            f.counts("main",0)
            if successor:
                result = invoke("successor",successor)
                f.assertEqual(result["state"],"received")
            else:
                return observations
        else:
            f.assertEqual(result["state"],"replay" if previous else "received")
        f.counts("main",1)
        f.assertEqual(h.receipt("main"),result["id"])
        if previous:
            f.assertEqual(previous,result["id"])
        with base.transaction(f.path) as db:
            f.assertEqual(db.execute("SELECT count(*) FROM leases WHERE task='main' AND state='pending'").fetchone()[0],0)
        return observations
    finally:
        f.doCleanups()


def main():
    deps = str(Path(sys.argv[1]).resolve(strict=True))
    for i,case in enumerate(sys.argv[2:] or (*CASES,"pause")):
        variants = ("base","graph") if i%2==0 else ("graph","base")
        for mode in variants:
            if case=="pause" and mode=="base":
                continue
            result = trial(case, deps if mode=="graph" else None)
            print(json.dumps(dict(case=case, mode=mode, steps=result)), flush=True)


if __name__ == "__main__":
    main()
