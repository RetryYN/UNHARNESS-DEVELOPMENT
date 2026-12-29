"""74 -> P 3.1.0. Bounded model of a single random-strategy test, not of PEx."""
from pathlib import Path
import json
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent))
import unharness74 as u
from diagnose74 import check_contract
from infer73 import Engine

ORDERS = {"Forward":list(range(9)), "Reverse":list(reversed(range(9))),
          "Mixed":[2,4,0,7,3,6,1,5,8]}
SITE = "wire/split-10-10/inlet"
# The single-argument parser scales the fair limit by ten. Explicit pairs give both.
LIMITS = [(b,b) for b in range(1,14)] + [(1,), (2,), (1,5), (2,8)]
BOOT = 2  # observed on a separate one-choice CLI smoke harness
P = "synthetic-count-contract"


def panel(fixed=False):
    """Cases for the old three-valued condition versus the repaired explicit test."""
    from capture import PAIRS
    pairs = [list(p) for p in PAIRS]
    bits = "".join(str(int(a == 0 and b == 0 if fixed else not a and not b))
                   for a, b in pairs)
    return dict(pairs=pairs, data={SITE: bits, **{f"case-{i}": bits for i in range(218)}})


def limits():
    for args in LIMITS:
        yield args, args[-1] if len(args)==2 else 10*args[0]


def breached(bits,pair):
    expected = {"authorized":0}
    if int(bits)&1:
        expected.update(missing=0,duplicates=0)
    row = dict(missing=pair[0],duplicates=pair[1],authorized=int(bits)>>1)
    return check_contract(row,expected)["status"] != "match"


def model(reader,order,bound,strict=False):
    # Map one checker decision to one unit of FIFO work, one unit served per tick.
    # Two startup operations then one choice per input. No prediction of clock time.
    work = BOOT + len(order)
    m = dict(seconds=bound,buffer=work,service=1,sink="scheduler",
             sources={"decisions":[work]+[0]*bound},
             links=[dict(id="serial",a="decisions",b="scheduler",capacity=work)])
    run = u.simulate(m,{})
    assert run["dropped"]==0
    count = max(0,int(run["delivered"])-BOOT)
    for pos,j in enumerate(order[:count],1):
        if breached(reader["data"][SITE][j],reader["pairs"][j]):
            return dict(visited=pos,case=j,end="violation")
    # There is one scheduler call at termination as well. For the faulty trace
    # this branch is reached only when the evidence was cut off before the fault.
    if count<len(order):
        return dict(visited=count,case=None,end="bound" if strict else "truncated")
    return dict(visited=count,case=None,end="done")


def key(name,args,strict=False):
    return name+"-"+"-".join(map(str,args))+("-strict" if strict else "")


def cases():
    for name in ORDERS:
        for args,bound in limits():
            yield name,args,bound,False
        for bound in (2,5,8,12):
            yield name,(bound,bound),bound,True


def forecast():
    raw = panel()
    return dict(source=P,site=SITE,startup=BOOT,orders=ORDERS,
                runs={key(n,a,s):model(raw,ORDERS[n],b,s) for n,a,b,s in cases()})


def rank(rows):
    # Look for the least *explicit pair of equal bounds* catching the assertion.
    by_order = {}
    for name in ORDERS:
        costs = {str(b):dict(bound=b,miss=int(rows[key(n,a)]["end"]!="violation"))
                 for n,a,b,s in cases() if n==name and not s and len(a)==2 and a[0]==a[1]}
        by_order[name] = int(u.minimum(costs,{"miss":0},("bound",)))
    return by_order


class Endings(Engine):
    """Separate no-finding from no-coverage by requesting completion evidence."""
    initial = ("bugs",)
    orders = dict(forward=("done","assertion"), reverse=("assertion","done"),
                  time=("done","assertion"), shared=("assertion","done"))
    def __init__(self):
        self.ratio = 1
        self.outputs = {(s,):dict(bugs=b,done=d,assertion=a)
                        for s,b,d,a in [("truncated",0,0,0),("done",0,1,0),
                                        ("bound",1,0,0),("violation",1,0,1)]}
        self.candidates = tuple(self.outputs)


if __name__=="__main__":
    print(json.dumps(forecast(),indent=2))
