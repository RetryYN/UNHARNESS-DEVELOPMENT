"""Original adapters for four standard-library workloads with exact output checks."""
from decimal import Decimal, ROUND_HALF_UP, localcontext
from heapq import merge
from inspect import getsource
import json
from random import Random
from struct import pack
import sys
from time import process_time_ns


def receive(events, limit):
    result = []
    for start in range(0, len(events), limit):
        payload = "[" + ",".join(events[start:start + limit]) + "]"
        result.extend(json.loads(payload))
    return result


def encode(samples, width):
    result = bytearray()
    for offset in range(0, len(samples), width):
        part = samples[offset:offset + width]
        result.extend(pack(f">{len(part)}I", *part))
    return bytes(result)


def rank(scores, window):
    runs = []
    for i in range(0, len(scores), window):
        runs.append(sorted(scores[i:i + window]))
    return list(merge(*runs))


def bill(prices, chunk):
    result = []
    cent = Decimal("0.01")
    for j in range(0, len(prices), chunk):
        with localcontext() as context:
            context.prec = 24
            context.rounding = ROUND_HALF_UP
            result.extend(value.quantize(cent) for value in prices[j:j + chunk])
    return result


# Adapter, number of full passes per timing, source and capacity parameter, design.
TASKS = {
    "A": (receive, 1, "events", "limit",
          "受信した events 件の通知を先頭から最大 limit 件ずつまとめて読み込みます。"
          "最後の端数も処理し、全件を受信順で返します。"),
    "B": (encode, 4, "samples", "width",
          "計測値は全部で samples 件です。1回に最大 width 件ずつ順に変換し、"
          "端数も含め、各値を上位バイトから4バイトで出力します。"),
    "C": (rank, 1, "scores", "window",
          "全 scores 件の成績を先頭から window 件ずつに区切り、最後の端数も順に整列します。"
          "各組の結果を併合して、全体を得点と受付番号の昇順に並べます。"),
    "D": (bill, 2, "prices", "chunk",
          "明細 prices 件を順番に、1回あたり最大 chunk 件ずつ処理します。"
          "端数も同じ手順で金額を小数第2位まで四捨五入し、入力順を保ちます。"),
}


def cases():
    return [dict(id=key, text=spec, source=getsource(fn), count=count, batch=batch)
            for key, (fn, _, count, batch, spec) in TASKS.items()]


def fixture(key, n):
    # Ground truth does not depend on batch size or on the algorithm under test.
    rng = Random(4001)
    if key == "A":
        rows = [{"id":i, "route":rng.choice(["north", 'a,"b', "南", "西"]), "active":i%3 != 0}
                for i in range(n)]
        return [json.dumps(r, ensure_ascii=False) for r in rows], rows
    if key == "B":
        data = [rng.randrange(2**32) for _ in range(n)]
        return data, b"".join(v.to_bytes(4, "big") for v in data)
    if key == "C":
        data = [(rng.randrange(50), i) for i in range(n)]
        return data, sorted(data)
    if key == "D":
        mills = [rng.randrange(1000000) for _ in range(n)]
        def convert(number, places):
            whole, fraction = divmod(number, 10**places)
            return Decimal(f"{whole}.{fraction:0{places}d}")
        return ([convert(m,3) for m in mills], [convert((m+5)//10,2) for m in mills])
    raise ValueError("unknown workload")


def measure(id, n, b, repetitions):
    if (id not in TASKS or any(type(x) is not int for x in (n,b,repetitions)) or
            n <= 0 or not 1 <= b <= 128 or repetitions <= 0):
        raise ValueError("check workload, input count, batch and repetitions")
    fn, multiplier, *_ = TASKS[id]
    data, expected = fixture(id, n)
    if fn(data,b) != expected:
        raise ValueError("warmup output mismatch")
    elapsed = []
    for _ in range(repetitions):
        start = process_time_ns()
        values = [fn(data,b) for _ in range(multiplier)]
        duration = process_time_ns()-start
        if any(value != expected for value in values):
            raise ValueError("measured output mismatch")
        elapsed.append(duration)
        del values
    return elapsed


if __name__ == "__main__":
    args = sys.argv[1:]
    result = measure(args[0], *map(int, args[1:])) if args else cases()
    print(json.dumps(result, ensure_ascii=False))
