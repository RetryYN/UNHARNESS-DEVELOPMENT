"""81. Score conditional queries against ordered SQLite receipts, separate from planning."""
from collections import Counter
from fractions import Fraction
from hashlib import sha256
import json
import sys

import grade
from follow import plan, answer
from model import chimera
from receipt import observe

FRESH = "f7b0e05fac6b911ba5763ad55aa2e6c24bce8e4667327d6cc4e5cb77e2c99d48"


def score(rows):
    counts = Counter()
    sums = Counter()
    examples = []
    for i,row in enumerate(rows):
        pending = list(observe(row))
        first = chimera(row)
        chosen = plan(row)
        tree = chosen["tree"]
        counts["capped"] += chosen["capped"]
        counts["rows"] += 1
        counts["schedules"] += len(pending)
        counts["planned_orders"] += chosen["expanded"]
        leaves = {}
        for path, actual, p in pending:
            q = first["query"]
            one = first["first"]
            history = []
            while True:
                response = answer(tree,history)
                if response["status"] != "ask":
                    break
                if not history and (not q or response["group"]!=q["group"] or response["before"]!=q["before"]):
                    raise ValueError("changed question")
                batch = path[response["group"]-1]
                history.append(grade.earlier(batch,*response["before"]))
                if len(history)==1:
                    one = q["yes" if history[0] else "no"]
                if len(history)>2:
                    raise ValueError("over budget")
            if bool(history)!=bool(q):
                raise ValueError("unpaired probe")
            leaves.setdefault(tuple(history),[]).append((path,actual,p))
            two = response["first"]
            if not set(two)<=set(one) or str(actual) not in two or (len(one)==1 and len(history)>1):
                raise ValueError("lost previous decision")
            counts.update(one=int(len(one)==1), two=int(len(two)==1),
                          second_asked=int(len(history)==2), first_asked=int(bool(history)),
                          harm=int(len(one)==1 and len(two)>1))
            sums.update(one=p*(len(one)>1), two=p*(len(two)>1),
                        first_asked=p*bool(history), second_asked=p*(len(history)==2))
        before_all = not first["query"] and len(first["first"])==1
        after_one = before_all or bool(first["query"] and first["query"]["unresolved"]=="0")
        complete = True
        for history,paths in leaves.items():
            observed = grade.normalized(grade.summarize(paths))
            if answer(tree,history)["first"]!=observed:
                raise ValueError("incorrect within-leaf probabilities")
            complete &= len(observed)==1
        counts.update(initial=before_all, complete_one=after_one, complete_two=complete)
        if not after_one:
            examples.append(dict(index=i, tree=tree))
    return dict(counts=dict(counts),expected={k:round(float(v/len(rows)),6)
                for k,v in sums.items()},improvements=examples)


def main(live):
    raw = (grade.HERE/"fresh81.json").read_bytes()
    if sha256(raw).hexdigest()!=FRESH:
        raise ValueError("unpaired second holdout")
    rows = json.loads(raw)
    old = grade.rows("dev")+grade.rows("holdout")
    def key(r):
        return (tuple("".join(sorted(s)) for s in r["groups"]),r["spare"],r["until"],r["weight"])
    if len(rows)!=64 or len(set(map(key,rows))-set(map(key,old)))!=64:
        raise ValueError("not a new set")
    refs = grade.external(rows) if live else grade.rows("second-results")["refs"]
    cross = grade.grade(rows,refs)
    return dict(refs=refs, first_check=cross["counts"], first_expected=cross["expected_per_row"],
                fresh=score(rows), revisit=score(grade.rows("holdout")))


if __name__=="__main__":
    result = main("--live" in sys.argv)
    if "--live" not in sys.argv and result!=grade.rows("second-results"):
        raise ValueError("results changed")
    print(json.dumps(result,sort_keys=True,separators=(",",":")))
