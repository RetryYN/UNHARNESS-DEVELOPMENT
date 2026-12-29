"""Check whether a deliberately wrong tie-break in either reference could pass unnoticed."""
from concurrent.futures import ThreadPoolExecutor
from importlib.util import spec_from_file_location, module_from_spec
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from optional_inputs import source as model_source
from tempfile import TemporaryDirectory
import json
import shutil
import sys

from cases import HERE, run_one
from references import run
from unharness76 import isolate_capacity

normal, limited = [50,0,0,0], [40,10,0,0]
case = dict(catalogue=[normal,limited,limited,limited],row=limited,
            link=normal,receiver=limited,budget=1)


def variant(root, name, ext, old, new):
    mod=root/(name+".py")
    shutil.copyfile(HERE/mod.name,mod)
    source=model_source("polish76/Contract76."+ext)
    body=source.read_text()
    if body.count(old)!=1:
        raise ValueError("unexpected source for control")
    (root/source.name).write_text(body.replace(old,new))
    spec=spec_from_file_location("control_"+name,mod)
    module=module_from_spec(spec)
    spec.loader.exec_module(module)
    module.contract = lambda: root / source.name
    return module


def check(jar):
    # For a link-only fault a link reset restores the baseline, a receiver reset does not.
    expected=["candidate",2,"link"]
    normal_run=run([case],jar)
    if not (normal_run["p"]["outcomes"]==normal_run["tlc"]["outcomes"]==[expected]):
        raise ValueError("check invariant failed")
    if not (run_one(isolate_capacity,case)==expected):
        raise ValueError("check invariant failed")
    with TemporaryDirectory() as d, ThreadPoolExecutor(max_workers=2) as pool:
        p=variant(Path(d),"p76","p","left >= right","left > right")
        t=variant(Path(d),"tlc76","tla","IF r > l","IF r >= l")
        mutated=pool.submit(p.run,[case])
        try:
            t.run([case],jar)
        except RuntimeError as exc:
            if "Invariant Policy is violated" not in str(exc):
                raise
        else:
            raise AssertionError("TLC unexpectedly accepted tie-break change")
        changed=mutated.result()["outcomes"][0]
        if not (changed==["ambiguous",10,"receiver"]):
            raise ValueError("check invariant failed")
        return dict(reference=expected,changed_p=changed,changed_tlc="Invariant Policy is violated")


if __name__=="__main__":
    print(json.dumps(check(sys.argv[1])))
