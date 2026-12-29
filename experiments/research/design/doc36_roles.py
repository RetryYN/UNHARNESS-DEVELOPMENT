"""Post-hoc check: separate intended observations from negative examples."""
import re

from doc36 import normalize
from doc36_explore import clause
from doc36_score import marked, source_rows


def cells(line):
    return [normalize(c.strip()) for c in line.strip().strip("|").split("|")]


def read_expected(header, row, enhanced=True):
    if len(header) != len(row):
        return None
    index = [i for i,name in enumerate(header)
             if re.search("oracle|期待|観測", name, re.I)]
    if len(index) != 1:
        return None
    s = row[index[0]]
    if not enhanced:
        return clause(s)
    if m := re.search(r"(?:あたり|当たり|につき)\s*(\d+)\s*回", s):
        return ["per_unit", int(m[1])]
    if m := re.search(r"count.{0,20}?exactly\s*(\d+)", s, re.I):
        return ["calls", int(m[1])]
    if m := re.search(r"(?:append|呼び出しと.{0,10}作成)は\s*(\d+)\s*件", s):
        return ["calls", int(m[1])]
    return clause(s)


def check(sources, extra):
    candidates = {k:marked(s.splitlines()) for k,s in sources.items()}
    source_rows(extra, candidates)
    results = {}
    for k, doc in extra.items():
        lines = sources[k].splitlines()
        if set(candidates[k]) != {str(n) for n,_,_ in doc["lines"]}:
            raise ValueError("unexpected document revision")
        for i, _, label in doc["lines"]:
            if not lines[i-1].startswith("|"):
                continue
            j = i-1
            while j and lines[j-1].startswith("|"):
                j -= 1
            if not re.search("oracle|期待|観測", lines[j], re.I):
                continue
            parts = cells(lines[j]), cells(lines[i-1])
            observed = read_expected(*parts)
            results[f"{k}/{i}"] = dict(header=j+1, expected=label,
                                       whole=clause(lines[i-1]),
                                       expected_only=read_expected(*parts, enhanced=False),
                                       enhanced_only=read_expected(["oracle"], [normalize(lines[i-1])]),
                                       observed=observed)
    return results
