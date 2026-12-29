# 履歴の再生と受付処理の比較

合成の実行履歴から、旧版の開始を避けられる場合、既に終了した操作の記録が必要な場合、受領を照合し直す場合を切り分けます。

## 履歴から分かること

- [対象版の交代](changes.md)と[旧版に重なる再試行](retries.md)では、同じ秒に並び順が確定しない到着や、重複する実行IDを拒否します。
- [判断例12件](DECISIONS.md)は実行履歴と別の入力です。途中で結果が変わっても、当初の条件を上書きしません。

~~~sh
python3 -B experiments/runtime_history/replay.py
python3 -B experiments/runtime_history/measure.py
python3 -B -m unittest discover -s experiments/runtime_history -p 'test_*.py'
~~~

## 実際のローカル起動

[計測処理](measure.py)では、同じ文書検査を直接2回起動する場合と、受理先へ同じ操作を2回届ける場合を比較します。それぞれの初回・2回目・合計を分けて測り、準備と最初の暖機を除きます。

~~~sh
python3 -B experiments/runtime_history/measure.py --benchmark --rounds 15
~~~

[測定例](timing.json)は Windows と Python 3.13 で一時台帳を作り直して測った15組です。合計の中央値は各組で先に足して求めます。機械、対象ファイル、キャッシュで結果は変わります。履歴上の待ちの短縮や、本番での処理能力を示す値ではありません。

[判定だけの計測](../decision_flow/README.md)と[共通受付の観測](../independent/observations.md)を別に実行できます。
