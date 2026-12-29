"""CIの結果を合格にする条件の小さな再現。実物の集約jobや合流の制御ではない。"""


def passes(required, results, head, attempt, drop=()):
    """results は (検査名, 結論, 対象SHA, 実行回)。drop に挙げた条件だけを見ない。

    required は空でないことが前提。空の一覧は、結果0件を合格にする。
    """
    if not required:
        raise ValueError("必要な検査の一覧が空")
    def current(row):
        return ("head" in drop or row[2] == head) and ("attempt" in drop or row[3] == attempt)

    def good(row):
        # "success" を落とすと、よくある「failure でなければ通す」になる。
        return row[1] != "failure" if "success" in drop else row[1] == "success"

    rows = [row for row in results if current(row)]
    if "expected" not in drop and set(required) - {row[0] for row in rows}:
        return False
    return all(map(good, rows))
