"""Only project data into P. The assertions live in Contract.p."""
import hashlib
import json
import shutil
import subprocess
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from optional_inputs import source as model_source
from predict import HERE, ORDERS, SITE


def project(raw):
    pairs = raw["pairs"]
    sites = list(raw["data"])
    if len(pairs)!=9 or len(sites)!=219 or len({tuple(p) for p in pairs})!=9:
        raise ValueError("wrong data dimensions")
    rows = list(raw["data"].values())
    groups = list(dict.fromkeys(rows))
    lines = [f"fun siteCount(): int {{ return {len(sites)}; }}",
             f"fun probeSite(): int {{ return {sites.index(SITE)}; }}"]
    for i,vector in enumerate(groups):
        if len(vector)!=9 or set(vector).difference("0123"):
            raise ValueError("invalid observations")
        lines.append(f"fun vector{i}(col: int): tRow {{")
        for j,(a,b) in enumerate(pairs):
            m,d = (-1 if x is None else x for x in (a,b))
            lines.append(f"  if (col == {j}) {{ return (miss={m}, dup={d}, code={vector[j]}); }}")
        lines += ['  assert false, "column";', '  return (miss=-1,dup=-1,code=3);','}']
    lines.append('fun sample(site: int,col: int): tRow {')
    for i,row in enumerate(rows):
        if row!=groups[0]:
            lines.append(f"  if (site == {i}) {{ return vector{groups.index(row)}(col); }}")
    lines += ['  return vector0(col);','}']
    for name,order in ORDERS.items():
        if sorted(order)!=list(range(9)):
            raise ValueError("not a permutation")
        lines += [f'machine {name} {{ start state Init {{ entry {{ var idx: seq[int];']
        lines.extend(f'  idx += (sizeof(idx), {i});' for i in order)
        lines += ['  scan(idx); } } }', f'test tc{name} [main={name}]: {{ {name} }};']
    return '\n'.join(lines)+'\n'


def compile_model(directory,raw,*,fixed=False):
    src = directory/'src'
    src.mkdir(parents=True)
    shutil.copy(model_source("mutual75/Cross.pproj"),directory)
    shutil.copy(model_source("mutual75/Contract.p"),src)
    if fixed:
        contract = src/'Contract.p'
        code = contract.read_text()
        if not (code.count("flip = choose(2);")==1):
            raise ValueError("compile_model invariant failed")
        contract.write_text(code.replace("flip = choose(2);","flip = 0;"))
    payload = project(raw)
    (src/'Input.p').write_text(payload)
    proc = subprocess.run(['p','compile'],cwd=directory,capture_output=True,text=True,timeout=120)
    if proc.returncode or 'Compilation succeeded.' not in proc.stdout:
        raise RuntimeError("P compile failed")
    return {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(src.glob('*.p'))}


if __name__=='__main__':
    import sys
    print(compile_model(Path(sys.argv[2]),json.loads(Path(sys.argv[1]).read_text())))
