"""Replay the recorded scores and check input identity and completion evidence."""
from hashlib import sha256
import json

from score import HERE, inputs, compare
from cases import u, v
from unharness76 import integrated


def read(name):
    return json.loads((HERE/name).read_text())


def require(value,why):
    if not value:
        raise ValueError(why)


def verify():
    for name,digest in read("fixture-digests.json").items():
        require(sha256((HERE/name).read_bytes()).hexdigest()==digest,name)
    for group in ("dev","holdout","replay"):
        from replay import trials
        examples=trials() if group=="replay" else inputs(group)
        refs=read(f"ref-{group}.json")
        n=len(examples)
        require(refs["p"]["schedules"]==1 and refs["p"]["checked"]==n,group)
        phases=n+sum(r[2]!="none" for r in refs["tlc"]["outcomes"])
        require([refs["tlc"][k] for k in ("states","distinct","depth")]==
                [n+33*phases,16*phases,10 if phases>n else 5],group)
        scored=compare(examples,refs)
        require(scored==read(f"score-{group}.json"),group)
        require(not scored["regressions"] and not scored["new"]["exceptions"],group)
        if group=="replay":
            for i,r in enumerate(scored["outputs"]["new"]):
                require(r[0]==("candidate","missing","unmodeled")[i%3],f"trial {i}")
                if i%3==0:
                    require(r[1]==1<<((i//3)%4),f"trial {i} truth")
        print(group,n,scored["old"]["matches"],scored["new"]["matches"])
    data=integrated(u.frozen(),v.synthetic())
    require(data["validation"]["measurement_checks_passed"] and
            not data["execution_authorized"] and data["adopted"] is None,"scope")
    require(data["validation"]["at22"]==read("at22.json"),"AT-22")
    old=v.integrated(u.frozen(), v.synthetic())
    for report in (old,data):
        report.pop("scenario")
        report["validation"].pop("at22")
    require(data==old,"non-diagnostic output changed")
    print("OK: reference pairing, model coverage, scores and other integrated views")


if __name__=="__main__":
    verify()
