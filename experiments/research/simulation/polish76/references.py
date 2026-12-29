"""Run both external executables with only the input arrays."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import p76
import tlc76


def run(cases, jar):
    with ThreadPoolExecutor(max_workers=2) as pool:
        p=pool.submit(p76.run,cases)
        tla=pool.submit(tlc76.run,cases,jar)
        return dict(p=p.result(),tlc=tla.result())


if __name__=="__main__":
    data=json.loads(Path(sys.argv[1]).read_text())
    print(json.dumps(run(data["cases"] if isinstance(data,dict) else data,sys.argv[2]),separators=(",",":")))
