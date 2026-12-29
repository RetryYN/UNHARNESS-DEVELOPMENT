# 複数の製品から同じ処理を利用する

製品の識別、利用側が参照する仕様、起動時の権限を別々に変えます。親側の識別が同じであっても、別製品の結果は受領しません。

## 確かめ方

通常の組み合わせと、1製品に複数のリポジトリがある場合、同じ提供元の仕様を利用側ごとに異なる版で固定した場合を比べます。MCPの試験では、準備、操作要求、結果の再照会を区別します。

リポジトリのルートから実行します。

~~~sh
node --test experiments/compatibility/edges.test.mjs
python3 -B -m unittest discover -s experiments/compatibility -p 'test_*.py'
~~~

## 読み取る結果

利用可能な旧版、未確認の履歴、同じ名前で異なる実体を区別します。接続が切れたときに同じ依頼が増えないことと、別の端末の依頼が混ざらないことを照合します。

元のPR一覧と外部の通信記録は含みません。別のSDKや実際のクライアントに対する適合は[プロトコル比較](../independent/protocol.md)の条件で別に試します。

[edges.test.mjs](edges.test.mjs) · [mcp_probe.py](mcp_probe.py) · [test_mcp_probe.py](test_mcp_probe.py)

[合成の合流例8件](prs.json)では元の基点、合流時点の親、対象ブランチの先端、合流コミット、ツリーを区別します。全て架空の識別子です。基点だけが動いた場合も以前の判定をそのまま適用できません。
