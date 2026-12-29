"""Time the receiver's Python input digest against a separate program on the same trusted export.

  python3 -B experiments/independent/direct_swap.py --sha COMMIT --candidate DIGEST

The candidate is the runtime_digest example of experiments/snapshot, or a .py file with the same protocol: workers
as the argument, NUL-delimited names on stdin and "count sha256" on stdout. The swap lasts for this process only.
"""
import subprocess

from compare_chain import Chain, command, cpu, environment, main, require, summary, tick


def adapter(root, runtime, candidate, workers, expected):
    names = [p.relative_to(root).as_posix() for p in runtime.input_paths() if p.is_file()]
    reply = subprocess.run([*command(candidate), str(workers)], input=("\0".join(names) + "\0").encode(),
                           cwd=root, capture_output=True, check=True, timeout=30).stdout
    require(reply.replace(b"\r\n", b"\n") == f"{len(names)} {expected}\n".encode(), "wrong digest")
    return expected


def compare(root, db, candidate, rounds):
    require(rounds > 0 and rounds % 3 == 0, "use complete rotations")
    chain = Chain(root, db, 3 * (rounds + 1))
    rt, original = chain.rt, chain.rt.baseline
    expected = original()
    options = {"python": original}
    for n in (1, 4):
        options[f"candidate{n}"] = lambda n=n: adapter(root, rt, candidate, n, expected)

    # Every reader has to match the fixed input and notice a change before any timing is accepted.
    for name in ("candidate1", "candidate4"):
        options[name]()
    source = root / "REQUIREMENTS.md"
    data = source.read_bytes()
    try:
        source.write_bytes(data + b" ")
        require(original() != expected, "negative control")
        for name in ("candidate1", "candidate4"):
            try:
                options[name]()
            except ValueError as error:
                require(str(error) == "wrong digest", "unexpected rejection")
            else:
                raise ValueError("accepted changed input")
    finally:
        source.write_bytes(data)

    samples = {name: [] for name in options}
    try:
        for i in range(chain.capacity):
            name = list(options)[(i + i // 3) % 3]
            calls = []

            def measured():
                start = tick()
                result = options[name]()
                calls.append(tick() - start)
                return result

            rt.baseline = measured
            used, start = cpu(), tick()
            chain.run(f"swap-{i}", expected)
            elapsed, used = tick() - start, cpu() - used
            require(len(calls) == 2, "expected a check at start and at completion")
            if i >= 3:
                samples[name].append([round(t, 3) for t in (*calls, elapsed, used)])
    finally:
        rt.baseline = original
    chain.verify()
    require(original() == expected, "input drift")

    def stats(rows):
        first, last, elapsed, used = zip(*rows)
        return dict(checks_ms=summary([round(a + b, 3) for a, b in zip(first, last)]),
                    total_ms=summary(elapsed), cpu_ms=summary(used))
    return dict(files=sum(p.is_file() for p in rt.input_paths()), baseline=expected, **environment(candidate),
                rounds=rounds, launches=chain.capacity, replays=chain.capacity,
                fields=["start_ms", "finish_ms", "wall_ms", "cpu_ms"],
                summary={k: stats(v) for k, v in samples.items()}, samples=samples)


if __name__ == "__main__":
    main(compare, 18, __doc__, True)
