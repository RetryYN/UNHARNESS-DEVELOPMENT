"""Small, deliberately partial Japanese design-to-count parser. No eval or network."""
import re
import unicodedata

NAME = r"(?<![A-Za-z0-9_])([A-Za-z][A-Za-z0-9_]*)(?![A-Za-z0-9_])"
UNIT = r"(?:件|行|個|要素|項目|枚|本|レコード|バイト|文字|点|フレーム|サンプル|ブロック|ファイル|通|語|台|組|ページ|バッチ)"


def normalize(text):
    s = unicodedata.normalize("NFKC", text)
    return re.sub(r"[\x60*]", "", s)


def batch_rule(text):
    """Return (total, capacity) for a fixed-width, tail-inclusive partition."""
    s = normalize(text)
    if re.search(r"打ち切る|重複して|除外する|切り捨てる|失敗時|可変|ランダム|再試行|並列|破棄する|無視する|捨てる|処理しない|読み飛ばす", s):
        return None
    tail = r"(?:端数|余り|余った|残り|残った|最後|末尾|最終|未満|不足分|半端)"
    if not re.search(tail, s):
        return None
    if re.search(tail+r"[^。;\n]{0,26}(?:捨て|無視|破棄|省略|除外|飛ば|不要|対象外|処理せず|扱わない)(?!ず|ない|ません|しない|せず)", s):
        return None
    names = set(re.findall(NAME + r"\s*" + UNIT, s))
    total = set(re.findall(r"(?:件数|行数|個数|要素数|総数|全体|入力数|長さ|総量|データ数|全|計|対象数|総行数|総件数|レコード数)\s*(?:は|を|が|の|=|:|\()?\s*"+NAME, s))
    cap = set(re.findall(r"(?:幅|サイズ|上限|最大|容量|1回|一回|一度|あたり|当たり)\s*(?:につき|あたり|当たり|は|に|で|を|の|=|:|\()?\s*"+NAME, s))
    cap.update(re.findall(NAME+r"\s*(?:"+UNIT+r")?\s*(?:ずつ|づつ|単位|ごと|毎|以下ずつ|までずつ)", s))
    if len(cap) != 1:
        return None
    width, = cap
    options = (names | total) - cap
    if len(options) != 1:
        return None
    n, = options
    if not re.search(r"ずつ|づつ|ごと|単位|分け|分割|刻み|一括|1回|一度|一回|バッチ|まとめ|区切", s):
        return None
    return n, width


def count(total, capacity):
    if type(total) is not int or type(capacity) is not int or total < 0 or capacity <= 0:
        raise ValueError("need nonnegative total and positive capacity")
    return (total+capacity-1)//capacity


def extract(text):
    """One local relation per line. Distinguish counts from caps."""
    s = normalize(text)
    if match := batch_rule(s):
        return ["ceil", *match]
    if m := re.search(r"needs:\s*\[([^\]]+)\]", s):
        names = [v.strip() for v in m[1].split(",")]
        if len(names) == len(set(names)) and re.search(r"全て|すべて|全員", s):
            return ["all", len(names)]
    if m := re.search(r"最大\s*(\d+)\s*回(?:だけ|まで)?再(?:試行|実行)", s):
        return ["run_bound", int(m[1])+1]
    if m := re.search(r"(?:既定|最大|上限)\s*(\d+)\s*件(?:だけ|まで)?を(?:表示|列挙)", s):
        return ["cap", int(m[1])]
    if m := re.search(r"同じ[^。、]+?(\d+)\s*回、異なる[^。]+?各\s*(\d+)\s*回", s):
        return ["per_distinct", int(m[1]), int(m[2])]
    if m := re.search(r"(?:ごとに|各)[^。、]{0,24}?(\d+)\s*回ずつ", s):
        return ["per_unit", int(m[1])]
    if re.search(r"採らない|見積|無くて|拒否|以上現れ|複製|期待しない|失敗時|だけが", s):
        return None
    if m := re.search(r"(\d+)\s*shard\s*の(最大|和)", s):
        return ["max" if m[2] == "最大" else "union", int(m[1])]
    if m := re.search(r"(\d+)\s*shard\s*(?:契約|の\s*matrix|の\s*evidence\s*を必須)", s):
        return ["width", int(m[1])]
    if m := re.search(r"(\d+)\s*回(?:だけ|のみ)?\s*(?:起動|実行|決める|走らせ|読み取|呼び出|呼ぶ|読む|取得|照会)", s):
        return ["calls", int(m[1])]
    return None
