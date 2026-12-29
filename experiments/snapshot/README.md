# 固定したファイル集合で照合器を比較する

同じ入力の相対パスとバイト列を複数の実装で読み、件数、総バイト数、内容の照合値を突き合わせます。Git の実行属性を含む検査には[受理先の試験](../independent/receiver_bench.md)を使います。

## 最初の比較

Linux、Git、Python 3.12 以降、Node.js 24、Rust と Cargo を用意します。コミット済みのリポジトリのルートで実行します。依存の取得だけが外部に接続します。事前にキャッシュがあれば取得の行を省けます。

~~~sh
work=$(mktemp -d)
python3 -B tools/snapshot.py --repo . --sha "$(git rev-parse HEAD)" --out "$work/input"
cargo fetch --locked --manifest-path experiments/snapshot/Cargo.toml
cargo build --release --frozen --manifest-path experiments/snapshot/Cargo.toml --target-dir "$work/target"
binary="$work/target/release/snapshot-probe"
python3 -B experiments/snapshot/compare.py --root "$work/input" --binary "$binary" --rounds 12
~~~

[比較処理](compare.py)の `confirmed` はファイル数、バイト数、照合値からなります。信頼した入力と別に確認し、シェル変数 `pin` にこの文字列を固定します。候補自身の値を正解として使うと、誤った一致を検出できません。

## 同時実行と切り戻し

~~~sh
python3 -B experiments/snapshot/compare.py --root "$work/input" --binary "$binary" --expect "$pin"
python3 -B experiments/snapshot/exchange.py "$work/input" "$binary" "$pin" --rounds 12
~~~

[交換試験](exchange.py)では、入力や応答の欠落、古い識別子、同じ長さの改変、時間切れを区別します。候補の失敗時に、基準版を使って元の入力で再確認できるかを調べます。未確定の結果をそのまま成功として扱いません。

経過時間、子プロセスを含むCPU時間、子の最大メモリを別々に集計します。対象ファイル数、キャッシュ条件、起動ごとの準備、同時実行数が違う結果を合算しません。試験が終わったら、必要な結果だけ保存して自分で用意した一時先を片付けます。

[計測例と入力の範囲](../independent/measurements.md)に、固定した入力の照合、並列比較、受理先の試験の条件をまとめました。
