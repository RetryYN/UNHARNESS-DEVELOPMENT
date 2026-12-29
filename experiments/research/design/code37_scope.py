"""Exploratory coverage only, on the full set of files in the targeted run."""
import ast
from hashlib import sha256
import inspect
import platform
from pathlib import Path

from code37 import analyze
from code37_score import ENCODERS, OTHERS, wave


def count(module):
    raw = Path(module.__file__).read_bytes()
    source = raw.decode("utf-8")
    result = dict(sha256=sha256(raw).hexdigest(), loops=0, range_loop=0, accepted=[])
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        loops = [n for n in node.body if isinstance(n, (ast.For, ast.AsyncFor, ast.While))]
        if not loops:
            continue
        result["loops"] += 1
        result["range_loop"] += any(
            isinstance(n,ast.For) and isinstance(n.iter, ast.Call) and
            isinstance(n.iter.func, ast.Name) and n.iter.func.id == "range" for n in loops)
        snippet = "\n".join(source.splitlines()[node.lineno-1:node.end_lineno])
        if analyze(snippet):
            result["accepted"].append([node.name, node.lineno])
    return result


def scan():
    modules = {fn.__module__:inspect.getmodule(fn) for fn in (*ENCODERS, wave._byteswap, *OTHERS)}
    results = {k: count(m) for k,m in modules.items()}
    return dict(python=platform.python_version(), modules=results)
