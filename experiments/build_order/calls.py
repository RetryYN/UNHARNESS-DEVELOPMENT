"""操作そのものの成立条件と、利用先が呼ぶ時点の保証を分けて判定する。行は order.py と同じもの。

操作（event の列）は一度に起きるものとする。撤去と切替は操作の前の状態を、追加の条件は操作の後の状態を見るので、
event を書いた順は結果を変えない。同じ操作で同じ行を追加と撤去はできない。
calls は {利用先の保証: 呼ぶ手番の集合} で、手番は 1〜操作の数。空集合は呼ばない、None は未観測。
範囲外の手番と、どの行にも無い保証は入力の誤りにする。
calls に挙げた保証を持つ行は「利用先の接続」で、接続の付け外しには条件を求めず、needs は呼ぶ時点で判定する。
calls に無い保証は、どの手番でも保つ。
needs の組は「どれでも使える」代替で、優先順位は表せない。呼ぶ時に、在るのに使えない接続や代替があれば
どれが選ばれるか分からないので保留にする。どれも使えるが選ぶ順で結果が違う入力は検出できない。
状態は引き継がないので、operations には全工程を1回で渡す。区間だけの成立は全工程の成立ではない。
"""
from order import established, externals, guarantees


def run(rows, present, operations, calls):
    operations, known = list(operations), guarantees(rows, rows)
    for who, at in calls.items():
        if who not in known or (at is not None and not all(n in range(1, len(operations) + 1) for n in at)):
            raise ValueError(f"呼び出しの指定が不正: {who} {at}")
    present, switched, assumed = set(present), set(), set()
    broken, gaps = [], []  # broken は (手番, "operation" か利用先の保証, 理由)
    held = [f"呼び出し時点が未観測: {who}" for who, at in calls.items() if at is None]

    def up(ids, unsure=False):
        done = established(rows, ids, externals(rows) if unsure else (), unsure)
        if not unsure:
            assumed.update(i for i in done if rows[i]["basis"] == "assumed")
        return done

    def unusable(who, done):
        """在るのに使えない接続か、部品が揃って在るのに成立していない代替を持つ接続。"""
        return sorted(i for i in present if who in guarantees(rows, [i]) and (
            i not in done or any(set(g) <= present and not set(g) <= done for g in rows[i]["needs"])))

    for number, events in enumerate(operations, 1):
        before, tried = set(present), set()  # tried は、起こせなかった撤去の対象
        fail = lambda reason: broken.append((number, "operation", reason))
        events = sorted(events, key=lambda e: tuple(map(str, e)))  # 書いた順に意味を持たせない
        ids = {kind: {e[1] for e in events if e[0] == kind} for kind in ("add", "remove")}
        if ids["add"] & ids["remove"]:
            raise ValueError(f"同じ操作で追加と撤去はできない: {sorted(ids['add'] & ids['remove'])}")
        for kind, target, *user in events:
            if kind not in ("add", "remove", "switch"):
                raise ValueError(f"扱わない操作: {kind}")
            if kind == "add":
                continue
            # 撤去と切替に要るのは、操作の前に対象が在ること。条件が欠けていても外せる
            unsure = target not in before or rows[target]["basis"] == "unknown"
            if target not in before:
                fail(f"対象が無い: {target}")
            elif unsure:
                held.append(f"対象の存在が未確認: {target}")
            if kind == "switch":
                if not unsure:  # 成立していない切替は、完了の履歴に入れない
                    switched.add((target, user[0]))
                continue
            if rows[target]["removal"] == "keep":
                fail(f"撤去区分がkeep: {target}")
            elif rows[target]["removal"] == "unknown":
                held.append(f"撤去区分がunknown: {target}")
            if unsure or rows[target]["removal"] == "keep":
                tried.add(target)
            else:
                present.discard(target)
        # 追加の条件は、この操作が全て起きた後の状態で判定する。欠ける追加を外すと別の追加も欠け得る
        present |= ids["add"]
        waiting = sorted(i for i in ids["add"] if not guarantees(rows, [i]) & set(calls))
        maybe = up(present, unsure=True)
        while failed := [i for i in waiting if i not in up(present)]:
            for target in failed:
                if target in maybe:
                    held.append(f"対象の条件が未確認: {target}")
                else:
                    fail(f"条件不足: {target}")
            waiting = [i for i in waiting if i not in failed]
            present -= set(failed) - before  # 前から在る行は、条件が欠けても在るまま
        done = up(present)
        for gone in sorted((before - present) | tried):
            for user in rows[gone]["used_by"]:
                if user.startswith("unknown:"):
                    held.append(f"利用先が未確認: {user[8:]} -> {gone}")
                elif user not in rows:
                    if (gone, user) not in switched:
                        fail(f"利用先が未切替: {user} -> {gone}")
                elif (user in present and not guarantees(rows, [user]) & set(calls)
                      and not (user in done and any(gone in g for g in rows[user]["needs"]))):
                    fail(f"利用先が切れる: {user} -> {gone}")
        for lost in sorted(guarantees(rows, up(before)) - guarantees(rows, done) - set(calls)):
            fail(f"保証の喪失: {lost}")
        for who, at in calls.items():
            if who in guarantees(rows, done):
                if at is not None and number in at:
                    held += [f"代替の優先順位が未観測: {i} が使えない（{who}、{number}手目）" for i in unusable(who, done)]
                continue
            if at is None or number not in at:
                gaps.append((number, who))  # 呼ばれない間の欠けは不成立にしない
            elif who in guarantees(rows, up(present, unsure=True)):
                held.append(f"呼ぶ時点の保証が未確認: {who}（{number}手目）")
            else:
                broken.append((number, who, f"呼ぶ時点で保証が欠ける: {who}"))
    return dict(verdict="不成立" if broken else "保留" if held else "成立", first=broken[0] if broken else None,
                held=held, gaps=gaps, assumed=sorted(assumed), present=present)
