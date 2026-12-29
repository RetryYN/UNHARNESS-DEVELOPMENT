"""Collect decisions from a synthetic in-memory fixture. No expected verdicts are inputs."""
from hashlib import sha256
from pathlib import Path
import json
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import unharness74 as u
import verify74 as v

# All observed count classes first, then one or both unknown. None is JSON null.
PAIRS = [(0,0),(0,1),(1,0),(1,1),(1,None),(None,1),(0,None),(None,0),(None,None)]


def capture():
    f = u.frozen()
    raw = v.synthetic()
    index = [v.WIRE.index(k) for k in ("missing","duplicates")]
    data = {}
    for table in ("wire","controls"):
        for key,row in raw[table].items():
            if not (all(type(row[i]) is int and row[i] == 0 for i in index)):
                raise ValueError("capture invariant failed")
            bits = []
            for a,b in PAIRS:
                row[index[0]],row[index[1]] = a,b
                report = v.integrated(f,raw)
                passed = report["validation"]["measurement_checks_passed"]
                auth = report["execution_authorized"]
                if not (type(passed) is bool and type(auth) is bool):
                    raise ValueError("capture invariant failed")
                bits.append(str(int(passed) + 2*int(auth)))
            row[index[0]],row[index[1]] = 0,0
            data[table+"/"+key] = "".join(bits)
    if not (raw == v.synthetic()):
        raise ValueError("capture invariant failed")
    paths = [Path(v.__file__), Path(u.__file__)]
    if hasattr(v, "measured75"):
        paths.append(Path(v.measured75.__file__))
    return dict(files={p.name:sha256(p.read_bytes()).hexdigest() for p in paths}, pairs=PAIRS, data=data)


if __name__ == "__main__":
    print(json.dumps(capture(),indent=2))
