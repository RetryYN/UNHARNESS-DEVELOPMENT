"""Compare static formulas with actual calls in an explicit stdlib allowlist."""
import base64
import binascii
from collections import Counter
import email.base64mime
import email.contentmanager
from hashlib import sha256
import inspect
import platform
import plistlib
import pprint
import shutil
import sys
import tarfile
import wave

from code37 import analyze, visits

SIZES = (0, 1, 11, 12, 13, 56, 57, 58, 113, 114, 115, 511)
WIDTHS = (16, 76, 79)
ENCODERS = (base64.encodebytes, plistlib._encode_base64,
            email.contentmanager._encode_base64, email.base64mime.body_encode)
OTHERS = (shutil.copyfileobj, tarfile.copyfileobj, pprint._wrap_bytes_repr)


def work(fn):
    if fn is wave._byteswap:
        for width in (1,2,3,4):
            for frames in (0,1,2,31,128):
                yield frames*width, width
    else:
        for width in ((None,) if fn is base64.encodebytes else WIDTHS):
            for n in SIZES:
                yield n, width


def predict(fn, info, args):
    bound = inspect.signature(fn).bind(*args)
    bound.apply_defaults()
    scope = {**bound.arguments, "MAXBINSIZE":base64.MAXBINSIZE}
    if not info:
        return None, None
    if fn in ENCODERS and not any(c.split(".")[-1] == "b2a_base64" for c in info["calls"]):
        return None, None
    outer, total = visits(info, scope)
    step = info["ranges"][0][1]
    width, _ = visits({"ranges":[(step,1)]}, scope)
    floor = (len(args[0])//width)*(total//outer if outer else 1)
    return floor, total


def measure(fn, args):
    count = 0
    code = fn.__code__

    def profile(frame, event, arg):
        nonlocal count
        if frame.f_code is code and event == "c_call" and arg is binascii.b2a_base64:
            count += 1

    if fn is wave._byteswap:
        lines, first = inspect.getsourcelines(fn)
        location, = [first+i for i,s in enumerate(lines) if s.strip().startswith("swapped_data[")]

        def trace(frame, event, arg):
            nonlocal count
            if frame.f_code is code:
                if event == "line" and frame.f_lineno == location:
                    count += 1
                return trace

        old = sys.gettrace()
        try:
            sys.settrace(trace)
            out = fn(*args)
        finally:
            sys.settrace(old)
        data, width = args
        expected = b"".join(data[i:i+width][::-1] for i in range(0,len(data),width))
        if expected != out:
            raise ValueError("invalid byte order")
    else:
        old = sys.getprofile()
        try:
            sys.setprofile(profile)
            out = fn(*args)
        finally:
            sys.setprofile(old)
        if b"".join(base64.b64decode(line) for line in out.splitlines()) != args[0]:
            raise ValueError("encoding changed payload")
    return count


def score():
    counts = Counter()
    results = {}
    for fn in (*ENCODERS, wave._byteswap, *OTHERS):
        source = inspect.getsource(fn)
        info = analyze(source)
        key = fn.__module__+"."+fn.__name__
        entry = dict(source=sha256(source.encode()).hexdigest(), extracted=info)
        results[key] = entry
        if fn in OTHERS:
            counts["correct_holds"] += info is None
            continue
        rows = []
        entry["cases"] = rows
        counts["extracted"] += info is not None
        for n, width in work(fn):
            data = bytes(i % 251 for i in range(n))
            args = (data,) if width is None else (data, width)
            floor, formula = predict(fn, info, args)
            actual = measure(fn, args)
            rows.append([n, width, floor, formula, actual])
            counts["tested"] += 1
            counts["no_forecast"] += formula is None
            counts["floor"] += floor == actual
            counts["formula"] += formula == actual
            counts["nonempty"] += bool(n)
            counts["nonempty_matches"] += bool(n) and formula == actual
    return dict(python=platform.python_version(), totals=counts, functions=results)
