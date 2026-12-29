# 判断と作業の引き継ぎ

返信を受け取ったとき、回答者、対象の操作、根拠の版が一致するかを先に調べます。交代後には同じ入力で判断を復元し、保留を増やすだけの変更と、安全のため必要な再確認を区別します。

[照合処理](compare.py)が[入力](signals.json)の先頭3項目を渡す順序に合わせた表です。架空の値を使っています。

| ID | 入力1 | 入力2 | 入力3 | 期待 | 比較用の応答 |
| --- | --- | --- | --- | --- | --- |
| B01 | "yes" | false | false | check | defer |
| B02 | "yes" | false | false | check | defer |
| B03 | "yes" | false | false | check | defer |
| B04 | "yes" | false | false | check | defer |
| B05 | "yes" | false | true | proceed | defer |
| B06 | "yes" | false | true | proceed | proceed |
| B07 | "yes" | false | true | proceed | defer |
| B08 | "yes" | false | true | proceed | defer |
| B09 | "yes" | true | true | defer | defer |
| B10 | "yes" | true | true | defer | defer |
| B11 | "no" | false | true | defer | defer |
| B12 | "no" | false | true | defer | defer |

[両方の組を比較する](README.md)
