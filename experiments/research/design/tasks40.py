"""Independent standard-library workloads with exact, batch-free references."""
from html import escape
from inspect import getsource
from itertools import accumulate
import json
import sys
from time import process_time_ns


def render(notes, width):
    blocks = []
    for start in range(0, len(notes), width):
        text = "\n".join(notes[start:start + width])
        blocks.append(escape(text, quote=True))
    return "\n".join(blocks)


def stock(moves, width):
    levels = []
    current = 0
    for start in range(0, len(moves), width):
        part = moves[start:start + width]
        totals = accumulate(part, initial=current)
        next(totals)
        levels.extend(totals)
        current = levels[-1]
    return levels


TASKS = {
    "E": (render, 1, "notes", "width",
          "メモ notes 件を先頭から最大 width 件ずつまとめ、最後の端数も含めて"
          "引用符などを HTML 用にエスケープします。入力順に改行でつないで返します。"),
    "F": (stock, 1, "moves", "width",
          "初期在庫はゼロです。入出庫の記録 moves 件を先頭から最大 width 件ずつ処理し、"
          "前の組の在庫を引き継ぎます。最後の端数も含め、各記録の直後の在庫を順に返します。"),
}


def cases():
    return [dict(id=key, text=spec, source=getsource(fn), count=count, batch=batch)
            for key, (fn, _, count, batch, spec) in TASKS.items()]


def fixture(key, n):
    if key == "E":
        examples = (
            ('A&B <5"', 'A&amp;B &lt;5&quot;'),
            ("O'Neil > 3", "O&#x27;Neil &gt; 3"),
            ("", ""),
            ("西口", "西口"),
            ("&lt;test&gt;", "&amp;lt;test&amp;gt;"),
        )
        pairs = [examples[i % len(examples)] for i in range(n)]
        return [raw for raw, _ in pairs], "\n".join(safe for _, safe in pairs)
    if key == "F":
        # Start with known inventory snapshots, then derive movements by differencing.
        levels = [(i * 17 + 43) % 103 for i in range(n)]
        moves = [level - previous for level, previous in zip(levels, [0] + levels)]
        return moves, levels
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


if __name__ == "__main__":
    args = sys.argv[1:]
    result = measure(args[0], *map(int, args[1:])) if args else cases()
    print(json.dumps(result, ensure_ascii=False))
