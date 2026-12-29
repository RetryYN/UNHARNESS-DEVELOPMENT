"""Windows Process V2 counters. Export only resource totals, never images, paths or PIDs."""
from collections import defaultdict
import ctypes as c
import os
from statistics import median
from time import perf_counter_ns as tick

INTERVAL = .30
COLUMNS = ("peak_count", "mean_cores", "private_mib_before", "private_mib_peak", "private_mib_after")
AGENTS = {"codex": "codex", "codex-code-mode-host": "codex", "claude": "claude", "agy": "ag"}
GROUPS = ("wsl", "code", "ag", "codex", "claude", "relay", "probe", "python_other", "other")


class Raw(c.Structure):
    _fields_ = [("status", c.c_uint32), ("filetime", c.c_uint32 * 2),
                ("first", c.c_int64), ("second", c.c_int64), ("count", c.c_uint32)]


class Item(c.Structure):
    _fields_ = [("name", c.c_wchar_p), ("value", Raw)]


def check(code):
    if code:
        raise OSError(f"PDH error {code & 0xffffffff:#x}")


def read(pdh, counter):
    size, count = c.c_uint32(), c.c_uint32()
    query = pdh.PdhGetRawCounterArrayW
    code = query(counter, c.byref(size), c.byref(count), None)
    if code & 0xffffffff != 0x800007D2:  # PDH_MORE_DATA
        check(code)
    buf = c.create_string_buffer(size.value)
    check(query(counter, c.byref(size), c.byref(count), buf))
    return {item.name: (item.value.first, item.value.second)
            for item in (Item * count.value).from_buffer(buf) if item.value.status in (0, 1)}


def sample(stop, *, with_io=False):
    pdh, query = c.WinDLL("pdh"), c.c_void_p()
    check(pdh.PdhOpenQueryW(None, 0, c.byref(query)))
    result, counters = [], []
    try:
        fields = ("Creating Process ID", "Elapsed Time", "Working Set - Private", "% Processor Time")
        if with_io:
            fields += ("IO Read Bytes/sec", "IO Write Bytes/sec")
        for field in fields:
            counter = c.c_void_p()
            check(pdh.PdhAddEnglishCounterW(query, "\\Process V2(*)\\" + field,
                                            0, c.byref(counter)))
            counters.append(counter)
        while not stop.is_set():
            before = tick()
            check(pdh.PdhCollectQueryData(query))
            after = tick()
            parent, birth, mem, cpu, *io = (read(pdh, item) for item in counters)
            rows = {}
            for key in parent.keys() & birth.keys() & mem.keys() & cpu.keys():
                image, _, pid = key.lower().rpartition(":")
                if not pid.isdecimal() or int(pid) == 0:
                    continue
                name = image if image in (*AGENTS, "code", "vmmemwsl", "python") else "other"
                traffic = tuple(values[key][0] if key in values else None for values in io)
                rows[int(pid)] = (name, parent[key][0], birth[key][0], mem[key][0], *cpu[key], *traffic)
            if os.getpid() not in rows:
                raise RuntimeError("Process V2 sample missing observer")
            result.append((before, after, rows))
            stop.wait(max(.001, INTERVAL - (tick()-before)/1e9))
    finally:
        check(pdh.PdhCloseQuery(query))
    return result


def group(rows, root):
    """Only count the named editor executables and their agent binaries once."""
    groups = defaultdict(dict)
    for pid, (name, parent, birth, memory, cpu, when, *traffic) in rows.items():
        ancestors = set()
        editor_child = False
        agent_chain = True
        while parent in rows and parent not in ancestors and rows[parent][2] <= birth:
            ancestors.add(parent)
            if rows[parent][0] == "code" and agent_chain:
                editor_child = True
            agent_chain = agent_chain and rows[parent][0] in AGENTS
            parent = rows[parent][1]
        if root and (pid == root or root in ancestors):
            category = "relay"
        elif pid == os.getpid():
            category = "probe"
        elif name in AGENTS and editor_child:
            category = AGENTS[name]
        else:
            category = {"code": "code", "vmmemwsl": "wsl", "python": "python_other"}.get(name, "other")
        groups[category][pid, birth] = (memory, cpu, when, *traffic)
    return groups


def usage(before, during, after):
    def footprint(row):
        return sum(x[0] for x in row.values()) / 2**20

    def level(rows, fn):
        return round(fn(footprint(row) for row in rows), 2) if rows else None

    cpu = wall = 0
    for a, b in zip(during, during[1:]):
        # Never join two instances of a reused PID or bridge a gap in observation.
        stable = a.keys() & b.keys()
        if stable:
            elapsed = median(b[p][2] - a[p][2] for p in stable)
            if elapsed > 0:
                wall += elapsed
                cpu += sum(b[p][1] - a[p][1] for p in stable)
    return [max(map(len, during), default=None), round(cpu / wall, 4) if wall else None,
            level(before, median), level(during, max), level(after, median)]


def summarize(raw, before, active, after, root):
    def subset(span):
        return [group(rows, root) for a, b, rows in raw if span[0] <= a and b <= span[1]]

    phases = [subset(span) for span in (before, active, after)]
    observed = {key for block in phases[1] for key in block["relay"]}
    later = [{(pid, row[2]) for pid, row in rows.items()}
             for a, b, rows in raw if after[0] <= a and b <= after[1]]
    report = {name: usage(*[[s[name] for s in phase] for phase in phases]) for name in GROUPS}
    idle = {name: [usage([], [s[name] for s in phases[i]], [])[1] for i in (0, 2)] for name in GROUPS}
    return dict(samples=list(map(len, phases)), by_group=report, idle_cores=idle,
                relay_left=len(observed & later[-1]) if later and observed else None)


def at_peak(raw, frames, active, root):
    """Pair the busiest memory observation with the nearest process snapshot in the same span."""
    host = [s for s in frames if active[0] <= s[0] and s[1] <= active[1]]
    points = [(a, b, data) for a, b, data in raw if active[0] <= a and b <= active[1]]
    if not host or not points:
        return None
    peak = max(host, key=lambda frame: frame[4])
    moment = peak[0] + peak[6] * 1e6
    a, b, records = min(points, key=lambda x: abs((x[0]+x[1])/2 - moment))
    grouped = group(records, root)
    return dict(used_mib=peak[4], skew_ms=round(max(abs(peak[1]-a), abs(moment-b))/1e6, 3),
                private_mib={name: round(sum(x[0] for x in grouped[name].values()) / 2**20, 2)
                             for name in GROUPS})
