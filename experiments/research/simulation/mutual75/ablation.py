"""Follow-up: vary one P scheduling point per row, keeping the rows and property fixed."""
from pathlib import Path
import json
import tempfile

import build
from predict import ORDERS
from run import load, observation


def main():
    # At 5 total steps we expect only the first three choices with the original scan.
    # If we fix the left/right inspection order, all three permutations should fail.
    output = {}
    with tempfile.TemporaryDirectory() as tmp:
        for kind in ("fixed","choice"):
            d = Path(tmp)/kind
            src = build.compile_model(d,load("original"),fixed=kind=="fixed")
            rows = {f"{n}/{args}":observation(d,n,args,False)
                    for n in ORDERS for args in ((5,5),(5,))}
            output[kind] = dict(source=src,rows=rows)
    print(json.dumps(output,indent=2))


if __name__=="__main__":
    main()
