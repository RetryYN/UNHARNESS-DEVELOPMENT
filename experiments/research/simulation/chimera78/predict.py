"""Optional AT-33 prediction endpoint. Reads a row from stdin. Never sends requests."""
import argparse
import json
import sys
from fractions import Fraction

from follow import answer, plan
from model import ALPHABET, chimera, linear, validate
from forecast77 import book

FIELDS = {"groups","spare","until","weight"}



def commutes(row):
    # Within a group, grants and revocations can conflict. An R can also
    # observe an update in that group. Late groups cannot change first start.
    for batch in row["groups"][:row["until"]]:
        if len(batch)==1:
            continue
        if ("V" in batch and "D" in batch) or ("R" in batch and set(batch)&set("FPCDV")):
            return False
    return True


def predict(row, mode="auto", replies=()):
    if mode not in ("linear","chimera","auto") or len(replies)>2:
        raise ValueError("unexpected predictor or reply budget")
    if mode!="chimera":
        if type(row) is not dict or row.keys()!=FIELDS:
            raise ValueError("unpaired input")
        g,stop,slot,w = row["groups"],row["until"],row["spare"],row["weight"]
        if (type(g) is not list or type(stop) is not int or not 1<=stop<=len(g)<=11
                or type(slot) is not bool or type(w) is not int or w not in (1,3)):
            raise ValueError("invalid fields")
        # Common ordered case. Validate the whole trace, even after first start.
        if all(type(e) is str and e in ALPHABET for e in g):
            t = 0
            seen = set()
            for i,e in enumerate(g,1):
                if i>stop:
                    break
                if e=="V" or e=="D":
                    slot = e=="D"
                elif e=="R":
                    if "F" in seen and book("P" in seen,"C" in seen,slot):
                        t = i
                        break
                else:
                    seen.add(e)
        else:
            validate(row)
            if commutes(row):
                t = linear(row)
            elif mode=="linear":
                raise ValueError("input order unresolved, use chimera")
            else:
                t = None
        if t is not None:
            if replies:
                raise ValueError("no outstanding question")
            return dict(route="linear", first={str(t):"1"}, p_start="1" if t else "0",
                        status="certain", ask=None, execution_authorized=False)
    route = "chimera"
    if replies:
        tree = plan(row)
        pending = tree["tree"]
        for observed in replies:
            if type(observed) is not bool or "first" in pending:
                raise ValueError("no outstanding question or invalid answer")
            pending = pending["yes" if observed else "no"]
        if len(replies)==1 and "first" not in pending:
            first = chimera(row)["query"]["yes" if replies[0] else "no"]
        else:
            first = pending["first"]
        q = answer(tree["tree"],replies)
        if q["status"]!="ask":
            q = None
    else:
        result = chimera(row)
        first, q = result["first"], result["query"]
    ask = dict(group=q["group"],before=q["before"]) if q else None
    status = "certain" if len(first)==1 else ("ask" if ask else "review")
    return dict(route=route, first=first, p_start=str(1-Fraction(first.get("0","0"))),
                status=status, ask=ask, execution_authorized=False)


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode",choices=("auto","linear","chimera"),default="auto")
    parser.add_argument("--answers",default="",help="Y or N for each observed pair, in order")
    args = parser.parse_args()
    if set(args.answers)-{"Y","N"}:
        parser.error("answers must be Y or N")
    print(json.dumps(predict(json.load(sys.stdin),args.mode,[c=="Y" for c in args.answers]),sort_keys=True))
