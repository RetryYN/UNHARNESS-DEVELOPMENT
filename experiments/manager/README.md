# 進行役が見落とす3つの失敗

[合成の入力](records.json)で、進行役の巡回、作業イベントによる検出、独立した定期照合を比べます。検出までの分数は仮想時計の値です。

| 入力 | 期待する通知 | 誤ってはいけない点 |
| --- | --- | --- |
| 担当が空いていて着手可能だが割当がない | 未割当 | 依存待ち、人の停止、CI 待ちは対象外 |
| 2件の依頼に片方しか回答がない | 未回答の依頼を特定 | 一つの返信で両方を閉じる場合は通知しない |
| 関係者が回答したが、最後にまとめる担当がいない | 収束担当の不在 | 既に対処中なら新しい通知を作らない |

進行役の巡回を止めると、最初の例には次の作業イベントが到着しません。独立した照合では仮想時計の10分、巡回を動かした比較では20分で未割当を検出します。片方だけの回答は到着時の8分で検出できます。

## 再現

~~~sh
python3 -B experiments/manager/replay.py
python3 -B experiments/manager/replay.py --json
python3 -B experiments/manager/pairs.py
python3 -B -m unittest discover -s experiments/manager -p 'test_*.py'
~~~

詳細出力で、通知の根拠、次に行う処理、解消を確認する条件を追います。方式の比較では、作業者が次の候補を提案する場合としない場合を同じ案件で試します。通知だけで新規の委任、停止、合流は行いません。

[stops.md](stops.md) · [replay.py](replay.py) · [pairs.py](pairs.py) · [README.md](../orchestration/README.md)
