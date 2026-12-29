"""Opt-in design scope for a composed plan. Declarations never count as observations."""
from design_views import require


# Each decision has a home in pyramid 1. The downstream work and risks that
# call for it are evaluated *after* grouping, omission and prerequisite expansion.
# key: (decision, home, triggers in the plan, extra risk triggers)
DECISIONS = {
    "purpose": ("対象、版、変更する範囲と守る範囲", "scope", ["scope"], []),
    "rollback": ("戻し方、戻せない場合の代償手段", "scope", ["scope"], []),
    "alternatives": ("現状維持との比較、選択理由と覆す条件", "research", ["research"], []),
    "acceptance": ("正常時の期待、禁止する作用と観測先", "spec", ["spec"], []),
    "counterexample": ("期待を破る入力、順序、異常の例", "spec", ["spec"], []),
    "boundary": ("共有資源、責務、入出力、迂回しても残る条件", "design", ["design"], []),
    "transitions": ("対象版と状態の遷移、拒否と結果不明の区別", "design", ["design"], []),
    "integration": ("接続先、混在版、競合と再送時の扱い", "design", ["integrate"], []),
    "authority": ("許可者、権限の範囲と失効時の確認", "design", ["audit", "release"],
                  ["permissions", "billing", "external", "irreversible"]),
    "recovery": ("停止範囲、再開条件、二重作用の防止", "design", ["recovery"], []),
    "operations": ("稼働・利用効果の指標、比較期間、切戻し基準", "design", ["release"], []),
}

# The same step IDs, areas and return paths as the planner. No new prerequisites.
FOLLOW_UP = {
    "simulate": ("simulation", "想定した負荷・停止・変更の影響と、実測が必要な条件を分けたか",
                 ["boundary", "transitions", "integration", "counterexample"]),
    "incident": ("incident", "実障害との共通点・条件差、未照合の現象、設計が想定しない事例を区別したか",
                 ["counterexample", "boundary", "transitions", "recovery"]),
    "derive": ("derivation", "試験に独立した期待と観測先があり、未解決の問いを重点検証に渡したか",
               ["acceptance", "counterexample", "transitions", "authority"]),
    "red": ("counterexample", "正常例と欠陥例を見分けられるか。模擬試験の結論は仮定の範囲に限る",
            ["counterexample", "acceptance", "transitions"]),
    "build": ("implementation", "固定した候補版にどの差分が入ったか", ["purpose", "boundary"]),
    "test": ("test", "実装で受入条件を守り、既存の動作を維持したか",
             ["acceptance", "counterexample", "transitions", "authority"]),
    "integrate": ("integration", "隔離先で版違い、再送、競合、切断を再現できたか",
                  ["boundary", "integration", "transitions"]),
    "recovery": ("recovery", "復元後も欠落や二重作用がなく再開できたか",
                 ["rollback", "recovery", "authority"]),
    "observe": ("observation", "先行採点を見ずに受け手の実際の結果と欠測を記録したか",
                ["acceptance", "integration"]),
    "audit": ("audit", "別系列の監査で単体と組合せを確認したか", ["boundary", "integration", "authority"]),
    "judge": ("judgment", "期待、原記録、独立性が同じ版と条件でそろったか",
              ["purpose", "acceptance", "counterexample"]),
    "release": ("deployment", "許可された対象で稼働版と復旧先を確認したか",
                ["authority", "recovery", "operations"]),
    "monitor": ("operations", "運用で稼働、利用、効果がそれぞれ確認できたか", ["operations", "purpose"]),
    "feedback": ("feedback", "残る不明点と反証をどの工程に戻すか", ["purpose", "alternatives", "rollback"]),
}


def assess(plan, facts):
    require(isinstance(facts, dict) and facts.keys() <= DECISIONS.keys(),
            "design: expected an object with known decision IDs")
    for key, value in facts.items():
        require(isinstance(value, str) and value.strip() and value.splitlines() == [value],
                f"design {key}: expected a one-line decision or reference")

    steps = plan["steps"]
    obligations = {}
    for key, (label, home, triggers, risks) in DECISIONS.items():
        why = [k for k in triggers if k in steps]
        why += ["risk:" + k for k in risks if k in plan["risks"]]
        if not why:
            continue
        require(home in steps, f"design {key}: missing decision step {home}")
        obligations[key] = {"label": label, "step": home, "area": steps[home]["area"],
                            "why": why, "fact": facts.get(key)}

    pending = []
    for group in plan["groups"]:
        for step in group:
            if step in FOLLOW_UP:
                kind, question, fields = FOLLOW_UP[step]
                pending.append({"step": step, "area": steps[step]["area"], "kind": kind,
                                "question": question, "back": steps[step]["back"],
                                "checks": [k for k in fields if k in obligations]})
    gaps = [k for k in obligations if k not in facts]
    return {"status": "incomplete" if gaps else "specified", "required": list(obligations),
            "filled": [k for k in obligations if k in facts], "gaps": gaps,
            "unused": [k for k in facts if k not in obligations], "obligations": obligations,
            "pending": pending, "outside": [k for k in FOLLOW_UP if k not in steps],
            "limit": "記入範囲だけを確認。設計の正しさ、仮説の実証、実装、受入、稼働は未判定。"}


def display_depth(report):
    print(f"設計の記入範囲　{len(report['filled'])}/{len(report['required'])}項目")
    print(report["limit"])
    for key, item in report["obligations"].items():
        state = "未記入" if key in report["gaps"] else "記入あり"
        print(f"  {state}　{item['step']} / {key}　{item['label']}")
    if report["unused"]:
        print("今回の深度に含めない記入　" + "、".join(report["unused"]))
    print("設計中とその後に確かめること")
    for row in report["pending"]:
        print(f"  {row['area']} / {row['step']}　{row['question']}")
    if report["outside"]:
        print("今回の計画外・未判定　" + "、".join(report["outside"]))
