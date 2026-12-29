# MCP の接続方式を比較する

標準の試験は追加 SDK なしでも実行できます。実際の標準入出力を使った比較では Python 3.12 以降の Linux 環境を二つ用意します。環境のディレクトリはソースの外に置きます。

| 経路 | 依存 | 確認する境界 |
| --- | --- | --- |
| [従来の接続](../../unharness/runtime.py) | mcp 1.29.0 | 初期化で確定した版と要求単位の指定を混在させない |
| [要求ごとの接続](../../unharness/mcp_stdio.py) | mcp 2.0.0 | 要求の版と機能の宣言を確認してから処理を開始する |

承認済みのパッケージをそれぞれ別の仮想環境に導入し、`V1` と `V2` にその Python 実行ファイルの絶対パスを設定します。環境の外のインタープリターに解決し直さないでください。リポジトリのルートで実行します。

```sh
MCP_V2_PYTHON="$V2" "$V1" -B experiments/independent/protocol_trial.py
MCP_V2_PYTHON="$V2" "$V1" -B experiments/independent/project_trial.py
"$V1" -B -m unittest discover -s experiments/independent -p 'test_reconnect.py'
```

合成した依頼を使い、切断、再送、旧版の混入を個別に試します。受領 ID、起動数、記録が元の依頼と一致するかを確かめます。外部のモデル提供元の実績や権限は判定しません。
