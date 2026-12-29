"""Choose two LRU quotas to meet a batch CPU target on most workloads."""
from collections import OrderedDict
from itertools import product
from random import Random
from time import process_time_ns
import zlib


SLOTS = (0, 4, 8, 16, 32)
BLOCK = 8192
USERS = ("steady", "reverse", "wide", "drift")


def configurations():
    return {f"{a}+{b}": (a, b) for a, b in product(SLOTS, repeat=2) if a+b <= 32}


def profile(name, final):
    if name == "drift" and final:
        return .15, 32, 16
    return {"steady": (.85, 8, 32), "reverse": (.15, 32, 8),
            "wide": (.5, 16, 16), "drift": (.70, 8, 16)}[name]


def requests(params, rng):
    share, a, b = params
    # Every fifth batch in expectation has a larger active set.
    if rng.random() < .20:
        a, b = 2*a, 2*b
    seq = []
    for _ in range(256):
        role = 0 if rng.random() < share else 1
        seq.append((role, rng.randrange((a,b)[role])))
    return seq


def serve(quotas, archive, seq):
    cache = (OrderedDict(), OrderedDict())
    out = []
    for role, key in seq:
        store = cache[role]
        if key in store:
            store.move_to_end(key)
            result = store[key]
        else:
            result = zlib.decompress(archive[role, key])
            if quotas[role]:
                if len(store) == quotas[role]:
                    store.popitem(last=False)
                store[key] = result
        out.append(result)
    return out


def measure(name, seed, n, final=False):
    source = Random(seed)
    order = Random(seed+10000)
    raw = {(i, k): source.randbytes(256)*(BLOCK//256)
           for i in range(2) for k in range(64)}
    archive = {k:zlib.compress(v) for k,v in raw.items()}
    options = configurations()
    timings = {k: [] for k in options}
    for _ in range(n):
        seq = requests(profile(name, final), source)
        expected = [raw[key] for key in seq]
        for k in order.sample(list(options), len(options)):
            start = process_time_ns()
            results = serve(options[k], archive, seq)
            elapsed = process_time_ns()-start
            if results != expected:
                raise ValueError("incorrect decompressed result")
            timings[k].append(round(elapsed/1000))
            del results
    return timings
