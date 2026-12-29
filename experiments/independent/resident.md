# 常駐する照合器と都度起動の費用

照合器の起動を省く効果と、受付から検査・再照会までの全体への効果を分けます。準備、最初の1件、同じ受付での後続、終了時の回収を別々に測ります。

## 変更範囲と切り戻し

- [Rust側](../snapshot/examples/runtime_digest.rs) は最初に対象の規則を受け取り、呼出しごとに列挙・属性確認・読取りを繰り返します。待受ポートや共有キャッシュを作りません。
- [管理側](../../unharness/fixed_digest.py) は固定したLinux展開ごとにプロセスを管理します。呼出ID、対象、件数、バイト数、一覧と内容、応答の完了を照合します。時間超過・部分応答・前の応答・展開先の置換では照合を通しません。先にPythonで内容と実行属性を固定し、照合中から起動まで展開先を変更できない環境で使います。
- [試験](receiver_bench.py) が共通受付の照合器だけを交換します。切り戻しは同じ入力を確認できるPython版で行います。実行属性の差を検知した依頼は起動せず、復元後に同一操作を再確認しました。

## 再現

[都度起動の試験](receiver_bench.md)と同じ版・依存・入力で実行します。

~~~sh
python3 -B experiments/independent/receiver_bench.py --ref HEAD --rounds 30 --binary experiments/snapshot/target/release/examples/runtime_digest --resident
~~~

長い待ちと CPU 消費、常駐分のメモリも測ります。出力が欠けた場合は Python で無条件に通し直さず、元の操作が未起動か、既に起動した後かを分けて[台帳から照合](reconcile.md)します。
