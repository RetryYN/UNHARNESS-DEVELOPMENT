# 部品の比較を追加で実行する

[標準の回帰試験](../../tools/pr_regression.py)から外しているこのフォルダの 8 ファイルを個別に確認します。Linux x86-64、Python 3.12、Node.js 24、Git、Rust と Cargo を使った例です。表の版は比較に使った組み合わせです。実行に必要なものをソースの外に用意し、認証情報を置かない一時環境で、リポジトリのルートから実行します。

| 試験 | 必要なもの |
| --- | --- |
| [information](test_information.py) | jsonschema 4.26.0、casbin 1.43.0、ast-grep-py 0.51.4、sqlglot 30.41.0 |
| [ledger](test_ledger.py) | jsonschema 4.26.0 |
| [transfer](test_transfer.py) | jsonschema 4.26.0、PyYAML 6.0.3、actionlint 1.7.12 の実行ファイルを指す `ACTIONLINT` |
| [stripe_mock](test_stripe_mock.py) | jsonschema 4.26.0、stripe-mock 0.208.0 の Linux amd64 版を展開したファイルを指す `STRIPE_MOCK_SPEC`。埋め込み仕様をハッシュで照合し、データとして読み取る |
| [format](test_format.py) | `PATH` 上の ruff 0.17.8 と Biome CLI 2.6.12 |
| [mcp](test_mcp.py) | [MCP の従来の接続](../independent/protocol.md)に使う mcp 1.29.0 |
| [inspector](test_inspector.py) | mcp 1.29.0、`PATH` 上の MCP Inspector 2.20.0 の `mcp-inspector`、下記の `SNAPSHOT_PROBE` |
| [queue](test_queue.py) | [LiteQueue の固定版](https://github.com/litements/litequeue/tree/9e286af166f1c483057e28ab5fb45e1c38943f21/src/litequeue)の `__init__.py` と `migrations.py`。改行を LF に保ち、両ファイルのあるディレクトリを `LITEQUEUE_SOURCE` に指定する |

パッケージやソースの取得と試験の実行を分けます。Inspector の試験では、[依存の固定ファイル](../snapshot/Cargo.lock)に従い、必要な依存を取得済みの環境で次を実行します。`BUILD_DIR` にはソース外の空のビルド用ディレクトリを絶対パスで指定します。

```sh
cargo build --frozen --release --manifest-path experiments/snapshot/Cargo.toml --target-dir "${BUILD_DIR:?}"
export SNAPSHOT_PROBE="$BUILD_DIR/release/snapshot-probe"
```

Python 環境を有効にし、`ACTIONLINT` と `STRIPE_MOCK_SPEC` を絶対パスでエクスポートしてから次を実行します。入力未設定によるスキップを成功に数えないよう、出力を確認してください。

```sh
(
  set -eu
  : "${ACTIONLINT:?}" "${STRIPE_MOCK_SPEC:?}" "${SNAPSHOT_PROBE:?}" "${LITEQUEUE_SOURCE:?}"
  for name in information ledger transfer stripe_mock format mcp inspector
  do
    python3 -B -m unittest discover -s experiments/reuse -p "test_$name.py" -v
  done
  python3 -I -S -B experiments/reuse/test_queue.py "$LITEQUEUE_SOURCE"
)
```

この比較は架空の台帳、使い捨ての Git リポジトリ、ローカルの標準入出力を使います。実際の決済、配備、ホストへの接続や外部サービスの権限は検証しません。

## 検証したい性質から選ぶ

[組立と再送](ASSEMBLY.md) · [横断照会](INFO.md) · [台帳](LEDGER.md) · [利用量と再配置](MEASUREMENTS.md) · [個別操作](REMAINING.md) · [検査と待ち時間](TIMING.md) · [配布と移管](TRANSFER.md)
