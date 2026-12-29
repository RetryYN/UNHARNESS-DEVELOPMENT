"""Two independent CPU workloads with ordered, batch-free reference results."""
from inspect import getsource
from time import process_time_ns


def energy(frames, width):
    result = []
    for start in range(0, len(frames), width):
        for frame in frames[start:start + width]:
            result.append(sum(x * x for x in frame))
    return result


def first_seen(scans, width):
    seen = {}
    for start in range(0, len(scans), width):
        seen.update(dict.fromkeys(scans[start:start + width]))
    return list(seen)


TASKS = {
    "G": (energy, 1, "frames", "width",
          "信号のフレーム frames 件を先頭から最大 width 件ずつ処理します。"
          "最後の端数も含め、各フレームの標本値の二乗和を入力順に返します。"),
    "H": (first_seen, 1, "scans", "width",
          "荷札の読み取り記録 scans 件を先頭から最大 width 件ずつ処理します。"
          "最後の端数も含め、重複する荷札番号は初回だけ残し、読み取り順に返します。"),
}


def cases():
    return [dict(id=key, text=spec, source=getsource(fn), count=count, batch=batch)
            for key, (fn, _, count, batch, spec) in TASKS.items()]


def fixture(key, n):
    if key == "G":
        centers = [(i * 217 % 8191) - 4095 for i in range(n)]
        # Symmetric offsets sum to zero and their squares sum to 110.
        return ([tuple(range(c - 5, c + 6)) for c in centers],
                [11 * c ** 2 + 110 for c in centers])
    if key == "H":
        data = [(i * 37 % 439) if i % 5 else i % 11 for i in range(n)]
        seen, order = set(), []
        for label in data:
            if label not in seen:
                order.append(label)
                seen.add(label)
        return data, order
    raise ValueError("unknown workload")


def measure(id, n, b, repetitions):
    if (id not in TASKS or any(type(x) is not int for x in (n, b, repetitions)) or
            n <= 0 or not 1 <= b <= 128 or repetitions <= 0):
        raise ValueError("check workload, input count, batch and repetitions")
    fn, multiplier, *_ = TASKS[id]
    data, expected = fixture(id, n)
    if fn(data, b) != expected:
        raise ValueError("warmup output mismatch")
    elapsed = []
    for _ in range(repetitions):
        start = process_time_ns()
        values = [fn(data, b) for _ in range(multiplier)]
        duration = process_time_ns() - start
        if any(value != expected for value in values):
            raise ValueError("measured output mismatch")
        if duration <= 0:
            raise ValueError("non-positive CPU duration")
        elapsed.append(duration)
        del values
    return elapsed
