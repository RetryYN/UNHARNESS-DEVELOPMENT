"""Replay one acceptance condition against two simulated implementations."""
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
L3 = HERE.parents[1] / "docs/vmodel/L3-functional-requirements.md"


def contract():
    # Snapshot the canonical expectation once, before any observation.
    row, = [r for r in L3.read_text(encoding="utf-8").splitlines() if r.startswith("| AT-09 |")]
    _, _, measures, values = [c.strip() for c in row.strip("|").split("|")]
    names = measures.split("、")
    expected = values.split("、")
    if names != ["受付件数", "同じIDの返却", "競合の応答", "元入力の維持"] or len(expected) != 4:
        raise ValueError("AT-09 mapping changed; review the reader")
    return dict(zip(names, expected))


def compare(fixed, expected, observed):
    if any(observed.get(k) != v for k, v in fixed.items()):
        return "比較不能", []
    if any(observed.get(key) is None for key in ("before", "after", "retry", "changed")):
        return "観測不足", []
    before, after = observed["before"], observed["after"]
    facts = {
        "受付件数": f"{len(after)}件",
        "同じIDの返却": "あり" if len(before) == 1 and observed["retry"][1] == before[0][0] else "なし",
        "競合の応答": "あり" if observed["changed"][0] == 409 else "なし",
        "元入力の維持": "あり" if before == after and len(before) == 1
                       and before[0][1] == fixed["input"][1] else "なし",
    }
    diff = [key for key, value in expected.items() if facts[key] != value]
    return ("実装差" if diff else "一致"), diff


def replay():
    expected = contract()
    cases = [("keep", "正常", "一致"), ("replace", "別入力で上書き", "実装差"),
             ("keep", "採取欠落", "観測不足"), ("keep", "入力違い", "比較不能")]
    with TemporaryDirectory() as temp:
        for i, (mode, label, wanted) in enumerate(cases, 1):
            action = {"trial": i, "input": ["K", "A", "B"], "mode": mode}
            fixed = dict(action, sqlite=sqlite3.sqlite_version)
            if label == "入力違い":
                action["input"] = ["K", "A", "C"]
            # Separate process receives no design, labels, verdicts or expected values.
            raw = subprocess.check_output([sys.executable, "-I", str(HERE / "observe.py")],
                                          input=json.dumps(action).encode(), cwd=temp)
            record = json.loads(raw)
            if label == "採取欠落":
                del record["after"]
            snapshot = json.dumps(record, sort_keys=True).encode()
            digest = hashlib.sha256(snapshot).hexdigest()
            verdict, differences = compare(fixed, expected, json.loads(snapshot))
            print(i, label, verdict, "、".join(differences) or "—", digest[:12])
            if verdict != wanted or (mode == "replace" and differences != ["競合の応答", "元入力の維持"]):
                raise SystemExit("Unexpected fixture result")
    print("AT-09 部分予行のみ。製品の合否は未判定です。")


if __name__ == "__main__":
    replay()
