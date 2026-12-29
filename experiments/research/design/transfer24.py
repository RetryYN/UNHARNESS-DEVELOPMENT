"""Transfer a synthetic duration forecast to a different workflow layout."""
from datetime import datetime
from statistics import median

CUT = {"shard": "2000-01-10T00:00:00Z", "biome": "2000-01-15T00:00:00Z"}
OLD = "pipeline-full"
FULL = "full-regression-"
END = "pipeline"
LINT = "lint"
INSTALL = "install"
TEST = "test"


def read(path):
    """Construct a reproducible pre/post panel without loading any project data."""
    if path == "design":
        return {"shard": {"width": 3, "repeat": 3, "slowest": 1.5}}
    if path == "forecast.json":
        return {"shard": {"n": 3, "total": [45, 13.5]},
                "biome": {"n": 3, "total": [45, 0], "lint": [38, 30]}}
    if path not in ("before.json", "after.json", "index.json"):
        raise ValueError("unknown panel")
    data = {}
    for case, cut in CUT.items():
        rows = data[case] = []
        for phase in (0, 1):
            for i in range(3):
                rid = phase * 3 + i
                t = int(clock(cut)) + (rid - 3) * 100
                if path == "index.json":
                    from datetime import timezone
                    rows.append(dict(id=rid, config=phase, time=datetime.fromtimestamp(t, timezone.utc).isoformat()))
                    continue
                if phase != int(path == "after.json"):
                    continue
                def job(stop, steps=None):
                    return [t, t + 1, t + stop, steps or {}]
                end = 32 if phase and case == "shard" else 45
                jobs = {END: job(end), FULL + "preflight": job(8, {INSTALL: [t+1,t+5]})}
                if case == "shard" and not phase:
                    jobs[OLD] = job(43, {TEST: [t+8, t+38]})
                else:
                    units = ["bulk-1", "bulk-2", "stateful"]
                    if case == "biome":
                        units.append("bulk-3")
                        key = FULL + ("preflight" if phase else "finalize")
                        jobs.setdefault(key, job(42))[3][LINT] = [t+5,t+8] if phase else [t+35,t+38]
                    for k, unit in enumerate(units):
                        step = f"execute {unit} and seal receipt"
                        jobs[FULL+unit] = job(24+k, {step: [t+8,t+23+k]})
                rows.append(dict(id=rid, jobs=jobs))
    return data


def check(test):
    if not test:
        raise ValueError("unexpected synthetic run, version, or clock")


def clock(time):
    return datetime.fromisoformat(time.replace("Z", "+00:00")).timestamp()


def sample(case, version, records):
    index = read("index.json")[case]
    check(len(set(x["id"] for x in index)) == len(index))
    expected = [x for x in index if x["config"] == version]
    check([x["id"] for x in expected] == [r["id"] for r in records])
    for x, row in zip(expected, records):
        cut = clock(CUT[case])
        check((clock(x["time"]) >= cut) == bool(version))
        if row.get("exclude"):
            continue
        jobs = row["jobs"]
        for created, started, finished, steps in jobs.values():
            check(created <= started <= finished <= jobs[END][2])
            check((finished < cut) if not version else created >= cut)
            for a, b in steps.values():
                check(started <= a <= b <= finished)
        yield jobs


def duration(step):
    return step[1] - step[0]


def values(jobs, case, version):
    origin = min(j[0] for j in jobs.values())
    full = jobs[END][2] - origin
    if case == "shard":
        return {"total": full}
    target = FULL + ("preflight" if version else "finalize")
    return {"total": full, "lint": jobs[target][3][LINT][1] - origin}


def forecast():
    c = read("design")["shard"]
    check(c["width"] == 3)
    out = {}
    for case, rows in read("before.json").items():
        base, gain, lint, lint_gain = [], [], [], []
        for j in sample(case, 0, rows):
            v = values(j, case, 0)
            base.append(v["total"])
            if case == "shard":
                full = j[OLD]
                t = duration(full[3][TEST])
                check(t > c["repeat"])
                saved = (t - c["repeat"]) * (1 - c["slowest"] / c["width"])
                other = max(row[2] for name, row in j.items() if name not in (END, OLD))
                gain.append(max(other, full[2]) - max(other, full[2] - saved))
            else:
                step = j[FULL + "finalize"][3][LINT]
                installed = j[FULL + "preflight"][3][INSTALL][1]
                lint.append(v["lint"])
                lint_gain.append(step[1] - installed - duration(step))
                gain.append(0)
        check(len(base) >= 3)
        out[case] = {"n": len(base), "total": [median(base), round(median(gain), 6)]}
        if lint:
            out[case]["lint"] = [median(lint), median(lint_gain)]
    return out
