"""Evaluate paired forecasts using a generated example cohort."""
from datetime import datetime
import json

METHODS = ("plain","structure")
PHASES = set("SDBTOW")


def index(rows):
    by_id = {v["id"]:v for v in rows}
    if len(rows)!=len(by_id):
        raise ValueError("duplicate case")
    return by_id


def load(name):
    examples = ("A01","A03","A04","I01","O01")
    samples = {}
    for key in examples:
        truth = "B" if key == "I01" else "T"
        if name in METHODS:
            row = dict(phase="D" if key == "A01" else truth)
        elif name == "tickets":
            row = {}
        elif name == "answers":
            votes = {m:[[1, 1], [1, int(key != "A03" or m == "structure")]] for m in METHODS}
            row = dict(phase=truth, before="2000-01-01", fixed_at="2000-01-02",
                       started="2000-01-03", fix="example-" + key, head="same", parent="same",
                       files=["module.py"], rerun="/job/sample", judgments=votes)
        elif name == "ops":
            if not key.startswith("O"):
                continue
            row = dict(at="2000-01-01", until="2000-01-01",
                       judgments=dict(docs=(1,0), deep=(1,1)),
                       docs=dict(id=key, phase=truth, inspected=["docs/guide.md"]),
                       deep=dict(id=key, phase=truth, inspected=["module.py"]))
        else:
            raise ValueError("unknown cohort")
        samples[key] = dict(row, id=key)
    return samples


def validate(tickets, answers, predictions, disclosed=()):
    if set(predictions)!=set(METHODS) or any(data.keys()!=tickets.keys()
                                              for data in [answers,*predictions.values()]):
        raise ValueError("unpaired evidence")
    if len({x["fix"] for x in answers.values()})!=len(answers):
        raise ValueError("duplicate repair")
    for key,x in answers.items():
        moment = datetime.fromisoformat
        if not moment(x["before"])<moment(x["fixed_at"])<=moment(x.get("merged") or x["started"]):
            raise ValueError("invalid time order")
        if x["phase"] not in PHASES or x.get("pr") in disclosed:
            raise ValueError("unscorable or previously disclosed")
        if key[0] in "ABC":
            if x["head"]!=x["parent"] or not 1<=len(x["files"])<=8 or "/job/" not in x["rerun"]:
                raise ValueError("ineligible CI comparison")
        for name in METHODS:
            votes = x["judgments"][name]
            if len(votes)!=2 or any(len(v)!=2 or set(v)-{0,1} for v in votes):
                raise ValueError("missing or invalid rubric")
            if predictions[name][key]["phase"] not in PHASES|{"U"}:
                raise ValueError("invalid prediction")


def tally(keys, answers, predictions):
    scored = {}
    hits = {}
    for name,rows in predictions.items():
        phase = {k for k in keys if rows[k]["phase"]==answers[k]["phase"]}
        located = {k for k in phase if all(v[0] for v in answers[k]["judgments"][name])}
        hits[name] = {k for k in located if all(v[1] for v in answers[k]["judgments"][name])}
        actual_b = {k for k in keys if answers[k]["phase"]=="B"}
        proposed_b = {k for k in keys if rows[k]["phase"]=="B"}
        scored[name] = dict(phase=len(phase),phase_and_target=len(located),all_three=len(hits[name]),
                            held=sum(rows[k]["phase"]=="U" for k in keys),
                            extra_B=sorted(proposed_b-actual_b),missed_B=sorted(actual_b-proposed_b))
    agreed = {k for k in keys if predictions["plain"][k]["phase"]==predictions["structure"][k]["phase"]!="U"}
    wrong = sorted(k for k in agreed if answers[k]["phase"]!=predictions["plain"][k]["phase"])
    p,s = (hits[m] for m in METHODS)
    return dict(total=len(keys),**scored,both=len(p&s),plain_only=sorted(p-s),
                structure_only=sorted(s-p),neither=len(keys-(p|s)),
                phase_agreement=dict(returned=len(agreed),correct=len(agreed)-len(wrong),wrong=wrong))


def extra(answers, observations):
    if set(observations)!={k for k in answers if k.startswith("O")}:
        raise ValueError("unpaired follow-up")
    result = {}
    for name in ("docs","deep"):
        phase = located = exact = count = 0
        for k,row in observations.items():
            pred = row[name]
            files = pred["inspected"]
            if (row["at"]>row["until"] or row["until"]!=answers[k]["before"]
                    or pred["id"]!=k or not 0<len(files)<=6 or len(set(files))!=len(files)
                    or (name=="docs" and not all(f.startswith("docs/") for f in files))):
                raise ValueError("snapshot or observation budget")
            same = pred["phase"]==answers[k]["phase"]
            target,action = row["judgments"][name]
            phase += same
            located += same and target
            exact += same and target and action
            count += len(files)
        result[name] = dict(files=count,phase=phase,phase_and_target=located,all_three=exact)
    return result


def report():
    answers = load("answers")
    predictions = {n:load(n) for n in METHODS}
    validate(load("tickets"),answers,predictions)
    groups = dict(all="ABCIO",ci="ABC",review_and_test="I",operations="O")
    scores = {name:tally({k for k in answers if k[0] in initials},answers,predictions)
            for name,initials in groups.items()}
    scores["supplemental_only"] = extra(answers,load("ops"))
    return scores


if __name__=="__main__":
    print(json.dumps(report(),indent=2))
