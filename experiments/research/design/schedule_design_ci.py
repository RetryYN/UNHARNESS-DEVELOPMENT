"""Pre-change projections for six synthetic workflow variants."""
from collections import Counter
from statistics import median

DOCS = {name: (name,) for name in ("shard","split","gates","sequence","marker","early")}
W = ("W1","W2","W3")
LIGHT = ("C","P","S")


def check(value):
    if not value:
        raise ValueError("unverified synthetic design or observation")


def load(name):
    if name == "forecast":
        return forecast()
    if name == "design":
        return {k: dict(sources=[{"ref": k}], width=3, repeat=3, slowest=1.5,
                        windows=[36], linux=[28], proposed=[18], test=20, other=8, light=9,
                        win=36, delay=4, parents=["P","S","L"], new_step=1,
                        moves={x:x for x in (*LIGHT,"L","prep")}) for k in DOCS}
    if name not in {"before","after","index"}:
        raise ValueError("unknown panel")
    data = {}
    for i, k in enumerate(DOCS):
        record = {"cut": 500}
        for side in ("before", "after"):
            post = side == "after"
            rows, runs = [], []
            for n in range(4):
                rid = 10*i + 4*post + n
                t = 100*n + 500*post
                runs.append([rid, t, f"group-{rid}", post and n == 0])
                def job(end, detail=None):
                    return [t, t+1, t+end, detail if detail is not None else {"send":[1]}]
                linux = {"prep": 2, "C": 1, "P": 1, "S": 2, "L": 20} if k == "split" and not post else None
                jobs = {"L": job(28, linux), "NL": job(8), "NW": job(9)}
                if k != "shard" and (post or k != "split"):
                    jobs.update({"C": job(3), "P": job(7), "S": job(8)})
                    if k == "early":
                        jobs["S"][3]["analog"] = [2]
                if k == "shard" and not post:
                    jobs["W"] = job(36, 24)
                else:
                    jobs.update({w:job(26+j if post else 35+j) for j,w in enumerate(W)})
                end = max(x[2] for x in jobs.values()) + 2 - t
                jobs["A"] = [t+end-2, t+end-1, t+end, {"send":[1]}]
                rows.append([rid, jobs])
            record[side] = dict(workflow=side, runs=runs)
            if name == side:
                data[k] = rows
        if name == "index":
            data[k] = record
    return data


def validate(idx):
    seen = set()
    check(idx.keys()==DOCS.keys())
    for key,item in idx.items():
        check(item["before"]["workflow"]!=item["after"]["workflow"])
        for side in ("before","after"):
            for rid,stamp,sha,known in item[side]["runs"]:
                check(rid not in seen and (stamp<item["cut"])==(side=="before"))
                check(sha==f"group-{rid}" and type(known) is bool)
                seen.add(rid)


def panel(idx,key,records,side):
    item = idx[key]
    check([r[0] for r in records]==[r[0] for r in item[side]["runs"]])
    light = () if key=="shard" or (side=="before" and key=="split") else LIGHT
    windows = ("W",) if key=="shard" and side=="before" else W
    out = []
    for rid,j in records:
        if isinstance(j,str):
            check(j in ("not_green","missing_steps","bad_clock","not_full","empty","overlap"))
            continue
        check(set(j)=={"A","L","NL","NW",*light,*windows})
        for c,s,e,_ in j.values():
            check(c<=s<=e<=j["A"][2] and (side!="before" or e<item["cut"]))
        out.append(j)
    return out


def design(key,d):
    # This arm does not accept observed PR records.
    if key=="shard":
        before = max(median(d["windows"]),median(d["linux"]))
        return before,before-max(median(d["proposed"]),median(d["linux"]))
    if key=="notice":
        before = d["test"]+d["other"]
        return before,before-d["light"]
    if key=="split":
        return d["win"],0
    if key=="gates":
        return d["win"],-d["delay"]
    if key=="sequence":
        return d["win"],-min(d["win"],d["test"]+d["other"])
    return None,None


def time_to(j,stages):
    return max(j[k][2] for k in stages)-min(t[0] for t in j.values())


def last(j):
    return max((k for k in j if k!="A"),key=lambda k:j[k][2])


def replay(key,j,d):
    elapsed = time_to(j,["A"])
    end = j[last(j)][2]
    def delayed(k,shift):
        return j[k][2]+shift
    if key in ("split","notice"):
        c,s,e,steps = j["L"]
        start = min(row[0] for row in j.values())
        durations = {g:sum(t for i,t in steps.items() if d["moves"][i]==g) for g in (*LIGHT,"L","prep")}
        common = durations["prep"]+max(0,e-s-sum(steps.values()))+s-c
        classified = c+common+durations["C"]
        finish = {g:classified+common+durations[g] for g in ("P","S","L")}
        if key=="notice":
            return e-start,e-max(finish["P"],finish["S"])
        projected = max(*finish.values(),*(j[k][2] for k in (*W,"NL","NW")))
    elif key=="shard":
        test = j["W"][3]
        check(test>d["repeat"])
        saved = (test-d["repeat"])*(1-d["slowest"]/d["width"])
        projected = max(j["W"][2]-saved,*(j[k][2] for k in ("L","NL","NW")))
    elif key=="gates":
        gate = max(j["P"][2],j["S"][2])
        projected = max(gate+max(0,j[k][0]-(j["C"][2] if k=="L" else min(t[0] for t in j.values())))
                        +j[k][2]-j[k][0] for k in (*W,"L","NL","NW"))
    elif key=="sequence":
        wait = max(0,j["L"][2]-max(j[k][2] for k in d["parents"] if k!="L"))
        projected = max(delayed(k,wait) if k in W else j[k][2] for k in j if k!="A")
    elif key=="marker":
        # Three sequential units on the PR critical path. Include writes and aggregation as unknown.
        uploads = [t for row in j.values() for t in row[3]["send"]]
        check(len(uploads)>0)
        projected = end+3*median(uploads)
    else:
        check(key=="early" and j["S"][3]["analog"])
        projected = end+max(0,j["S"][2]+d["new_step"]*median(j["S"][3]["analog"])-max(j["P"][2],j["S"][2]))
    return elapsed,end-projected


def forecast():
    idx,facts,pre = (load(s) for s in ("index","design","before"))
    validate(idx)
    out = {}
    for key in [*DOCS,"notice"]:
        group = "split" if key=="notice" else key
        d = facts[group]
        check(d["sources"][0]["ref"]==DOCS[group][0])
        before,delta = design(key,d)
        sample = panel(idx,group,pre[group],"before")
        check(len(sample)>=3)
        base,gain = map(median,zip(*(replay(key,j,d) for j in sample)))
        out[key] = dict(n=len(sample),design_s=delta,design_base_s=before,
                        aided_s=round(gain,6),aided_base_s=base,last_unit=dict(Counter(last(j) for j in sample)))
    return out
