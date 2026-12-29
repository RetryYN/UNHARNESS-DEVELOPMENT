# 変更の見通しを固定してから観測する

[開始時の一覧](start.json)から対象と順序を固定し、[後続の3時点](samples.json)で同じ対象を再照会します。予測後に現れた新しい対象、版が動いた対象、撤回、合流を分けます。

~~~sh
python3 -B experiments/shadow/observe.py
python3 -B experiments/shadow/capture.py
python3 -B -m unittest discover -s experiments/shadow -p 'test_*.py'
~~~

## 手順

1. 観測開始前の完了分から並行数と所要時間を計算します。未完了を所要時間0として補いません。
2. 対象の先端と見込み時刻を保存し、後から直さずに照合します。後続の結果を見てから開始時の候補を選び直しません。
3. [親の順序](parents.json)と[変更時刻](tips.json)で、依存待ちと判断待ちが重なった区間を調べます。判断を前倒しできても、先行の変更や独立した検査が終わっていなければ短縮幅には上限があります。

上のコマンドはすべて合成入力で実行できます。[一覧の取込み](../probes.md)で実際の履歴へ接続する必要はありません。期間と分母の違いは[工程の待ち](FLOW.md)と[使用量](PROVIDERS.md)で確認します。
