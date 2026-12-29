"""3周の枠消費の予測を固定し、後の表示の読みと照合する（担当へは送らない。Claude の残量は読めない）。
値は消費ポイント。roundN は直前の読み（round1 は start）から、total は start から end まで。null は固定前に埋め、
不明は "不明"、出せない予測は "欠測"。time は allowance.py の forecast の比例式（消費×予測区間÷経過時間）。
倍率の欄は rate_periods.Condition の列（時刻はミリ秒、終了未定は "open"）。無しは []、不明は "不明"。
"""
import argparse, asyncio, hashlib, json, math, re, sys
from dataclasses import fields
from datetime import datetime, timezone
from pathlib import Path

from rate_periods import Condition

SCOPES = dict(round1="start round1", round2="round1 round2", round3="round2 round3", total="start end")
METHODS = ("time", "count", "stages")  # 時間比例・検収件数比例・残りの工程
CASE = "id parent retry_key attempt tasks"
INPUTS = ("repo_sha roadmap_version crew_and_models planned_reviews done_and_open dependencies unreflected "
          "other_use rate_multiplier_and_expiry usage_record_until method_versions_and_basis")
when = datetime.fromisoformat  # 時差のない時刻は固定時刻との比較で失敗する


def form(windows=("codex/primary", "ag0/weekly", "ag0/5h", "ag1/weekly", "ag1/5h")):  # ag の番号は応答の順
    scope = dict(deadline=None, windows={w: dict.fromkeys(METHODS, [None] * 3) for w in windows})
    inputs = dict.fromkeys(INPUTS.split())
    inputs["rate_multiplier_and_expiry"] = [dict.fromkeys(f.name for f in fields(Condition))]
    return dict(case=dict.fromkeys(CASE.split()), inputs=inputs,
                forecasts=dict.fromkeys(SCOPES, scope), predicted_at=None,
                contracts=dict.fromkeys(windows, dict.fromkeys("provider pool kind period_start next_reset".split())),
                tolerance_pt=None, criterion="誤差が許容以内なら当たり。幅の内外は別に数え、欠測と比較不能は母数に残す")


def digest(body):
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def seal(folder, now=None):
    record = json.loads((folder / "forecast.json").read_text(encoding="utf-8"))
    now = now or datetime.now(timezone.utc).isoformat()
    bare = re.sub(r'"(\\.|[^"\\])*"', "", json.dumps(record))  # 文字列の中の null は数えない
    if "null" in bare or set(record["forecasts"]) != set(SCOPES):
        raise ValueError("未記入の項目、または区間の不足")
    rates = record["inputs"].get("rate_multiplier_and_expiry")
    for rate in rates if isinstance(rates, list) else ():  # 文章で書いた既存の記録はそのまま通す
        if Condition(**rate).known_at > when(record["predicted_at"]).timestamp() * 1000:
            raise ValueError("予測時点より後に把握した条件がある")
    tolerance = record["tolerance_pt"]
    if not (number(tolerance) and tolerance >= 0):
        raise ValueError("許容誤差は0以上の数")
    ends = [when(record["forecasts"][name]["deadline"]) for name in SCOPES]  # 区間は順に進み、total は最後
    if ends != sorted(ends):
        raise ValueError("区間どうしの期限の順序が不正")
    for scope in record["forecasts"].values():
        if not when(record["predicted_at"]) <= when(now) < when(scope["deadline"]):
            raise ValueError("予測時点・固定時刻・期限の順序が不正")
        for value in (row[m] for row in scope["windows"].values() for m in METHODS):
            if value != "欠測" and not (isinstance(value, list) and len(value) == 3 and all(map(number, value))
                                       and value[1] <= value[0] <= value[2]):
                raise ValueError('予測は [値, 下限, 上限] か "欠測"')
    body = dict(record=record, fixed_at=now)
    with open(folder / "sealed.json", "x", encoding="utf-8") as out:  # 上書きしない
        json.dump(dict(body, sha256=digest(body)), out, ensure_ascii=False, indent=1)
    return digest(body)


def observe(folder, point, binaries, note=""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "independent"))
    from subscription_probe import probe  # 既存の読取り専用の診断。失敗した読みも追記する

    async def read():
        return {k: await probe(k, p) for k, p in binaries.items()}
    windows = {}
    for provider, got in asyncio.run(read()).items():
        for i, group in enumerate(got.get("groups", [got])):
            name = provider if provider == "codex" else f"{provider}{i}"
            windows |= {f"{name}/{r['id']}": [r["remaining_bp"], r["reset_ms"]] for r in group.get("windows", [])}
    line = dict(point=point, at=datetime.now(timezone.utc).isoformat(), windows=windows, note=note)
    with open(folder / "observations.jsonl", "a", encoding="utf-8") as out:
        out.write(json.dumps(line, ensure_ascii=False) + "\n")
    return sorted(windows)


def used(before, after):  # (読み, 時刻) 2組の消費ポイント。欠測や回復をまたぐ読みは None（比較不能）
    if not before or not after or after[0][0] > before[0][0] or when(after[1]) < when(before[1]):
        return None
    reset, later = before[0][1], after[0][1]
    crossed = reset and (not later or abs(later - reset) > 60_000 or when(after[1]).timestamp() * 1000 >= reset)
    return None if crossed else (before[0][0] - after[0][0]) / 100


def check(folder):
    sealed = json.loads((folder / "sealed.json").read_text(encoding="utf-8"))
    record, path = sealed["record"], folder / "observations.jsonl"
    if digest(dict(record=record, fixed_at=sealed["fixed_at"])) != sealed["sha256"]:
        raise ValueError("固定後に予測が変わっている")
    seen, rows = {}, []  # 区切りと枠ごとに、最初に取れた読みを使う
    for line in map(json.loads, path.read_text(encoding="utf-8").splitlines() if path.exists() else []):
        if line["point"] != "start" and when(line["at"]) <= when(sealed["fixed_at"]):
            raise ValueError("固定より前の観測がある")
        for key, value in line["windows"].items():
            seen.setdefault((line["point"], key), (value, line["at"]))
    for scope, (first, last) in ((name, span.split()) for name, span in SCOPES.items()):
        for key, row in record["forecasts"][scope]["windows"].items():
            actual = used(a := seen.get((first, key)), b := seen.get((last, key)))
            known = {m: row[m] for m in METHODS if actual is not None and row[m] != "欠測"}
            error = {m: round(actual - v[0], 2) for m, v in known.items()}
            rows.append(dict(scope=scope, window=key, actual=actual, error=error,
                             hit={m: abs(e) <= record["tolerance_pt"] for m, e in error.items()},
                             covered={m: v[1] <= actual <= v[2] for m, v in known.items()},
                             reset_known=bool(a and a[0][1]),
                             late=bool(b) and when(b[1]) > when(record["forecasts"][scope]["deadline"])))
    return dict(sha256=sealed["sha256"], rows=rows)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("command", choices=("form", "seal", "observe", "check"))
    cli.add_argument("folder", type=Path)
    cli.add_argument("point", nargs="?", choices=("start", "round1", "round2", "round3", "end"))
    cli.add_argument("--codex", type=Path)
    cli.add_argument("--ag", type=Path)
    cli.add_argument("--note", default="", help="回復・倍率・担当の変更、検収の到達点など")
    a = cli.parse_args()
    if a.command == "form":
        a.folder.mkdir(parents=True, exist_ok=True)
        with open(a.folder / "forecast.json", "x", encoding="utf-8") as new:
            json.dump(form(), new, ensure_ascii=False, indent=1)
    elif a.command != "observe":
        print(json.dumps(seal(a.folder) if a.command == "seal" else check(a.folder), ensure_ascii=False, indent=1))
    elif a.point and (binaries := {k: v for k, v in (("codex", a.codex), ("ag", a.ag)) if v}):
        print("取得した枠:", ", ".join(observe(a.folder, a.point, binaries, a.note)) or "なし")
    else:
        cli.error("observe には区切りと --codex / --ag が要る")
