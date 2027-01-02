"""Execute only selected design exercises. Production steps remain a plan."""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys

import engine
from engine import HERE, PACKS, require, text
from design_views import read, load_scoped

PHASES = ("simulate", "incident", "derive")
# These are proposed observations, never results from a production deployment.
FOLLOW_UP = {
    "overflow": ("同じ量を一斉送信と分散送信で比べ、通信断も入れる",
                 "確定済みデータの消失や二重処理がなく、不達分を識別できる",
                 "送信元の発生時刻と受け手の確定記録、再送量、待ち時間"),
    "pending": ("終了時の残量を保持し、入力を止めて復旧まで観測する",
                "未処理分の行方を追跡でき、復旧時に同じ仕事を二重確定しない",
                "最古の待ち時間、滞留量、解消時刻、確定回数"),
    "late": ("版変更後に旧証拠を再送する", "旧版の遅着で確定済みの新版が変わらない", "受け手の世代・保存内容と確定回数"),
    "observer": ("", "欠測を成功に数えず、復旧に必要な記録が残る", "主監視と別系統の原記録"),
    "retry": ("復旧後に再送を集中・分散させる", "再送による二重確定がなく、未処理分を追跡できる", "同じ投入量での廃棄・滞留・確定回数"),
    "invalid": ("", "不完全な記録で確定せず、復元後に再照合できる", "正常記録、破損時の作用、復旧後の記録"),
}


def contract(pack):
    cfg = pack.get("review")
    required = {"mandatory", "scope", "goal", "questions", "changes"}
    require(isinstance(cfg, dict) and cfg.keys() - {"retry", "prior", "requireExamples"} == required,
            "review: require mandatory, scope, goal, questions and changes")
    require(engine.named(cfg["mandatory"]) and set(cfg["mandatory"]) <= pack["labels"].keys(),
            "review: unknown mandatory condition")
    for field in ("scope", "changes"):
        require(cfg[field] == [] or engine.named(cfg[field]), "review: invalid " + field)
    g = cfg["goal"]
    require(isinstance(g, dict) and g.keys() == {"event", "schedule", "seconds", "totalMB"} and
            type(g["seconds"]) is int and g["seconds"] > 0 and
            type(g["totalMB"]) in (int, float) and 0 < g["totalMB"] <= sys.float_info.max and
            text(g["event"]) and pack["events"].get(g["event"]) == {} and
            g["schedule"] in ("direct", "paced") and
            (g["schedule"] == "direct" or "paced" in pack),
            "review: goal needs a normal event and a supported schedule")
    if "retry" in cfg:
        require(text(cfg["retry"]) and cfg["retry"] in pack["events"], "review: invalid retry event")
    if "requireExamples" in cfg:
        require(engine.named(cfg["requireExamples"]), "review: expected references to acceptance examples")
    require(isinstance(cfg["questions"], list), "review: expected questions")
    seen = set()
    for q in cfg["questions"]:
        require(isinstance(q, dict) and q.keys() == {"tag", "action", "expect", "observe"}
                and all(text(q[k]) for k in ("tag", "action", "observe"))
                and (q["expect"] == "" or text(q["expect"]))
                and q["tag"] not in seen, "review: malformed or duplicate question")
        seen.add(q["tag"])
    return cfg


def with_requirements(pack, plan):
    """Bind examples from the scoped requirement, never from actual results."""
    trial = deepcopy(pack)
    trace = []
    linked = set()
    if plan["features"]:
        for feature in load_scoped(list(plan["features"])):
            for case in feature["cases"]:
                ref = feature["id"] + "/" + case["id"]
                trace.append(ref)
                for example in case.get("examples", []):
                    if example["model"] == pack["id"]:
                        linked.add(ref)
                        trial["cases"].append(dict(label=ref + " " + example["label"],
                                                   facts=example["facts"], expect=example["expect"]))
    missing = set(pack["review"].get("requireExamples", [])) - linked
    require(not missing, f"missing acceptance examples: {sorted(missing)}")
    engine.validate(trial)
    return trial, trace


def simulate(pack, cfg):
    flows = engine.flow_rows(pack)
    chosen = pack["model"]
    if cfg["goal"]["schedule"] == "paced":
        # Carry the new schedule into fault cases too. Keep the previous strategy as control.
        chosen = {**chosen, "sources": pack["paced"]}
        alternative = {**pack, "model": chosen}
        del alternative["paced"]
        for row in engine.flow_rows(alternative):
            if row["label"] != cfg["goal"]["event"]:
                row["label"] += "・送信を分散"
                flows.append(row)
        require(len({r["label"] for r in flows}) == len(flows), "duplicate flow scenario")
    replay = engine.replay(pack)
    signals = {"late": "切替後に旧版の要求と証拠を再投入。モデルの応答は " + " → ".join(replay["states"][3:5])}
    for tag, metric in (("overflow", "dropped"), ("pending", "pending")):
        rows = [f"{r['label']} {r[metric]:g} MB" for r in flows if r[metric] > 0]
        if rows:
            signals[tag] = "、".join(rows)
    retry = None
    if "retry" in cfg:
        # This comparison requires an isolated, measurable loss and a recovery interval.
        from recovery import compare
        retry = compare(chosen, pack["events"][cfg["retry"]])
        a, b = (retry["cases"][key] for key in ("immediate", "spread"))
        if a["retried_mb"] > 0:
            signals["retry"] = (f"再送 {a['retried_mb']:g} MB。復旧後の廃棄は一斉 "
                                f"{a['post_dropped_mb']:g} MB、分散 {b['post_dropped_mb']:g} MB")
    selected = "平常・送信を分散" if cfg["goal"]["schedule"] == "paced" else cfg["goal"]["event"]
    actual = next(row for row in flows if row["label"] == selected)
    total = cfg["goal"]["totalMB"]
    seconds = cfg["goal"]["seconds"]
    match = (actual["dropped"] == actual["pending"] == 0 and chosen["seconds"] == seconds and
             actual["total"] == actual["delivered"] == total)
    goal = {"label": selected, "match": match, "seconds": seconds, "actualSeconds": chosen["seconds"],
            "totalMB": total, "expected": f"平常時に{total:g} MBを全量転送。廃棄・残量とも0 MB"}
    return {"flows": flows, "signals": signals, "goal": goal, "retry": retry, "replay": replay}


def prior_signals(pack, cfg):
    prior = cfg.get("prior")
    require(isinstance(prior, dict) and prior.keys() == {"id", "revision", "signals", "source"}
            and prior["id"] == pack["id"] and type(prior["revision"]) is int
            and prior["revision"] == pack["revision"] and text(prior["source"])
            and isinstance(prior["signals"], dict) and prior["signals"]
            and all(text(k) and text(v) for k, v in prior["signals"].items()),
            "review: incident alone needs observations from the same model and revision")
    return prior["signals"]


def focus_tests(result, cfg):
    """Convert uncertainty into a paired test proposal. Absence of reports never passes a test."""
    focus = []
    def add(tag, status, action, expect, observe):
        back = "spec" if not expect else "design" if status == "uncovered" else "observe"
        focus.append(dict(id=f"{result['id']}/v{result['revision']}/focus-{len(focus)+1:02d}",
                          tag=tag, status=status, action=action, expect=expect, observe=observe,
                          back=back, execution="pending" if expect else "undecided"))
    lookup = result["incident"]
    if lookup:
        rows = lookup["forward"] + lookup["reverse"]
    else:
        rows = [{"tag": k, "status": "open", "check": ""} for k in
                (result["simulation"] or {}).get("signals", {})]
    for row in rows:
        action, expect, observe = FOLLOW_UP.get(row["tag"], ("", "", "発生順序と受け手の原記録"))
        add(row["tag"], row["status"], action or row["check"], expect, observe)
    # Published practices suggest questions. They never provide the local oracle.
    if lookup:
        for lead in lookup.get("precedents", []):
            add(lead["id"], "precedent", lead["action"], "", lead["observe"])
    for q in cfg["questions"]:
        add(status="open", **q)
    return focus


def evaluate(result):
    actions = result["feedback"]
    def note(step, reason, action):
        actions.append(dict(step=step, reason=reason, action=action))
    mismatch = False
    plan, model, tests = result["plan"], result["simulation"], result["derived"]
    incomplete = bool(plan["design"]["gaps"])
    for key in plan["design"]["gaps"]:
        item = plan["design"]["obligations"][key]
        note(item["step"], "設計未記入 " + key, item["label"])
    if model:
        if not model["goal"]["match"]:
            mismatch = True
            note("design", "平常時の流量目標が未達", "送信方法または処理能力を再設計し、同じ総量と期間で再計測する")
        if not model["replay"]["match"]:
            mismatch = True
            note("design", "世代変更または再送の不一致", "旧版の扱いと二重確定の防止条件を見直す")
    for guard in result["guards"]:
        if not guard["match"]:
            mismatch = True
            note("design", "必須条件が一部の経路で欠落 " + guard["key"], "迂回経路でも必須条件を保つ")
    for row in result["examples"]:
        if not row["match"]:
            mismatch = True
            note("spec", "固定した期待と相違 " + row["label"], "要求と候補版のどちらに差があるか照合する")
    if tests:
        red = tests["red"]
        if tests["mismatches"]:
            mismatch = True
            note("build", "導出試験で不一致", "同じ版・入力で候補の実装を再確認する")
        if not red["detected"]:
            incomplete = True
            note("red", "意図的な欠陥を識別できない", "正常系と区別できる観測と反例を追加する")
        elif not red["examplesDetected"]:
            note("spec", "代表例では欠陥を見逃す", "反例を上流の受入例として検討 " + red["witness"])
        if tests["mode"] == "boundary":
            note("design", "組合せは境界抽出のみ", "省いた領域と影響を確認する")
    if result["probe"]["status"] == "mismatch":
        mismatch = True
        note("observe", "隔離先と判定に差", "入力・原記録・対象版を照合し実装差と要件差を切り分ける")
    if result["probe"]["status"] == "unverified" and result["requestedProbe"]:
        incomplete = True
        note("observe", "隔離先は未確認", result["probe"]["limits"])
    for q in result["focus"]:
        if q["back"] != "observe":
            note(q["back"], q["id"] + " " + ("期待未決" if not q["expect"] else "事例からの追加観点"),
                 q["action"])
    result["state"] = ("difference" if mismatch else "incomplete" if incomplete
                       else "checked" if result["executed"] else "plan-only")


def run(pack, *, risks=(), probes=False):
    engine.validate(pack)
    plan = engine.planning(pack, risks)
    steps = [k for group in plan["groups"] for k in group if k in PHASES]
    result = {k: pack[k] for k in ("id", "revision", "title", "limit")}
    result.update(plan=plan, executed=[], simulation=None, incident=None, derived=None,
                  focus=[], feedback=[], examples=[], guards=[], trace=[], changes=[],
                  probe={"status": "unverified", "limits": "隔離試験は未実施です。", "observed": {}},
                  requestedProbe=probes)
    if steps:
        cfg = contract(pack)
        trial, result["trace"] = with_requirements(pack, plan)
        result["changes"] = cfg["changes"]
        for step in steps:
            if step == "simulate":
                result["simulation"] = simulate(trial, cfg)
            elif step == "incident":
                from incident_lookup import lookup
                sim = result["simulation"]
                signals = sim["signals"] if sim else prior_signals(trial, cfg)
                result["incident"] = lookup(list(signals), cfg["scope"])
                if "precedents" in plan:
                    result["incident"]["precedents"] = plan["precedents"]
                if not sim:
                    result["incident"]["prior"] = cfg["prior"]
            elif step == "derive":
                from derived_tests import derive
                result["focus"] = focus_tests(result, cfg)
                result["derived"] = derive(trial)
                result["examples"] = engine.check_examples(trial)
            result["executed"].append(step)
        if "derive" not in steps:
            # Keep undecided requirements visible even without test generation.
            for question in cfg["questions"]:
                if not question["expect"]:
                    result["feedback"].append(dict(step="spec", reason=question["tag"] + " 期待未決",
                                                   action=question["action"]))
        if "simulate" in steps or "derive" in steps:
            # These requirements are fixed independently of the route declaration.
            evidence = engine.facts(trial, "sample", 2)
            for condition in cfg["mandatory"]:
                row = engine.decide(trial, "sample", 2, evidence, unavailable=[condition])
                result["guards"].append({"key": condition, "match": row["status"] == "hold"})
        if probes and "integrate" in plan["steps"]:
            from probes import probe
            result["probe"] = probe(trial)
        elif probes:
            result["probe"]["limits"] = "計画に結合試験がありません。"
    evaluate(result)
    return result


def collect(names=(), *, directory=PACKS, inputs=(), risks=(), probes=False, precedents=False, packs=None):
    if not names and not inputs:
        names = sorted(p.stem for p in directory.glob("*.json"))
    rows = {"items": [], "errors": {}}
    seen = set()
    for key in [*dict.fromkeys(names), *inputs]:
        try:
            pack = read(key) if isinstance(key, Path) else engine.load_cartridge(key, directory)
            engine.validate(pack)
            require(pack["id"] not in seen, "duplicate model id")
            if packs is not None:  # The definition as written, for callers that must identify it.
                packs[pack["id"]] = deepcopy(pack)
            if precedents:
                pack["plan"]["precedents"] = True
            result = run(pack, risks=risks, probes=probes)
            seen.add(pack["id"])
            rows["items"].append(result)
        except (OSError, ValueError, KeyError, TypeError, ArithmeticError, RecursionError) as exc:
            rows["errors"][str(key)] = str(exc)
    return rows


def outcome(rows):
    states = {item["state"] for item in rows["items"]}
    if "difference" in states:
        return 1
    return 2 if rows["errors"] or not states or "incomplete" in states else 0


def report_errors(rows):
    for key, err in rows["errors"].items():
        print(key + "  " + err, file=sys.stderr)


def _emit(line):
    enc = getattr(sys.stdout, "encoding", None)
    if enc and enc.lower().replace("-", "") != "utf8":
        line = line.encode(enc, errors="backslashreplace").decode(enc)
    print(line)


def summary(rows):
    non_utf8 = getattr(sys.stdout, "encoding", None) not in (None, "utf-8", "utf8")
    for item in rows["items"]:
        tests, look = item["derived"], item["incident"]
        _emit(f"{item['title']} v{item['revision']}  {item['state']}  " +
              (" → ".join(item["executed"]) or "計画のみ"))
        if look:
            _emit(f"  照会 {len(look['forward'])}観点、逆照会で未検証 {len(look['reverse'])}観点")
            for lead in look.get("precedents", []):
                _emit(f"  企業事例（未確認） {lead['id']}  {'・'.join(lead['cases'])}  {lead['boundary']}")
        if tests:
            _emit(f"  モデル一致 {tests['passed']}/{tests['total']}　欠陥検出 {tests['red']['witness']}　"
                  f"代表例で検出 {tests['red']['examplesDetected']}　重点試験案 {len(item['focus'])}件")
        for row in item["feedback"]:
            detail = ""
            if row.get("hold_reasons"):
                detail += "　理由: " + ", ".join(row["hold_reasons"])
            if row.get("conflicts"):
                detail += "　矛盾: " + json.dumps(row["conflicts"], ensure_ascii=non_utf8, sort_keys=True)
            _emit("  " + row["step"] + " ← " + row["reason"] + "　" + row["action"] + detail)
        done = [t["execution"] for t in item["focus"]]
        if "ignored" in rows and done:
            _emit("  重点試験 " + "　".join(f"{k} {done.count(k)}件" for k in sorted(set(done))))
        if item["requestedProbe"]:
            _emit("  隔離照合 " + item["probe"]["status"])
    report_errors(rows)
    if "ignored" in rows:
        for reason, count in sorted(rows["ignored"].items()):
            _emit(f"使わなかった結果 {reason} {count}件")
        _emit("この判定は選択したモデルと、渡された重点試験の結果の範囲です。製品の受入と配備は未実施です。")
    else:
        _emit("この判定は選択したモデルの範囲です。重点試験案、製品の受入、配備は未実施です。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack", action="append", default=[], help="cartridge name, repeatable")
    parser.add_argument("--input", type=Path, action="append", default=[], help="standalone cartridge JSON")
    parser.add_argument("--risk", action="append", default=[])
    parser.add_argument("--precedents", action="store_true", help="compare scoped published design leads")
    parser.add_argument("--probes", action="store_true", help="also run registered isolated integrations")
    # New names must not start like --input, --risk, --json, --html or --p*, whose abbreviations are in use.
    parser.add_argument("--target", help="version under test, for --assign or --observations")
    parser.add_argument("--key", type=Path, help="file with a secret that the caller made and keeps from the observer")
    parser.add_argument("--assign", action="store_true", help="print the focused tests without their expectation")
    parser.add_argument("--observations", type=Path, help="JSON list of observations of the focused tests")
    parser.add_argument("--json", action="store_true", help="including all derived inputs, expectations and results")
    parser.add_argument("--html", type=Path, help="create an offline report at a new path")
    args = parser.parse_args()
    if args.assign and (args.json or args.html):
        parser.error("--assign prints only assignments. Run --json or --html separately")
    focused = bool(args.assign or args.observations)
    if any((value is not None) != focused for value in (args.target, args.key)):
        parser.error("--assign and --observations need --target and --key, which have no other use")
    packs = {} if focused else None
    rows = collect(args.pack, inputs=args.input, risks=args.risk, probes=args.probes,
                   precedents=args.precedents, packs=packs)
    if focused:
        import focus_results
        try:
            key = focus_results.read_key(args.key)
            if args.assign:
                if args.observations is not None:
                    tasks = focus_results.assignments(rows["items"], args.target, packs, key,
                                                      rows=read(args.observations))
                else:
                    tasks = focus_results.assignments(rows["items"], args.target, packs, key)
                ensure_ascii = getattr(sys.stdout, "encoding", None) not in (None, "utf-8", "utf8")
                print(json.dumps(tasks, ensure_ascii=ensure_ascii, allow_nan=False))
                report_errors(rows)
                return 2 if rows["errors"] else 0
            rows["ignored"] = focus_results.settle(rows["items"], read(args.observations), args.target, packs, key)
        except (OSError, ValueError, RecursionError) as exc:
            parser.error(str(exc))
    if args.html or args.json:
        raw = json.dumps(rows, ensure_ascii=False, allow_nan=False)
    if args.html:
        template = (HERE / "cycle.template.html").read_text(encoding="utf-8")
        try:
            with args.html.open("x", encoding="utf-8") as stream:
                stream.write(template.replace("/*CYCLE_DATA*/", raw.replace("<", "\\u003c")))
        except OSError as exc:
            parser.error(str(exc))
    if args.json:
        # A legacy codec can silently substitute or alias characters even when encoding succeeds.
        if getattr(sys.stdout, "encoding", None) not in (None, "utf-8", "utf8"):
            raw = json.dumps(rows, ensure_ascii=True, allow_nan=False)
        print(raw)
    else:
        summary(rows)
    return outcome(rows)


if __name__ == "__main__":
    raise SystemExit(main())
