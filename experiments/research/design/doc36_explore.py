"""Exploratory second pass. Kept separate from the first extractor."""
import re

from doc36 import extract, normalize
from doc36_score import source_rows


def clause(text):
    s = normalize(text)
    original = extract(s)
    if original is not None:
        if original[0] == "ceil" and re.search(r"次の実行|次回|最終報告|最終結果",s):
            return None
        return original
    # A numeral may follow the operation instead of preceding its verb.
    rules = [
        r"(?:読取|読み取り|呼出し?|起動|実行|COUNT|取得|解決|照会|計測)(?:回数)?\s*(?:は|が|を|=)\s*(\d+)\s*回",
        r"(\d+)\s*回(?:呼ばれ|計測|測り|測定|読み|行う)",
    ]
    for part in re.split(r"[。|]", s):
        if re.search(r"最大|以上|以下|複数|見積|以内|ずつ|まで|未満|しない|回目|ないこと", part):
            continue
        for regex in rules:
            m = re.search(regex,part)
            if m:
                return ["calls", int(m[1])]
    return None


def compare(rows):
    response = {}
    for k, text, label in rows:
        response[k] = {"first":extract(text),"second":clause(text),"expected":label}
    return response


def rerun(texts, main, extra):
    cases = source_rows(main["docs"], texts)
    cases["artificial"] = [(f"case{i}",s,v) for i,(s,v) in enumerate(main["artificial"],1)]
    for k,v in extra.items():
        if set(texts[k]) != {str(i) for i,_,_ in v["lines"]}:
            raise ValueError("extra candidates differ")
    cases["extra"] = source_rows(extra, texts)["train"]
    return {k:compare(v) for k,v in cases.items()}
