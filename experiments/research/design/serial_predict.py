"""Generate two local candidates and freeze improvement estimates before measurement."""
from math import log2, ceil
import re
from statistics import median

from serial_lab import SETS, cases, plans, ensure, load, validate

# Research-only instances of the existing change format. No registered F/AT or product changes.
DESIGN = {
    "S": ("SQLiteの集計","索引なしで100等分のうち1組を集計","行","回","合計の列"),
    "J": ("JSONの表題","毎回読み直し、同じ順で全種類を巡回","回","種類","表題の列"),
    "G": ("GNU grepの検索","1ファイルずつ起動して一致行を数える","ファイル","KiB/ファイル","各ファイルの一致行数"),
    "N": ("Nodeの照合","各ファイルに8 MiBを都度確保して順に読む","ファイル","KiB/ファイル","件数、全バイト、集約値")
}


def examples():
    records = []
    for s,(title,description,u,v,output) in DESIGN.items():
        item = {"cases": [{}]}
        case = item["cases"][0]
        item.update(id=f"LAB-{s}",source="合成試験",need="同一出力のまま短縮",area="隔離試験",
                    title=title,actor="計測者",requirement=output+"を維持",design=description,
                    challenge="処理の省略や準備費の無視",check="入力別に独立計算と照合",
                    signal="出力の不一致・時間の増加",respond="現状に戻す",cases=[])
        for key,(n,k) in cases("test").items():
            if key[0] == s:
                item["cases"].append(dict(case,id=key,title=title,stage="高速化",
                    action=f"{n}{u}、{k}{v}で計測",expect=output+"が一致",
                    observe="起動・準備込みの所要時間",diagnose="回数、単価、入力差を照合"))
        records.append(item)
    return records


def decode(records):
    out = {}
    for doc in records:
        s, = [x for x,v in DESIGN.items() if v[1] == doc["design"] and v[0] == doc["title"]]
        u,v = DESIGN[s][2:4]
        for case in doc["cases"]:
            match = re.fullmatch(rf"(\d+){u}、(\d+){v}で計測",case["action"])
            if not match or case["id"] in out:
                raise ValueError("missing or ambiguous condition")
            out[case["id"]] = [s,*map(int,match.groups())]
    return out


def elapsed(rows,i,part="total"):
    times = [{"total":t,"build":b,"read":t-b}[part] for row in rows for j,t,b in row if j == i]
    return median(times)/1e6


def cost(fit,s):
    samples = [(n,k,rows) for key,rows in fit.items() if key[0]==s
               for n,k in [cases("fit")[key]]]
    def typical(fn):
        return median(fn(n,k,r) for n,k,r in samples)
    out = []
    for i in (1,2):
        stats = dict(rate=typical(lambda n,k,r: 1-elapsed(r,i)/elapsed(r,0)),
                     delta=typical(lambda n,k,r: elapsed(r,0)-elapsed(r,i)))
        if s=="S":
            stats.update(build=typical(lambda n,k,r: elapsed(r,i,"build")/(n*log2(n))),
                         read=typical(lambda n,k,r: elapsed(r,i,"read")/(n*k)),
                         scan=typical(lambda n,k,r: elapsed(r,0)/(n*k)))
        elif s=="J":
            hits = [elapsed(r,i)/n for n,k,r in samples if k<=plans(s,n,k)[i]]
            misses = [(elapsed(r,i)-elapsed(r,0))/n for n,k,r in samples if k>plans(s,n,k)[i]]
            stats.update(hit=median(hits),extra=median(misses),
                         parse=typical(lambda n,k,r: elapsed(r,0)/n))
        elif s=="G":
            stats["start"] = typical(lambda n,k,r:
                (elapsed(r,0)-elapsed(r,i))/(n-ceil(n/plans(s,n,k)[i])))
        else:
            # The startup cost does not vanish when allocation is removed.
            xy = [(n*k,elapsed(r,i)) for n,k,r in samples]
            slope = max(0,median((y2-y)/(x2-x) for x,y in xy for x2,y2 in xy if x2>x))
            stats.update(io=slope,fixed=max(0,median(y-slope*x for x,y in xy)))
            stats["alloc"] = typical(lambda n,k,r:(elapsed(r,0)-elapsed(r,i))/n)
        out.append(stats)
    return out


def gains(s,n,k,prior,coeffs):
    choices = plans(s,n,k)
    results = []
    for i,c in enumerate(coeffs,1):
        if s=="S":
            added = c["build"]*n*log2(n)+c["read"]*n*k
            main = prior-added
            no_before = c["scan"]*n*k-added
            raw = .99*prior
        elif s=="J":
            hits = n-k if k<=choices[i] else 0
            raw = prior*hits/n
            overhead = c["hit"]*hits + c["extra"]*(n-hits)
            main = raw-overhead
            no_before = c["parse"]*hits-overhead
        elif s=="G":
            fewer = n-ceil(n/choices[i])
            raw = prior*fewer/n
            no_before = fewer*c["start"]
            main = min(raw,no_before)
        else:
            raw = prior*(1-1/n if i==1 else 1-64/8192)
            main = prior-c["fixed"]-c["io"]*n*k
            no_before = n*c["alloc"]
        results.append(dict(model=min(prior,main),count=raw,no_before=no_before,
                            no_load=prior*c["rate"],typical=c["delta"],unchanged=0.0))
    return results


def interval_scale(s,band,coeffs):
    # The first two control observations are distinct from the last three scoring controls.
    errors = []
    for key,rows in band.items():
        if key[0]!=s:
            continue
        n,k = cases("band")[key]
        prior = elapsed(rows[:2],0)
        estimates = gains(s,n,k,prior,coeffs)
        base = elapsed(rows[2:],0)
        errors.append(max(abs(a["model"]-(base-elapsed(rows[2:],i)))/prior
                          for i,a in enumerate(estimates,1)))
    ensure(len(errors)==9)
    return sorted(errors)[ceil(.8*(len(errors)+1))-1]


def confident(prior,gain,lo,hi):
    return lo>=.05*prior and lo>=gain/1.2 and hi<=gain/.8


def ticket(s,n,k,prior,coeffs,width):
    entries = gains(s,n,k,prior,coeffs)
    for e in entries:
        gain = e["model"]
        lo,hi = gain-width*prior,gain+width*prior
        e.update(low=lo,high=hi,tight=confident(prior,gain,lo,hi))
    # Tie breaker: current version first, then smaller index.
    rank = sorted(range(3),key=lambda i:0 if not i else -entries[i-1]["low"])
    pick = rank[0]
    if pick and entries[pick-1]["low"]<.05*prior:
        pick = 0
    return dict(inputs=[s,n,k],prior=prior,choices=plans(s,n,k),estimates=entries,rank=rank,pick=pick)


def predict():
    pilot = load("pilot.json")
    validate(pilot["fit"],"fit",5)
    validate(pilot["band"],"band",5)
    validate(pilot["before"],"test",5,True)
    coeffs = {s:cost(pilot["fit"],s) for s in SETS}
    widths = {s:interval_scale(s,pilot["band"],coeffs[s]) for s in SETS}
    docs = decode(load("design.json"))
    free = load("inferred.json")
    ensure(docs.keys()==free.keys()==load("briefs.json").keys()==cases("test").keys())
    ensure(docs=={key:[key[0],n,k] for key,(n,k) in cases("test").items()})
    def generate(key,values):
        if values is None:
            return None
        s,n,k = values
        return ticket(s,n,k,elapsed(pilot["before"][key],0),coeffs[s],widths[s])
    records = {key:generate(key,v) for key,v in docs.items()}
    different = {}
    for key,v in free.items():
        other = generate(key,v)
        if other != records[key]:
            different[key] = other
    return dict(environment=pilot["environment"],coefficients=coeffs,scales=widths,
                tickets=records,prose_differences=different)
