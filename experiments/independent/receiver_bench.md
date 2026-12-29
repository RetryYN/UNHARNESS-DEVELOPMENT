# 共通受付の固定入力を Rust と Python で照合する

[受理先](../../unharness/runtime.py)で、対象を確定する処理、1回の照合、実際の検査、再照会までの全体を別々に測ります。同じ版・同じ入力で、都度起動と[常駐](resident.md)も比べます。

## 先に確認する条件

- Gitから同じ版を隔離展開し、初回はPythonが対象を固定します。名前順、Gitの実行ビットに相当する属性、件数、総バイト数、内容を区別し、呼出しごとのID・固定入力ID・完了印まで確認します。作業中に変更されない、リンクのないLinuxの展開物を前提とします。実行ファイルの配布・真正性確認やOSによる隔離は別の責務です。
- 同サイズ改変、必須ファイル欠落、日本語名の対象追加を検出し、復元後に照合しました。実行属性だけを変更した試験では、両入口とも照合付きPython版とRust版で起動・消費0件。属性を元に戻し、Python版で同じ依頼を実行しました。
- [出力の反例](../../unharness/test_fixed_digest.py)では途中・余分な出力、旧ID、件数・バイト不一致、欠落、模擬タイムアウトを試験。[受理先](../../unharness/test_runtime.py)では照合不能時の起動保留・終了後の履歴保持、[受領](test_handoff.py)では未確定のまま再照合できることを確認しました。Rustで認可や再実行を決める処理はありません。

## 再現

Linux 上で Git、Python 3.12 以降、[MCP SDK](../../LOCAL.md)、Rust と Cargo を使います。依存の取得と実行を分けて、同じコミットから作った実行ファイルを使用します。

~~~sh
cargo fetch --locked --manifest-path experiments/snapshot/Cargo.toml
cargo build --release --frozen --manifest-path experiments/snapshot/Cargo.toml --example runtime_digest
python3 -B experiments/independent/receiver_bench.py --ref HEAD --rounds 30 --binary experiments/snapshot/target/release/examples/runtime_digest
~~~

応答が欠けた試行や照合で拒否された試行を別に残し、比較可能な試行ごとに中央値と範囲を記録します。対象、版、実行属性、計測区間のいずれかが異なる結果は併合しません。
