# 5・6・9枠を事前に計測して選ぶ

合成の参加者とローカルの接続を使って、事前計測で枠を選ぶ費用と、枠を変えたあとの処理量を比較します。

## 選択と評価を分離する

1. 各組で5・6・9枠を1回ずつ測り、9枠のCPU使用率、メモリ使用量の最大値、描画待ちとDB取得待ちのp90のどれも上回らない候補から処理量最大の枠数を選びます。同率なら小さい方です。
2. 選択後に固定側と可変側を各1回、新しい依頼で測ります。比較の結果は枠の選択に使いません。事前計測の順序6通りに対して比較順を入れ替え、全12通りにしました。

事前計測に欠測があれば新しい上限を採用しません。選択に使った3回の時間を含む場合と、選択後の仕事に限った場合を両方報告します。選択のためだけの負荷が、改善分を上回る場合があります。

## 再現

~~~sh
python3 -B -m unittest discover -s experiments/independent/ -p 'test_machine_feedback.py'
~~~

全体の比較は Windows で [MCP SDK の試験環境](../../LOCAL.md)を使用します。比較の前半と後半の出力を分け、同じ対象版と入力であることを確認します。

~~~powershell
python -I -B experiments/independent/machine_feedback.py --first 0 --rounds 6 --jobs 24
python -I -B experiments/independent/machine_feedback.py --first 6 --rounds 6 --jobs 24
~~~

[machine_feedback.py](machine_feedback.py) · [test_machine_feedback.py](test_machine_feedback.py)
