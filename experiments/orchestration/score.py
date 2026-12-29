"""固定した予測を、変更の前後と全期間で採点する。初回と改訂版は別のフォルダに固定し、上書きしない。
freeze は観測前に「起点の倍率を固定」「当時知っていた変更を反映」と、枯渇時刻・検収到達点・交代費の予測を固定する。
extra = dict(windows={枠: dict(source, contract, pool, kind, metric)}, uses={区間: {枠: [Use の欄]}},
             exhaust={枠: {方式: ms か "なし" か "欠測"}}, reach={枠: {方式: 件}}, handover={枠: {方式: pt}})
"""
from dataclasses import replace
from datetime import datetime, timezone
import json
from types import SimpleNamespace

import forecast as f
from rate_periods import OPEN, Condition, Use, charge, latest, rules_for

RATES = "rate_multiplier_and_expiry"
LIMIT = "上限の変更は検知していない（申告された分だけを比較不能にする）"


def ms(at):
    return int(f.when(at).timestamp() * 1000)


def load(path):
    saved = json.loads(path.read_text(encoding="utf-8"))
    if f.digest(dict(record=saved["record"], fixed_at=saved["fixed_at"])) != saved["sha256"]:
        raise ValueError("固定後に予測が変わっている")
    return saved


def freeze(folder, extra, now=None):
    sealed = load(folder / "sealed.json")
    record, now = sealed["record"], now or datetime.now(timezone.utc).isoformat()
    origin, rates, values = ms(record["predicted_at"]), record["inputs"][RATES], {}
    for scope, windows in extra["uses"].items():
        end = ms(record["forecasts"][scope]["deadline"])
        if not ms(now) < end:
            raise ValueError("期限の後は固定できない")
        for key, uses in windows.items():
            row = values.setdefault(scope, {})[key] = dict(fixed="欠測", known="欠測")
            if not isinstance(rates, list):
                continue  # 文章で書いた条件は計算せず、欠測にする
            window = SimpleNamespace(**extra["windows"][key], start=origin, end=end)
            known = latest([Condition(**r) for r in rates], origin)
            at_origin = [replace(c, start=0, end=OPEN) for c in known
                         if c.start <= origin and (c.end == OPEN or origin < c.end)]
            for method, conditions in (("fixed", at_origin), ("known", known)):
                got = charge(window, [Use(**u) for u in uses], conditions, origin)
                low, high = float(got.low), float(got.high)
                # 幅の中の一点は作らない
                row[method] = "保留" if got.held else [low if low == high else None, low, high]
    body = dict(record=dict(extra, forecast=sealed["sha256"], values=values), fixed_at=now)
    with open(folder / "contrasts.json", "x", encoding="utf-8") as out:
        json.dump(dict(body, sha256=f.digest(body)), out, ensure_ascii=False, indent=1)


def change_kind(window, uses, recorded, later, origin, end):
    """(変更の分類, 期間内の切替時刻)。uses はこの枠の計画の利用。later は予測の後に把握した条件で、期限後の訂正も含む。"""
    ns = SimpleNamespace(**window)
    uses = [u for u in uses if u.at < end and (u.at + 1 if u.until is None else u.until) > origin]
    if not uses:
        return "条件不明", []  # どの条件が掛かるか分からないものは推測しない

    def profile(conditions, as_of):
        rows, edges = [], set()  # 同じ内容の別 id は併用になるので、行は条件ごとに残す
        for c in latest(conditions, as_of):
            if c.start >= end or not (c.end == OPEN or (c.end > origin and c.end > c.start)):
                continue
            hit = {(u.model, u.route) for u in uses if rules_for(ns, u, [c])}  # 計上と同じ規則
            rows += [(*pair, max(c.start, origin), end if c.end == OPEN else min(c.end, end), c.multiplier)
                     for pair in hit]
            edges |= {t for t in (c.start, c.end) if hit and t != OPEN and origin < t < end}
        return sorted(rows), sorted(edges)
    before, after = profile(recorded, origin), profile(recorded + later, float("inf"))
    kind = "予測後の変更" if before[0] != after[0] else "予定どおりの変更" if after[1] else "変更なし"
    return kind, after[1]


def score(folder, version, later=(), outcome=None, cap_changes=None):
    """1件の固定を採点した行。actual が None の行は欠測として残す。outcome = dict(reach={枠: 件}, handover={枠: pt})
    cap_changes = {(契約, 枠): [(上限が変わった ms, 根拠)]}。区間内に変更がある消費と枯渇は比較不能。
    """
    checked, sealed, extra = f.check(folder), load(folder / "sealed.json"), load(folder / "contrasts.json")
    record, fixed, outcome = sealed["record"], extra["record"], outcome or {}
    if fixed["forecast"] != sealed["sha256"]:
        raise ValueError("別の予測の対照")
    path, seen = folder / "observations.jsonl", {}
    lines = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
    for line in lines:
        if line["point"] != "start" and ms(line["at"]) <= ms(extra["fixed_at"]):
            raise ValueError("対照の固定より前の観測がある")
        for key, value in line["windows"].items():
            seen.setdefault((line["point"], key), (value, line["at"]))
    origin, rates, rows = ms(record["predicted_at"]), record["inputs"][RATES], []
    cap_changes, names = cap_changes or {}, {(w["contract"], k) for k, w in fixed["windows"].items()}
    if not set(cap_changes) <= names or not all(basis for changes in cap_changes.values() for _, basis in changes):
        raise ValueError("上限変更の申告に、無い契約・枠か、根拠の無いものがある")
    recorded = [Condition(**r) for r in rates] if isinstance(rates, list) else None
    for base in checked["rows"]:
        scope, key = base["scope"], base["window"]
        window, deadline = fixed["windows"][key], ms(record["forecasts"][scope]["deadline"])
        planned = [Use(**u) for by_window in fixed["uses"].values() for u in by_window.get(key, [])]  # 区間を問わず計画の利用
        kind, edges = ("条件不明", []) if recorded is None else \
            change_kind(window, planned, recorded, list(later), origin, deadline)
        first, last = (seen.get((p, key)) for p in f.SCOPES[scope].split())
        phase = "全期間" if scope == "total" else "区切り" if not edges or not first or not last else \
            "前" if ms(last[1]) <= edges[0] else "後" if ms(first[1]) >= edges[-1] else "跨ぎ"
        common = dict(version=version, change=kind, window=key, metric=window["metric"], scope=scope, phase=phase)

        crossed = () if not first or not last else tuple(  # 変更の時刻ちょうどの読みは新しい上限
            basis for t, basis in cap_changes.get((window["contract"], key), ()) if ms(first[1]) < t <= ms(last[1]))

        def add(measure, method, predicted, actual):
            incomparable = bool(crossed) and measure in ("used", "exhaust")
            actual = None if incomparable else actual
            point, low, high = predicted if isinstance(predicted, list) else (predicted, None, None)
            number = isinstance(point, (int, float)) and isinstance(actual, (int, float))
            missing = not incomparable and (actual is None or predicted in ("欠測", "保留"))
            rows.append(dict(
                common, measure=measure, method=method, predicted=predicted, actual=actual, missing=missing,
                held=predicted == "保留", error=round(actual - point, 2) if number else None,
                covered=None if actual is None or missing or low is None else low <= actual <= high,
                width=None if actual is None or missing or low is None else high - low,
                incomparable=incomparable, cap_change=crossed if incomparable else (), limit=LIMIT,
                miss=measure == "exhaust" and actual is not None and not missing and point == "なし" and actual != "なし",
                false_alarm=measure == "exhaust" and actual is not None and not missing and point != "なし" and actual == "なし"))

        sealed_row = record["forecasts"][scope]["windows"][key]
        contrast = fixed["values"].get(scope, {}).get(key, {})
        for method in ("time", "count", "fixed", "known"):
            add("used", method, (contrast if method in ("fixed", "known") else sealed_row).get(method, "欠測"), base["actual"])
        if scope != "total":
            continue
        zero = min((ms(x["at"]) for x in lines if x["point"] != "start" and x["windows"].get(key, [1])[0] == 0), default=None)
        ran_out = zero if zero is not None and zero <= deadline else \
            "なし" if zero is None and base["actual"] is not None and ms(last[1]) >= deadline else None
        for method, predicted in fixed["exhaust"].get(key, {}).items():
            add("exhaust", method, predicted, ran_out)  # 誤差はミリ秒。実績は 0 を最初に読んだ時刻
        for measure in ("reach", "handover"):
            for method, predicted in fixed[measure].get(key, {}).items():
                add(measure, method, predicted, outcome.get(measure, {}).get(key))
    return rows


def summarize(rows):
    """版・変更の分類・前後・枠・指標・方式ごと。総数・欠測・比較不能を示し、後の2つは誤差の母数に入れない。"""
    groups = {}
    for r in rows:
        key = tuple(r[k] for k in ("measure", "version", "change", "phase", "window", "metric", "method"))
        groups.setdefault(key, []).append(r)
    out = {}
    for key, group in groups.items():
        errors = [abs(r["error"]) for r in group if r["error"] is not None]
        ranged = [r for r in group if r["covered"] is not None]
        out[key] = dict(
            total=len(group), missing=sum(r["missing"] for r in group), held=sum(r["held"] for r in group),
            incomparable=sum(r["incomparable"] for r in group), limit=LIMIT,
            errors=len(errors), mean_abs_error=sum(errors) / len(errors) if errors else None,
            ranged=len(ranged), covered=sum(r["covered"] for r in ranged),
            mean_width=sum(r["width"] for r in ranged) / len(ranged) if ranged else None,
            misses=sum(r["miss"] for r in group), false_alarms=sum(r["false_alarm"] for r in group))
    return out
