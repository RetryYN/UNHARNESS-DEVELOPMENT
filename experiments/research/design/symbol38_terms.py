"""Explain a selected additive sum for the cores schema."""
import json
from pathlib import Path

from symbol38 import digest, inputs, matrices, untouched, gain, require, split


def explain(folder, out, steps_lock):
    import numpy as np
    from sklearn.linear_model import Ridge
    name = "cores"
    _,rows,groups,raw = inputs(folder, name, steps_lock)
    targets = untouched(name,groups)
    _,base,rest = split(name,groups,0)
    keys = base+rest+targets
    plan = json.loads((Path(out)/"cores-0.json").read_text())
    lock = json.loads((Path(out)/"frozen.json").read_text())
    require(digest(plan)==lock[name]["plans"][0])
    label = plan["selected"]["expanded"]
    require(label == "log-sum(x12,x13)-add")
    x = np.array([raw[k] for k in keys])
    features = next(z for m,_,z in matrices(x) if m==label)
    model = Ridge(alpha=.1).fit(features[:96],np.log([float(rows[k]) for k in keys[:96]]))
    pred = np.exp(model.predict(features[96:]))
    require([gain(float(p),float(rows[r]),-1) for p,r in zip(pred,plan["roots"],strict=True)]
            == plan["predictions"][label])
    flags = [f"x{i}" for i,col in enumerate(x.T) if len(set(col))==2]
    terms = flags + [f"x11={int(v)}" for v in sorted(set(x[:,11]))]
    weights = model.coef_
    a,b,c,d,e,f = weights[-6:]
    u,v = x[:,12], x[:,13]
    require(min(u+v)>0)
    values = dict(intercept=model.intercept_, **dict(zip(terms,weights[:-6],strict=True)))
    values.update({"x12":a/max(u)+e/max(u+v), "x13":b/max(v)+e/max(u+v),
                   "x12=0":c, "x13=0":d, "ln(x12+x13)":f})
    return {k:round(float(v),9) for k,v in values.items()}
