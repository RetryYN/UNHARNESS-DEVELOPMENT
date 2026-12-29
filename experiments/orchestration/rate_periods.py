"""消費倍率を期間ごとに一度だけ掛けて、枠への計上量を出す。予測専用で、契約や台帳は変えない。
時刻は台帳と同じミリ秒、量は枠の単位の通常換算量。枠は unharness の allowance.Window を渡す。
"""
from dataclasses import dataclass
from fractions import Fraction

OPEN = "open"  # 終了が未定。固定の記録は null を受け付けないので文字にする


@dataclass(frozen=True)
class Condition:
    id: str                    # 同じ条件の延長・早期終了・取消しは、同じ id の次の版
    version: int
    source: str
    contract: str
    pool: str
    kind: str                  # 短期・週次
    models: tuple              # "*" は全モデル
    routes: tuple              # 列挙した経路だけ（API やクレジットは書かなければ対象外）
    multiplier: str            # 通常時を 1 とする "0.5" など
    start: int
    end: int | str             # この時刻ちょうどは次の条件。start と同じなら取消し
    known_at: int
    basis: str

    def __post_init__(self):
        for name in ("models", "routes"):
            if isinstance(getattr(self, name), str):
                raise ValueError("models と routes は列で渡す")
            object.__setattr__(self, name, tuple(getattr(self, name)))
        if Fraction(self.multiplier) < 0 or (self.end != OPEN and self.end < self.start):
            raise ValueError("倍率か期間が不正")


@dataclass(frozen=True)
class Use:
    op: str                    # 再送は同じ op。別に消費する再試行は別の op
    amount: int | Fraction
    at: int                    # 提供元が計上する時刻。内訳が無い仕事は開始時刻
    source: str
    contract: str
    pool: str
    model: str
    route: str
    until: int | None = None   # 内訳の無い仕事の終了時刻
    counted: bool = False      # 公式表示・精算済み・倍率反映済みの予約。掛け直さない


@dataclass(frozen=True)
class Charge:
    low: Fraction
    high: Fraction
    unconfirmed: tuple         # 幅になった op
    held: tuple                # 併用の可否が不明で計算しなかった op
    conditions: tuple          # この計算が見た (id, 版)


def latest(conditions, as_of):
    """as_of までに把握していた条件の、id ごとの最新版。"""
    found = {}
    for c in conditions:
        if c.known_at > as_of:
            continue
        old = found.get(c.id)
        if old and old.version == c.version and old != c:
            raise ValueError("同じ版の条件が食い違う")
        if not old or old.version < c.version:
            found[c.id] = c
    return [found[k] for k in sorted(found)]


def rules_for(window, use, known):
    """known のうち use の計上に当てはまる条件。掛け直さない量には無い。"""
    scope = (window.source, window.contract, window.pool)
    if use.counted or (use.source, use.contract, use.pool) != scope:
        return []
    return [c for c in known
            if (c.source, c.contract, c.pool, c.kind) == (*scope, window.kind)
            and use.route in c.routes and ("*" in c.models or use.model in c.models)]


def charge(window, uses, conditions, as_of):
    """window に計上される量。条件は as_of までに把握したものだけを使う。"""
    known = latest(conditions, as_of)
    low = high = Fraction(0)
    unconfirmed, held, seen = [], [], {}
    for use in uses:
        if use.op in seen:
            if seen[use.op] != use:
                raise ValueError("同じ op の利用が食い違う")
            continue
        seen[use.op] = use
        scope = (use.source, use.contract, use.pool)
        if scope != (window.source, window.contract, window.pool):
            continue
        until = use.at + 1 if use.until is None else use.until
        if use.amount < 0 or until <= use.at:
            raise ValueError("利用量か時刻が不正")
        first, last = max(use.at, window.start), min(until, window.end)
        if first >= last:
            continue  # 旧期間分の遅着などは、この枠に入れない
        rules = rules_for(window, use, known)
        edges = {t for c in rules for t in (c.start, c.end) if t != OPEN and first < t < last}
        factors = set()
        for t in {first, *edges}:
            active = [c for c in rules if c.start <= t and (c.end == OPEN or t < c.end)]
            if len(active) > 1:
                held.append(use.op)
                break
            factors.add(Fraction(active[0].multiplier) if active else Fraction(1))
        else:
            if (first, last) != (use.at, until):
                factors.add(Fraction(0))  # 枠の外で消費した可能性
            a, b = (Fraction(use.amount) * f for f in (min(factors), max(factors)))
            low, high = low + a, high + b
            if a != b:
                unconfirmed.append(use.op)
    return Charge(low, high, tuple(unconfirmed), tuple(held), tuple((c.id, c.version) for c in known))


def judge(total, remaining, read_cap, cap):
    """fits・short・unknown・hold。remaining は read_cap の時に読んだ公式残量で、倍率は掛けない。"""
    if total.held or read_cap != cap:
        return "hold"  # 上限が変わった後は古い残量を使わない
    if remaining is None:
        return "unknown"
    if total.low > remaining:
        return "short"
    return "fits" if total.high <= remaining else "unknown"
