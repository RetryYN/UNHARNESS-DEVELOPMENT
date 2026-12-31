"""Compose a read-only development plan. No task execution, permissions or approvals."""
import argparse
import json
import sys
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

from design_views import DESIGN, load_scoped, read, require, unique

CATALOG = DESIGN / "process.json"
BASE = {"scope", "spec", "red", "build", "test", "observe", "judge", "feedback"}

# These are views on the existing process, not additional gates or executable actions.
PART_FLOW = {
    "scope": ("要件分解", ("scope", "spec")),
    "search": ("探索", ("research",)),
    "acquire": ("固定版取得", ("research", "design")),
    "decompose": ("分解", ("design",)),
    "select": ("選別", ("spec", "design")),
    "prototype": ("隔離試作", ("red", "build")),
    "verify": ("導入前後シミュレーションと検証",
               ("simulate", "incident", "derive", "test", "integrate", "observe", "recovery")),
    "decision": ("採否記録", ("audit", "judge", "feedback")),
    "merge": ("採用差分の合流", ("judge", "feedback")),
}
COMPONENT_METHODS = {"partial", "refactor", "dependency", "external"}
RESEARCH_ROUTES = {
    "reference": ("scope", "search", "decision"),
    "behavior": ("scope", "search", "acquire", "decompose", "select", "decision"),
    "reject": ("scope", "decision"),
}
PART_ACTIONS = {
    "reference": "設計の根拠と出典を残す。コードは取り込まない",
    "behavior": "挙動・禁止事項・独自の合成例を仕様として渡す。元の実装は渡さない",
    "independent": "元コードを含まない環境で仕様から独自に実装し、由来を別担当が確認する",
    "partial": "固定版から選択した箇所と必要な依存だけを切り出し、除外範囲も記録する",
    "refactor": "原版・抽出版・改修版を同じ反例で比較し、由来と変更履歴を引き継ぐ",
    "dependency": "直接・間接依存と同梱物を照合し、版固定・更新・差し替えを試す",
    "external": "公開仕様から接続し、外部実装の非同梱と切断時の復旧を確かめる",
    "reject": "見送りの理由と再検討条件を残し、この候補の取り込みを終了する",
}


def text(value):
    return isinstance(value, str) and bool(value.strip())


def identifiers(items, label):
    require(isinstance(items, list) and all(text(v) for v in items), f"{label}: expected a list of IDs")
    require(len(items) == len(set(items)), f"{label}: duplicate ID")


def names(items, known, label):
    identifiers(items, label)
    unknown = set(items).difference(known)
    require(not unknown, f"{label}: unknown {sorted(unknown)}")
    return items


def members(groups, known, label):
    require(isinstance(groups, list) and all(isinstance(g, list) and g for g in groups),
            f"{label}: expected non-empty groups")
    return names([k for group in groups for k in group], known, label)


def waves(depends):
    """Each wave is the earliest possible start, not a barrier between unrelated tasks."""
    graph = TopologicalSorter(depends)
    try:
        graph.prepare()
    except CycleError as exc:
        raise ValueError("cycle: " + " -> ".join(exc.args[1])) from exc
    result = []
    while graph.is_active():
        ready = graph.get_ready()
        result.append(list(ready))
        graph.done(*ready)
    return result


def dependencies(steps, extra):
    require(isinstance(extra, dict) and extra.keys() <= steps.keys(), "after: unknown or inactive target")
    result = {}
    for k, row in steps.items():
        optional = [v for v in row["after"] if v in steps]
        added = names(extra.get(k, []), steps, f"after {k}")
        result[k] = list(dict.fromkeys(row["needs"] + optional + added))
    return result


def validate_catalog(catalog):
    require(isinstance(catalog, dict) and catalog.get("schema") == "unharness/process/1",
            "unknown process format")
    steps, profiles, risks = (catalog.get(k) for k in ("components", "profiles", "risks"))
    require(all(isinstance(v, dict) and v and all(text(k) for k in v) for v in (steps, profiles, risks)),
            "missing component, profile or risk definitions")
    fields = {"area", "name", "owner", "input", "output", "done"}
    for k, row in steps.items():
        require(isinstance(row, dict) and row.keys() == fields | {"needs", "after", "back"}
                and all(text(row[f]) for f in fields), f"{k}: incomplete definition")
        for relation in ("needs", "after"):
            names(row[relation], steps, f"{k} {relation}")
        back = row["back"]
        require(isinstance(back, dict) and back and all(text(c) and text(t) and t in steps
                                                       for c, t in back.items()), f"{k}: unknown return")
    waves(dependencies(steps, {}))
    for key, groups in profiles.items():
        keys = set(members(groups, steps, key))
        require(BASE <= keys, f"{key}: missing baseline {sorted(BASE - keys)}")
    for key, required in risks.items():
        names(required, steps, key)
    suggestions = catalog.get("suggest", {})
    require(isinstance(suggestions, dict) and suggestions.keys() <= steps.keys(), "unknown suggested step")
    for key, triggers in suggestions.items():
        names(triggers, risks, f"suggest {key}")


def traces(features, *, findings=None, design_dir=None):
    identifiers(features, "features")
    if not features:
        return {}
    requested = set(features)
    result = {}
    loaded = load_scoped(features) if design_dir is None else load_scoped(features, design_dir=design_dir)
    for item in loaded:
        key = item["id"]
        if findings is not None:
            findings[key] = {f if isinstance(f, str) else f["id"] for f in item["links"]["findings"]}
        result[key] = {"need": item["need"], "source": item["source"], "title": item["title"],
                       "scope": "requested" if key in requested else "dependency",
                       "depends_on": item["depends_on"],
                       "acceptance": {c["id"]: c["stage"] for c in item["cases"]}}
    return result


def part_candidates(parts, features):
    """Compare alternatives within each feature's dependency closure, without admitting any."""
    require(isinstance(parts, list), "parts: expected a list of candidates")
    result = []
    fields = {"feature", "source", "name", "ref", "basis"}
    for i, row in enumerate(parts):
        require(isinstance(row, dict) and fields <= row.keys() <= fields | {"method", "tests", "deltas"}
                and all(text(row[k]) for k in fields),
                f"parts[{i}]: expected feature, source, name, ref, basis and optional method/tests/deltas")
        feature, source = row["feature"], row["source"]
        require(feature in features, f"parts[{i}]: feature outside scope: {feature}")
        require(source in ("UT", "DEMOLEGACY", "DEMOAPP", "OSS", "native"), f"parts[{i}]: unknown source")
        require(row["basis"] == "standalone" or (source == "UT" and row["basis"] == "ut-d4"),
                f"parts[{i}]: use standalone or ut-d4 (UT only) as basis")
        scope, pending = {}, [feature]
        while pending:
            key = pending.pop()
            if key not in scope:
                scope[key] = list(features[key]["acceptance"])
                pending.extend(reversed(features[key]["depends_on"]))
        candidate = {**row, "scope": scope, "checks": {}}
        if "tests" in row or "method" in row:
            tests = names(row.get("tests", scope[feature]), scope[feature], f"parts[{i}].tests")
            require(tests, f"parts[{i}].tests: expected at least one acceptance ID")
            candidate["tests"] = list(tests)
        if "method" in row:
            method = row["method"]
            require(text(method) and method in PART_ACTIONS, f"parts[{i}]: unknown method")
            candidate["action"] = PART_ACTIONS[method]
        result.append(candidate)
        if row.get("method") in RESEARCH_ROUTES:
            continue
        checks = candidate["checks"]
        if row["basis"] == "ut-d4":
            checks["#3"] = "UT④-Dの本番受入と公開Packの出所・版を照合"
        checks.update({
            "#4": "出所・利用条件・対象版・依存先を確認",
            "#5": "機能と識別情報を隔離し、変更差分を記録",
            "#6": "旧接続を生成元と成果物の両方から切り離す",
            "#7": "独立に固定した受入条件と反例で単体・組合せを比較",
            "#8": "対象範囲で導入・更新・復旧を予行",
            "#9": "対象版と依存先の回帰・独立判定で基準版を固定。組み込み前に独立監査を照合",
        })
    return result


# Return destinations are suggestions for the affected decision only.
DELTA_ROUTES = {
    "requirement": ("要件の不足", ("spec", "derive")),
    "design": ("設計の不足", ("design", "derive")),
    "incident": ("想定外の障害", ("simulate", "incident", "derive")),
    "candidate": ("再利用候補", ("design", "research")),
    "excess": ("過剰な要件・実装", ("spec", "design")),
    "future": ("将来の拡張", ("feedback",)),
}
DELTA_HANDLING = {
    "Critical": "影響経路を即時停止し、被害を抑えて復旧",
    "High": "保証が必要な操作だけ保留し、修正・検証を続行",
    "Medium": "警告して続行し、影響と対処をまとめて報告",
    "Low": "続行し、必要時に記録",
}


def part_deltas(part, findings, plan):
    """Resolve local references. A finding is neither a question nor evidence of acceptance."""
    rows = part["deltas"]
    require(isinstance(rows, list) and rows, "deltas: expected a nonempty list")
    fields = {"at", "finding", "kind", "severity", "impact", "next"}
    result = []
    for i, row in enumerate(rows):
        label = f"{part['feature']} deltas[{i}]"
        require(isinstance(row, dict) and fields <= row.keys() <= fields | {"question"}
                and all(map(text, row.values())), f"{label}: invalid fields")
        require(row["at"] in part.get("tests", part["scope"][part["feature"]])
                and row["finding"] in findings[part["feature"]], f"{label}: unrelated test or finding")
        require(row["kind"] in DELTA_ROUTES and row["severity"] in DELTA_HANDLING,
                f"{label}: unknown kind or severity")
        if "question" in row:
            q = plan.get("questions", {}).get(row["question"])
            require(q and q["at"] == row["at"], f"{label}: missing or unrelated question")
        name, steps = DELTA_ROUTES[row["kind"]]
        result.append({**row, "name": name, "handling": DELTA_HANDLING[row["severity"]],
                       "returns": list(steps), "missing": [k for k in steps if k not in plan["steps"]]})
    return result


def part_flow(method, active):
    """Map candidate work to the project without claiming skipped steps ran."""
    route = RESEARCH_ROUTES.get(method, PART_FLOW)
    result = []
    for key in route:
        if method == "independent" and key in ("acquire", "decompose"):
            continue
        name, steps = PART_FLOW[key]
        if method in RESEARCH_ROUTES and key == "decision":
            steps = ("research", "feedback")
        if key == "select" and method not in RESEARCH_ROUTES and "simulate" in active:
            name = "選別と導入前の予測"
            steps = (*steps, "simulate", "incident", "derive")
        if key == "verify" and "simulate" not in active:
            name = "導入前後の検証（シミュレーションは計画外）"
        result.append({"id": key, "name": name, "steps": list(steps),
                       "planned": [step for step in steps if step in active]})
    return result


def arrange(groups, order, depends):
    """Keep groups together where possible. Split a group if a prerequisite comes between its parts."""
    pending = [sorted(g, key=order.index) for g in groups if g]
    done = set()
    result = []
    while pending:
        # Prefer complete groups. If the grouping introduces a cycle, emit a ready part.
        candidates = []
        for group in pending:
            ready = []
            for key in group:
                if set(depends[key]).issubset(done.union(ready)):
                    ready.append(key)
            if ready:
                candidates.append((len(ready) != len(group), order.index(ready[0]), ready, group))
        _, _, ready, group = min(candidates)
        result.append(ready)
        done.update(ready)
        group[:] = [key for key in group if key not in done]
        if not group:
            pending.remove(group)
    return result


def valid_measure(measure):
    return (isinstance(measure, dict) and measure.keys() == {"unit", "scope"}
            and all(text(v) for v in measure.values()))


def questions(plan, rows):
    """Freeze decisions and the evidence needed for each before seeing results."""
    cases = {at for f in plan["features"].values() if f["scope"] == "requested"
             for at in f["acceptance"]}
    require(isinstance(rows, dict) and rows, "questions: expected named questions")
    keys = {"at", "claim", "counter", "target", "kind", "sources", "affects"}
    for key, row in rows.items():
        require(text(key) and key != "scope_check" and isinstance(row, dict)
                and keys <= row.keys() <= keys | {"measure"}
                and ("measure" not in row or valid_measure(row["measure"]))
                and all(text(row[k]) for k in ("at", "claim", "counter", "kind"))
                and row["at"] in cases and row["kind"] in ("primary", "observation")
                and row["claim"] != row["counter"], "questions: check case, claim and counter")
        require(isinstance(row["target"], list) and len(row["target"]) == 3
                and all(map(text, row["target"])), "questions: expected product, revision and environment")
        identifiers(row["sources"], f"questions {key} sources")
        require(row["sources"], "questions: no planned sources")
        step = row["affects"]
        require(step is None or (text(step) and step in plan["steps"] and step not in ("scope", "research")),
                "questions: expected an active downstream step or null")
    return rows


def guidance(plan):
    """These prompts never select a tool, extend approval or alter a plan."""
    if plan.get("questions"):
        return "原本と反証を問いごとに照合。調査の完了・不足と次工程の候補を分けます。"
    if "research" in plan["omitted"]:
        return "省略根拠を照合。省略理由だけでは未確認。判断に関わる不足は02の再編候補です。"
    if "research" in plan["steps"] or any(p.get("method") in ("behavior", "reference")
                                            for p in plan.get("parts", [])) or "component" in plan["risks"]:
        return "判断を変える問いと反証を固定。既知の根拠を確認し、不足分は02へ。企業の事例は --precedents で照合できます。"
    return "今回の保証と前提が同じなら既存記録を使います。採否が変わる未知条件は02の再編候補です。"


def compile_plan(config, catalog=None, *, design_dir=None):
    if catalog is None:
        catalog = read(CATALOG)
    elif not isinstance(catalog, dict):
        catalog_path = Path(catalog)
        if design_dir is None and (catalog_path.parent / "features").is_dir():
            design_dir = catalog_path.parent
        catalog = read(catalog_path)
    validate_catalog(catalog)
    required = {"project", "reason", "profile", "risks"}
    require(isinstance(config, dict) and required <= config.keys()
            and config.keys() <= required | {"features", "add", "omit", "after", "groups", "design", "parts", "precedents", "questions"},
            "expected project, reason, profile, risks and optional features/add/omit/after/groups/design/parts/precedents/questions")
    require(all(text(config[k]) for k in required - {"risks"}), "missing project, reason or profile")
    steps = catalog["components"]
    profile = config["profile"]
    require(profile in catalog["profiles"], f"unknown profile {profile}")
    preset = catalog["profiles"][profile]
    risks = names(config["risks"], catalog["risks"], "risks")
    findings = {}
    features = (traces(config.get("features", []), findings=findings) if design_dir is None
                else traces(config.get("features", []), findings=findings, design_dir=design_dir))
    parts = part_candidates(config.get("parts", []), features)
    if "component" not in risks and any(p.get("method") in COMPONENT_METHODS for p in parts):
        risks = names([*risks, "component"], catalog["risks"], "risks")
    add = names(config.get("add", []), steps, "add")
    omit = config.get("omit", {})
    require(isinstance(omit, dict) and omit.keys() <= steps.keys() and all(text(v) for v in omit.values()),
            "omit: expected component IDs with reasons")
    initial = {k for g in preset for k in g}
    # Risk-based suggestions are selected by default but never supersede explicit
    # omissions. The existing baseline, risk requirements and prerequisites still apply.
    suggestions = catalog.get("suggest", {})
    suggested = {k: [r for r in risks if r in triggers] for k, triggers in suggestions.items()
                 if set(risks).intersection(triggers)}
    selected = {k: [profile] for k in steps if k in initial - omit.keys()}
    protected = BASE | set(add)
    for risk in risks:
        protected.update(catalog["risks"][risk])
    require(not protected.intersection(omit), f"cannot omit {sorted(protected.intersection(omit))}")
    invalid = omit.keys() - initial - suggested.keys()
    require(not invalid, f"not selected by {profile} or risks: {sorted(invalid)}")
    for k, triggers in suggested.items():
        if k not in omit:
            selected.setdefault(k, []).extend(f"suggest:{r}" for r in triggers)
    for k in add:
        selected.setdefault(k, []).append("add")
    for risk in risks:
        for k in catalog["risks"][risk]:
            selected.setdefault(k, []).append(risk)

    # Restore prerequisites but never silently undo an explicit omission.
    pending = list(selected)
    while pending:
        current = pending.pop()
        for parent in steps[current]["needs"]:
            require(parent not in omit, f"{current} needs omitted {parent}")
            if parent not in selected:
                selected[parent] = [f"needs:{current}"]
                pending.append(parent)

    active = {k: row for k, row in steps.items() if k in selected}
    for k, row in active.items():
        require(set(row["back"].values()) <= active.keys(), f"{k}: inactive return destination")
    depends = dependencies(active, config.get("after", {}))
    parallel = waves(depends)
    # Grouping changes presentation, never the graph or the separation of roles.
    if "groups" in config:
        grouped = set(members(config["groups"], active, "groups"))
        groups = list(config["groups"])
        # Older group declarations don't know about the additional design steps.
        # Ungrouped suggestions each get their own slot in dependency order.
        missing = initial - omit.keys() - grouped - suggestions.keys()
        require(not missing, f"groups missing {sorted(missing)}")
    else:
        groups = [[k for k in g if k in active] for g in preset]
        grouped = initial
    groups.extend([k] for k in active if k not in grouped)
    order = [k for wave in parallel for k in wave]
    groups = arrange(groups, order, depends)
    full = "release" in active or set(risks).intersection({"uncertain", "post_merge"})
    plan = {"mode": "plan-only", "project": config["project"], "reason": config["reason"],
            "profile": profile, "risks": risks, "features": features,
            "regression": "full" if full else "required", "groups": groups, "selected_by": selected,
            "omitted": omit, "depends": depends, "waves": parallel, "steps": active}
    require(type(config.get("precedents", False)) is bool, "precedents: expected a boolean")
    if config.get("precedents"):
        from precedents import leads
        plan["precedents"] = leads(features)
    if "parts" in config:
        for candidate in parts:
            if "method" in candidate:
                candidate["flow"] = part_flow(candidate["method"], active)
        plan["parts"] = parts
    if "questions" in config:
        plan["questions"] = questions(plan, config["questions"])
    for part in parts:
        if "deltas" in part:
            part["deltas"] = part_deltas(part, findings, plan)
    if "design" in config:
        from design_depth import assess
        plan["design"] = assess(plan, config["design"])
    return plan


def display(plan):
    print(f"{plan['project']}  {plan['profile']}  {len(plan['groups'])}工程 / {len(plan['steps'])}部品")
    print(plan["reason"])
    print("計画のみ。実行・承認・配備の権限は変わりません。")
    print("全回帰" if plan["regression"] == "full" else "既存の必須回帰を維持")
    print("調査の分岐  " + guidance(plan))
    for key, q in plan.get("questions", {}).items():
        print(f"  {key}  {q['at']}  {q['claim']}  反証条件  {q['counter']}  影響先  {q['affects'] or '参考'}")
        if "measure" in q:
            print(f"    単位  {q['measure']['unit']}  集計範囲  {q['measure']['scope']}")
    for k, trace in plan["features"].items():
        role = "対象" if trace["scope"] == "requested" else "依存先"
        tests = "、".join(f"{at}（{stage}）" for at, stage in trace["acceptance"].items())
        print(f"{role}  {trace['need']} → {k} {trace['title']} → {tests}")
        if trace["depends_on"]:
            print("  直接の依存先  " + "、".join(trace["depends_on"]))
    if "precedents" in plan:
        print(f"企業事例からの照合候補 {len(plan['precedents'])}件。適用・検証は未確認です。")
        for lead in plan["precedents"]:
            links = "、".join(f"{f}/{at}" for at, f in lead["cases"].items())
            print(f"  {lead['id']}  {links}  {lead['boundary']}")
            print("  操作案  " + lead["action"])
            print("  観測先  " + lead["observe"])
            print("  調査元  " + "、".join(lead["sources"]))
    for row in plan.get("parts", []):
        print(f"候補  {row['feature']}  {row['source']}  {row['name']}  {row['ref']}  {row['basis']}")
        if "method" in row:
            print(f"  {row['method']}  {row['action']}")
            print("  採否の流れ  " + " → ".join(
                stage["name"] + ("（" + "・".join(stage["planned"]) + "）" if stage["planned"]
                                 else "（計画外・既存根拠の照合か再編）") for stage in row["flow"]))
        if "tests" in row:
            print("  比較する受入例  " + "・".join(row["tests"]))
        print("  比較範囲  " + "、".join(f"{f}（{'・'.join(ats)}）" for f, ats in row["scope"].items()))
        for issue, check in row["checks"].items():
            print(f"  {issue}  {check}")
        for d in row.get("deltas", []):
            print(f"  {d['finding']}  {d['at']}  {d['severity']}  {d['name']}  {d['impact']}")
            print(f"    {d['handling']}。戻し先候補 {'・'.join(d['returns'])}。次は{d['next']}")
            if d["missing"]:
                print("    計画外 " + "・".join(d["missing"]) + "。既存根拠の照合か再編を検討")
            if "question" in d:
                print("    関連する問い " + d["question"])
    for i, group in enumerate(plan["groups"], 1):
        print(f"{i:2}  " + "・".join(plan["steps"][k]["name"] for k in group))
    print("依存順の目安。同じ行は並行候補です。")
    for wave in plan["waves"]:
        print("  " + " / ".join(wave))
    for k, reason in plan["omitted"].items():
        print(f"省略  {k}  {reason}")
    if "design" in plan:
        from design_depth import display_depth
        display_depth(plan["design"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", help="project JSON file or - for stdin")
    parser.add_argument("--risk", action="append", default=[], help="add a risk for this change")
    parser.add_argument("--feature", action="append", default=[], help="add a feature ID and its prerequisites")
    parser.add_argument("--precedents", action="store_true", help="show applicable published design leads")
    parser.add_argument("--observation", metavar="ID", help="output only the blind action for a design lead")
    parser.add_argument("--json", action="store_true", help="include contracts, dependencies and return routes")
    args = parser.parse_args()
    try:
        config = (json.load(sys.stdin, object_pairs_hook=unique) if args.project == "-"
                  else read(Path(args.project)))
        for field, additions in (("risks", args.risk), ("features", args.feature)):
            if not additions:
                continue
            require(isinstance(config, dict), "expected a project object")
            if field == "features":
                config.setdefault(field, [])
            require(isinstance(config.get(field), list), f"expected {field} list")
            for key in additions:
                if key not in config[field]:
                    config[field].append(key)
        if args.precedents or args.observation is not None:
            require(isinstance(config, dict), "expected a project object")
            config["precedents"] = True
        plan = compile_plan(config)
        if args.observation is not None:
            from design_views import observation_packet
            row = next((r for r in plan["precedents"] if r["id"] == args.observation), None)
            require(row is not None, "unknown or out-of-scope observation")
            print(json.dumps(observation_packet(row["action"]), ensure_ascii=False))
            return
    except (ValueError, OSError, RecursionError) as exc:
        parser.error(str(exc))
    if args.json:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
    else:
        display(plan)


if __name__ == "__main__":
    main()
