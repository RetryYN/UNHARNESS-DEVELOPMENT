"""Turn the job records that `measure.py` reads into `judge` input. Prints counts only; writes and sends nothing."""
from collections import Counter
import json
from pathlib import Path
import sys

from replay import CONDITIONS, KEY, NEEDS, replay
from measure import sec  # `replay` puts its directory on the path.

BLANK = (None, "", "不明")  # "不明" written in a record is a missing value, not a value.


def convert(records, events, assume=False):
    """Rows and missing fields. `assume` is a what-if: one key for all jobs, a complete period, lead runs as patrols."""
    base, lead = records["window"]["begin"], records["lead"]
    minute = lambda at: (sec(at) - sec(base)) / 60
    rows, missing = [], Counter()
    for number, event in enumerate(events, 1):
        if event["event"] in ("begin", "end"):
            continue
        row = dict(id=f"line-{number}", at=minute(event["at"]), kind=event["event"],
                   request=event.get("job", event.get("request")))
        row |= {k: v for k, v in event.items() if k not in ("at", "event", "job", "request") and v not in BLANK}
        missing.update((row["kind"], k) for k in (*KEY, *NEEDS.get(row["kind"], ())) if row.get(k) in BLANK)
        rows.append(row)
    if assume:
        rows = [dict(goal="?", version="?", generation=1) | r for r in rows]
        rows += [dict(id=f"run-{n}", at=minute(run[0]), kind="patrol")
                 for n, run in enumerate(records["runs"][lead]) if sec(run[0]) >= sec(base)]
    # Only a closed begin-end pair certifies that every job was recorded.
    if assume or {"begin", "end"} <= {e["event"] for e in events}:
        runs = {("進行" if name == lead else name): value for name, value in records["runs"].items()}
        rows.append(dict(id="begin", at=0, kind="begin", base=base, runs=runs,
                         workers=[name for name in records["runs"] if name != lead]))
    return rows, missing


def summary(rows, end):
    jobs = {r["request"] for r in rows if r.get("request")}
    out = {}
    for condition in CONDITIONS:
        notices = replay(rows, condition, end)
        out[condition] = dict(Counter(f["status"] for f in notices),
                              通知なし=len(jobs - {f["key"][1] for f in notices}),
                              最初の通知分=min((f["at"] for f in notices), default=None))
    return out


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    records = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8-sig"))
    events = [json.loads(s) for s in Path(sys.argv[2]).read_text(encoding="utf-8-sig").splitlines() if s.strip()]
    rows, missing = convert(records, events, "--assume" in sys.argv)
    window = records["window"]
    print(json.dumps(dict(
        行=dict(Counter(r["kind"] for r in rows)), 欠け={f"{kind}.{name}": n for (kind, name), n in missing.items()},
        結果=summary(rows, int((sec(window["end"]) - sec(window["begin"])) // 60))), ensure_ascii=False, indent=1))
