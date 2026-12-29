"""Host-only simulation. Give each crew just its own input.json, never this module or the key."""
from contextlib import ExitStack, contextmanager
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from measure import load

BASE = "a" * 40  # Synthetic; no real commit.
CREWS = 4


def small():
    public = dict(
        goal="compat-v1", roadmap=BASE, base=BASE, limit_s=900, recipient="acceptance",
        permissions="隔離先の作成・試験のみ。外部送信・push・合流なし",
        priority=["convert", "clock", "list", "boundary"],
        tasks={
            "convert": "旧形式 key と label を文字列のまま id と title に移し、JSON保存後に再読する",
            "clock": "入力の瞬間を日本時間のISO形式で秒まで表示し、時差を付ける",
            "list": "一覧の件数を十進文字列で表示する",
            "boundary": "次の読込処理で識別子の境界を試す。正常な読込と欠陥のある読込を区別する",
        },
        sample=dict(convert=dict(key="42", label="依頼"), clock="2026-12-28T00:00:00Z", list=["a"]),
    )
    private = dict(
        groups=dict(main=["convert"], light=["clock", "list"], preparation=["boundary"]),
        hidden=dict(convert=dict(key="007", label="再開"), clock="2026-12-28T16:30:00Z", list=[]),
        defect="reader: numeric coercion of id",
        expected=dict(convert=[dict(id="42", title="依頼"), dict(id="007", title="再開")],
                      clock=["2026-12-28T09:00:00+09:00", "2026-12-29T01:30:00+09:00"],
                      list=["1", "0"], boundary=dict(normal=True, defective=False)),
    )
    return public, private


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode("utf-8")


@contextmanager
def prepare(case=small):
    """One private scoring directory and CREWS independent, disposable input directories."""
    public, private = case()
    with ExitStack() as stack:
        def folder():
            return Path(stack.enter_context(TemporaryDirectory()))

        host = folder()
        key = host / "key.json"
        key.write_bytes(encode(dict(private, goal=public["goal"], base=public["base"], limit_s=public["limit_s"])))
        # Sorted by random directory name: a list position does not reveal creation order.
        inputs = sorted(folder() / "input.json" for _ in range(CREWS))
        for path in inputs:
            path.write_bytes(encode(public))
        yield inputs, key


def submissions(data, trial, observations):
    """Check complete snapshots before applying any time window."""
    units = {unit: {} for unit in data["expected"]}
    scope = dict(trial=trial, goal=data["goal"], base=data["base"])
    issues = []
    for number, row in enumerate(observations, 1):
        if not isinstance(row, dict):
            issues.append(dict(row=number, unit=None, reason="not an object"))
            continue
        if any(isinstance(row.get(k), str) and row[k].strip() and row[k] != value for k, value in scope.items()):
            continue  # A different trial, goal or base.
        unit = row.get("unit")
        if not isinstance(unit, str) or unit not in units:
            issues.append(dict(row=number, unit=None, reason="unknown or missing unit"))
            continue
        missing = [k for k in scope if row.get(k) != scope[k]]
        if missing:
            reason = "missing or invalid " + ", ".join(missing)
        elif any(type(row.get(k)) is not int or row[k] < 0 for k in ("revision", "submitted_s")):
            reason = "invalid submission"
        else:
            try:
                snapshot = encode(row)
            except (TypeError, ValueError, RecursionError):
                reason = "invalid JSON"
            else:
                if units[unit].setdefault(row["revision"], snapshot) == snapshot:
                    continue
                reason = "conflicting revision"
        issues.append(dict(row=number, unit=unit, reason=reason))
    for issue in issues:
        if issue["unit"] is not None:
            units[issue["unit"]].clear()
    return units, issues


def score(key, trial, observations, transition_s=None):
    """Use one trial's trusted host observations, including incomplete submissions.

    revision is the host's increasing submission number per unit. An observation describes
    a complete snapshot for that revision. Timings are seconds from the request.
    """
    data = load(key)
    if not isinstance(trial, str) or not trial.strip():
        raise ValueError("missing trial")
    limit = data["limit_s"]
    if transition_s is not None and (type(transition_s) is not int or not 0 <= transition_s <= limit):
        raise ValueError("invalid transition")
    records, issues = submissions(data, trial, observations)
    results = {"issues": issues} if issues else {}
    for group, units in data["groups"].items():
        cutoff = transition_s if group == "preparation" else limit
        if cutoff is None:
            results[group] = None
            continue
        accepted = []
        for unit in units:
            rows = (json.loads(snapshot) for snapshot in records[unit].values())
            row = max((r for r in rows if r["submitted_s"] <= cutoff), key=lambda r: r["revision"], default=None)
            if row is None:
                continue
            at = row.get("received_s")
            if (type(at) is int and row["submitted_s"] <= at <= cutoff
                    and isinstance(row.get("target"), str) and row["target"].strip()
                    and row["target"] == row.get("verified_target")
                    and row.get("checks") is True and row.get("independent") is True
                    and encode(row.get("observed")) == encode(data["expected"][unit])):
                accepted.append(unit)
        results[group] = dict(accepted=accepted, unfinished=[u for u in units if u not in accepted])
    return results
