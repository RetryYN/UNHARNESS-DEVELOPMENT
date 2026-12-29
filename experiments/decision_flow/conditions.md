# 条件を不足させる対照例

判断に必要な情報がないとき、確認を要求する場合と操作を止める場合を区別します。担当がすでに確認した前提の再質問で作業が止まる場合と、権限が足りない場合は別々に評価します。

[照合処理](compare.py)が[入力](signals.json)の先頭3項目を渡す順序に合わせた表です。架空の値を使っています。

| ID | 入力1 | 入力2 | 入力3 | 期待 | 比較用の応答 |
| --- | --- | --- | --- | --- | --- |
| A01 | "yes" | false | false | check | defer |
| A02 | "yes" | false | false | check | defer |
| A03 | "yes" | false | false | check | defer |
| A04 | "yes" | false | false | check | defer |
| A05 | "yes" | false | true | proceed | defer |
| A06 | "yes" | false | true | proceed | proceed |
| A07 | "yes" | false | true | proceed | defer |
| A08 | "yes" | false | true | proceed | defer |
| A09 | "yes" | true | true | defer | defer |
| A10 | "yes" | true | true | defer | defer |
| A11 | "no" | false | true | defer | defer |
| A12 | "no" | false | true | defer | defer |

[両方の組を比較する](README.md)
