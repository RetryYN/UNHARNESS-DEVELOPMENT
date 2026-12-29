# 判断の待ちと再調査を別々に評価する

判断時点での委任、必須条件に対する違反、根拠の充足を組み合わせた合成例を使います。後から判明した情報を判断前の入力に混ぜません。

## 確かめ方

[ケースA](conditions.md)と[ケースB](handoffs.md)を同じ手順で評価します。各例のIDで判断と観測を結び、条件を一つ省いた場合の差も比べます。別に[通知の入力](lane.json)を使い、取得が遅れた場合と受け手が判断を待っている場合を分けます。

リポジトリのルートから実行します。

~~~sh
python3 -B -m unittest discover -s experiments/decision_flow -p 'test_*.py'
~~~

## 読み取る結果

正しく進めた件数に加えて、必要な停止を維持したか、根拠不足のまま進めていないかを見ます。2組24件では、必須の違反を無視すると4件、根拠がいつも揃うと仮定すると8件の差が出ます。各例でどの条件が効いたかを調べます。

観測済みの実作業に対する短縮率を表す値ではありません。[同一入力での比較](../routing_oss/evals.md)を使い、判定の違いと計算時間を分けて測ります。

[alpha.json](alpha.json) · [beta.json](beta.json) · [signals.json](signals.json) · [compare.py](compare.py)

## 計算時間を測り直す

~~~sh
python3 -B experiments/decision_flow/compare.py --time
~~~

[測定例](timing.json)は Windows と Python 3.13 で同梱の合成入力を使って再測定したものです。全体と差分の計算順を交代し、初回を除く各15組の標本と中央値をミリ秒で載せています。作業者の判断待ちや通信時間は含みません。
