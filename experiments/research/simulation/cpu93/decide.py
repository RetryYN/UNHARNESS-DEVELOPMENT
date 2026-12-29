"""95. Does the interval permit a fixed portfolio? Count review as unresolved."""
import json
from study import read,medians,TEST,summary
from trial import adapter
from capacity import capacity

COUNTS=(4,16,64,256)


def portfolio():
    p=read("forecast")
    actual=medians(read("observed"),TEST)
    rows=[]
    for k,y in actual.items():
        s=k[0]
        scale=1e6*adapter(s).TASKS[s][1]
        lo,hi=p["x"][s]
        stream=dict(per_sec=1,ms=p["mid"][k]/scale,x_lo=lo,x_hi=hi)
        for n in COUNTS:
            result=capacity(cores=1,utilization=.7,background_ms=400,systems=n,streams=[stream])
            rows.append((n,result["state"],n*y<=300*scale,n*p["mid"][k]<=300*scale))
    def group(data):
        return dict(n=len(data),expected_fits=sum(f for _,_,f,_ in data),
                    point=summary([f==b for _,_,f,b in data]),
                    decided_correct=summary([a==("fits" if f else "over") for _,a,f,_ in data]),
                    review=sum(a=="measure" for _,a,_,_ in data),
                    admitted=sum(a=="fits" for _,a,_,_ in data),
                    unsafe=sum(a=="fits" and not f for _,a,f,_ in data),
                    denied_in_error=sum(a=="over" and f for _,a,f,_ in data),
                    point_unsafe=sum(b and not f for _,_,f,b in data),
                    point_denied_in_error=sum(not b and f for _,_,f,b in data))
    return dict(all=group(rows),by_count={str(n):group([r for r in rows if r[0]==n]) for n in COUNTS})


if __name__=="__main__":
    import sys
    from study import command
    command(["portfolio", *sys.argv[1:]])
    print(json.dumps(portfolio(),indent=2))
