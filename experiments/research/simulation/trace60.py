"""Compare projections of one trace. No access to injection keys or the receiver."""
import json
from pathlib import Path
import sys

_RESEARCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_RESEARCH.parents[1] / "modules/design_cycle"))
sys.path.insert(0, str(_RESEARCH.parent / "diagnostic_models"))

from diagnosis import diagnose
from engine import load_cartridge, paths
from routes import blockers

ROOT = Path(__file__).resolve().parents[3]
INITIAL = ("signals","requests","billed")
FOLLOW = ("routes","attempts","final","released","delivered","pending","stale")
FIELDS = INITIAL+FOLLOW
MODES = ("initial","next1","design1","next2","design2","all")
NAMES = ("ok","failover","intake","restart","charge","display","notify","late","leak","waiting","shared")
# A localization points to a contract for inspection, not proof the contract is wrong.
LINKS = {
    "intake": (8,"AT-09","L4-external-if","API-001 → T-003","同一キーの受付を一度に限定し、同一入力の再送には元の依頼IDを返す"),
    "restart": (8,"AT-10","L4-data","T-003 → T-004","応答消失後は端末側の開始記録を照合して元の実行に復帰する"),
    "charge": (8,"AT-10","L4-data","T-004 → T-010","実行ごとの確定と計上を区別し、同じ精算の再適用を防ぐ"),
    "display": (10,"AT-13","L4-ui-standard","通知受信 → 表示","同じ結果の再描画と別の実行を分け、表示更新を一意にする"),
    "notify": (10,"AT-13","L4-external-if","確定 → 通知受信","通知の再送と処理の再実行を分け、同じ通知IDの再受領を照合する"),
    "late": (26,"AT-33","L4-data","T-004・T-013 → 確定","完了適用時に担当世代を再照合し、古い結果で確定を上書きしない"),
    "leak": (25,"AT-32","L4-data","T-006 → 起動前の中断","成立しなかった試行の予約だけ解放し、他の確定済み予約を保持する"),
    "shared": (26,"AT-33","L4-architecture","主経路・予備経路の共有条件","共通設備と必須条件を確認し、迂回を要するなら物理経路だけを分離する"),
    "waiting": (26,"AT-33","L4-architecture","親子の終了 → 再割当","両方の終了が確認されるまで保留し、欠測と生存を再照会する"),
}


def catalogue():
    single = {k:1 for k in FIELDS}
    single.update(routes=2,stale=0,pending=0)
    double = {k:2 if k not in ("stale","pending") else 0 for k in FIELDS}
    idle = {k:0 for k in FIELDS}
    idle.update(requests=1,routes=2)
    return dict(ok=single, failover=dict(single,routes=1), intake=double,
                restart=dict(double,requests=1), charge=dict(single,billed=2),
                display=dict(single,signals=2), notify=dict(single,delivered=2,signals=2),
                late=dict(single,stale=1), leak=dict(idle,pending=1), waiting=idle,
                shared=dict(idle,routes=0))


def probes(observed):
    # Set inspection order from the affected path before reading hidden columns.
    if not observed["signals"]:
        return ("pending","routes")
    if observed["signals"]>1:
        return ("delivered","attempts") if observed["billed"]==1 else ("attempts","delivered")
    return ("stale","routes")


def classify(row,mode):
    if mode not in MODES:
        raise ValueError(mode)
    seen = {k:row.get(k) for k in (FIELDS if mode=="all" else INITIAL)}
    model = catalogue()
    before = diagnose(model,seen)
    if mode.startswith(("next","design")) and all(v is not None for v in seen.values()):
        order = probes(seen)
        for i in range(int(mode[-1])):
            key = order[i] if mode.startswith("design") else diagnose(model,seen)["next"]
            if key not in FOLLOW or key in seen:
                break
            seen[key] = row.get(key)
    out = diagnose(model,seen)
    name = out["candidates"][0] if out["status"]=="candidate" and None not in seen.values() else None
    return dict(fields=list(seen),initial=before["candidates"],match=name,
                candidates=out["candidates"],next=out["next"])


def freeze(rows):
    if len({r["id"] for r in rows})!=len(rows):
        raise ValueError("duplicate case")
    return {r["id"]:{k:classify(r,k) for k in MODES} for r in rows}


def context():
    pack = load_cartridge("unharness")
    lost = {x["id"] for x in pack["model"]["links"] if x.get("domain")=="inlet"}
    entries = paths(pack)
    return dict(version=pack["revision"],cuts=blockers(entries),lost=sorted(lost),
                remaining=[k for k,v in entries.items() if v.isdisjoint(lost)])


def locate(name,*,expected=True,contract=None,observed=True,reproduced=False):
    if observed and name in ("ok","failover"):
        return dict(action="変更不要",step=None)
    if not observed or name not in LINKS:
        return dict(action="単独原因の断定を保留し、欠測・複合と独立記録を照合",step="12")
    feature,at,doc,boundary,change = LINKS[name]
    key = f"F-{feature:03d}"
    f = json.loads((ROOT/f"docs/design/features/{key}.json").read_text(encoding="utf-8"))
    case = next(x for x in f["cases"] if x["id"]==at)
    if name=="waiting":
        step,action = "12","正当な保留の可能性。再割当を進めない"
    elif not expected or (contract is None and name in ("notify","display","shared")):
        step,action = "03","期待値を定めてから変更を判断"
    elif contract is False:
        step,action = "04","要求にある条件を設計に補う"
    elif contract is True and reproduced:
        step,action = "09","既存契約との不一致を実装で修正"
    else:
        step,action = "08","契約と実装を同一入力で比較してから修正先を決める"
    return dict(feature=key,need=f["need"],at=at,document=f"docs/vmodel/{doc}.md",
                boundary=boundary,step=step,action=action,proposal=change,
                observe=case["observe"],test=case["system"],operations=case["operations"])
