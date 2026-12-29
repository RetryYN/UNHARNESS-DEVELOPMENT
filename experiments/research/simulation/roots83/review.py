"""Explain a supplied receipt vector. No inference from unobserved data as if measured."""
import json
import sys

from diagnose import BOUNDARIES, explain


def review(evidence):
    result = explain(evidence)
    if result["status"] in ("missing","unmodeled"):
        return result
    increments, inherited = [], []
    for tag,source,target in BOUNDARIES:
        if source not in evidence or target not in evidence:
            continue
        a,b = evidence[source], evidence[target]
        if not a:
            continue
        edge = dict(boundary=tag,source=source,target=target,counts=[a,b])
        if b>a:
            increments.append(dict(edge,extra=b-a))
        elif a==b and b>1:
            inherited.append(edge)
    result.update(local_growth=increments, inherited=inherited)
    if len(result["focus"])>1:
        result["next"] = "計上・表示の起点を分ける追加観測"
    elif len(result["visible"])>1:
        result["next"] = "焦点は特定済み。併発した経路・世代の影響を確認"
    elif result["possible_assignments"]>1:
        result["next"] = "停止理由と正当性を確認し、隔離した再現試験で下流を再照会"
    else:
        result["next"] = "候補の責務と要求を照合"
    return result


if __name__=="__main__":
    print(json.dumps(review(json.load(sys.stdin)),ensure_ascii=False,indent=2))
