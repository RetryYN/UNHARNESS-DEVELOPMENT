"""合成の旧APIから新APIへの切替を全順列で再生し、order.py の判定と突き合わせる。通信はしない。

A 新APIの追加 / W 互換の窓口 / U 画面の切替 / B 夜間処理の切替 / E 外部の利用者の切替 / S 旧APIの停止 / R 窓口の撤去
戻す操作は u（画面を旧呼び出しへ）と a（新APIを外す）。使い方: python api_switch.py
人が定義した合成例だけを扱う。所要時間と実環境の安全は示さない。
"""
from collections import Counter
from itertools import permutations
import json

from order import run

OPS = "AWUBESR"
CONSUMERS = dict(U="screen", B="batch", E="external")


def replay(order, calls=True):
    """最初の破綻 (手番, 操作, 壊れた利用先または "operation")。無ければ None。

    calls が真なら各操作の直後に全利用先が呼ぶ。偽なら最後の操作の後だけ呼ぶ。
    """
    api = {"get_name": lambda key: f"client-{key}"}
    new = set()  # 新APIへ切り替えた利用先

    def call(consumer):
        if consumer in new:
            return api["get_customer"](1)["name"]
        return (api.get("compat") or api["get_name"])(1)

    for number, op in enumerate(order, 1):
        try:
            if op == "A":
                api["get_customer"] = lambda key: dict(id=key, name=f"client-{key}")
            elif op == "W":
                api["get_customer"]  # 新APIが無ければ設置できない
                api["compat"] = lambda key: api["get_customer"](key)["name"]  # 呼ぶ時に新APIを引く
            elif op in CONSUMERS:
                new.add(CONSUMERS[op])
            elif op == "u":
                new.remove("screen")
            elif op == "a":
                del api["get_customer"]
            elif op == "S":
                del api["get_name"]
            elif op == "R":
                del api["compat"]
            else:
                raise ValueError(op)
        except KeyError:
            return number, op, "operation"
        if calls or number == len(order):
            for consumer in CONSUMERS.values():
                try:
                    if call(consumer) != "client-1":
                        return number, op, consumer
                except KeyError:
                    return number, op, consumer
    return None


def rows():
    """同じ操作を order.py の行にする。利用先は旧呼び出しと新呼び出しの2行で、保証の文言を共有する。"""
    def row(name, guarantee, needs, removal):
        return dict(id=name, part=name, version="v1", entry="合成", guarantee=guarantee, needs=needs,
                    removal=removal, basis="assumed", used_by=[], frees=[], enables=[], restore="直前の操作を戻す")

    out = [row("old", "旧APIが在る", [], "replace_then_remove"), row("new", "新APIが在る", [], "removable"),
           row("window", "窓口が在る", [["new"]], "replace_then_remove")]
    for name in CONSUMERS.values():
        out.append(row(f"{name}-old", f"{name}が呼べる", [["old"], ["window"]], "removable"))
        out.append(row(f"{name}-new", f"{name}が呼べる", [["new"]], "removable"))
    # 部品の有無そのものは保証に数えない（利用先が呼べることだけを守る）
    for item in out[:3]:
        item["guarantee"] = "利用先とは別の部品"
    out.append(row("base", "利用先とは別の部品", [], "keep"))
    return {item["id"]: item for item in out}


EVENTS = dict(A=[("add", "new")], W=[("add", "window")], S=[("remove", "old")], R=[("remove", "window")],
              a=[("remove", "new")], u=[("add", "screen-old"), ("remove", "screen-new")])
EVENTS.update({op: [("add", f"{name}-new"), ("remove", f"{name}-old")] for op, name in CONSUMERS.items()})


def judge(order):
    """order.py の (途中も含む判定が成立か, 前後だけの判定が成立か, 最初に欠けた手番)。"""
    events = [(number, event) for number, op in enumerate(order, 1) for event in EVENTS[op]]
    present = {"base", "old", *(f"{name}-old" for name in CONSUMERS.values())}
    result = run(rows(), present, [event for _, event in events])
    first = next((events[i][0] for i, s in enumerate(result["steps"]) if s["broken"]), None)
    return result["verdict"] == "成立", result["endpoint"] == "成立", first


def survey():
    orders = ["".join(p) for p in permutations(OPS)]
    judged = {order: judge(order) for order in orders}
    out = {}
    for condition, calls in (("calls", True), ("no_calls", False)):
        truth = {order: replay(order, calls) for order in orders}
        good = {order for order, broken in truth.items() if not broken}
        result = dict(valid=len(good), total=len(orders), first_breaks=dict(sorted(Counter(
            f"{b[0]}:{b[1]}:{b[2]}" for b in truth.values() if b).items())))
        for label, column in (("steps", 0), ("endpoint", 1)):
            passed = {order for order in orders if judged[order][column]}
            result[label] = dict(passed=len(passed), false_pass=sorted(passed - good),
                                 false_drop=sorted(good - passed))
        result["first_differs"] = sorted(
            order for order, b in truth.items() if (b[0] if b else None) != judged[order][2])
        out[condition] = result
    return out


if __name__ == "__main__":
    out = survey()
    for result in out.values():
        for label in ("steps", "endpoint"):
            for kind in ("false_pass", "false_drop"):
                orders = result[label][kind]
                result[label][kind] = dict(count=len(orders), examples=orders[:3])
        result["first_differs"] = len(result["first_differs"])
    print(json.dumps(out, ensure_ascii=False, indent=1))
