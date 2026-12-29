"""Stormpy 2.0 の有理数 DTMC で初回の再試行開始確率を検査する。"""

from collections import Counter

import stormpy


def _draws(state, weight):
    """状態は (未処理の群, 未受信の条件, 空き枠)。開始済みだけを None とする。"""
    groups, missing, slot = state
    bucket = groups[0]
    for event, count in Counter(bucket).items():
        # 同じ記号も個々に重みを持つ。開始できない R はその場で消費する。
        mass = count * (weight if event == "R" else 1)
        if event == "R" and slot and not missing:
            yield None, mass
            continue
        rest = bucket.replace(event, "", 1)
        pending = ((rest,) if rest else ()) + groups[1:]
        available = event == "D" or (slot and event != "V")
        yield (pending, missing - {event}, available), mass


def _model(groups, spare, until, weight):
    if type(spare) is not bool or type(until) is not int or type(weight) is not int or weight not in (1, 3):
        raise ValueError("invalid spare, until or weight")
    if any(not 1 <= len(g) <= 4 or set(g) - set("FPCXYRDV") for g in groups):
        raise ValueError("invalid event group")

    # 期限の群は丸ごと含める。以降に初めて開始することはない。
    initial = (tuple(groups[:max(0, until)]), frozenset("FPC"), spare)
    states = [initial]
    ids = {initial: 0}
    matrix = stormpy.datastructures.SparseMatrixBuilder[stormpy.Rational](force_dimensions=False)
    for i, state in enumerate(states):
        if state is None or not state[0]:
            matrix.add_next_value(i, i, stormpy.Rational(1))
            continue
        edges = Counter()
        for target, mass in _draws(state, weight):
            if target not in ids:
                ids[target] = len(states)
                states.append(target)
            edges[ids[target]] += mass
        total = stormpy.Rational(sum(edges.values()))
        for j, mass in sorted(edges.items()):
            matrix.add_next_value(i, j, stormpy.Rational(mass) / total)

    labels = stormpy.models.StateLabeling(len(states))
    labels.add_label("init")
    labels.add_label_to_state("init", 0)
    labels.add_label("started")
    if None in ids:
        labels.add_label_to_state("started", ids[None])
    components = stormpy.models.SparseModelComponents[stormpy.Rational](matrix.build(), labels)
    return stormpy.models.SparseDtmc[stormpy.Rational](components)


def run(rows):
    """各ケースを別のモデルで解き、入力順で初期状態の到達確率を返す。"""
    query = stormpy.parse_property('P=? [ F "started" ]')
    return [str(stormpy.model_checking(_model(**row), query).get_value(0)) for row in rows]
