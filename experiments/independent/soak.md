# 3案件・9並列の継続負荷と常駐費用

[一斉起動](contention.md)に続き、前の応答が返るたびに次の依頼を投入します。長く待つ依頼の偏りと、枠待ち中に停止や失効が起きたときの扱いを調べます。

## 集計方法

- 1区間につき1台帳。3案件に3プロセスずつ同時に開始し、各プロセスが登録済み36件を応答が戻るたびに続けて発行します。案件をまたいで同じ予約ID・操作ID・実行IDを使用しました。共通の課金枠を案件横断で共有していません。4方式を表の順と逆順の各1回。区間ごとに台帳とプロセスを作り直します。
- [既存の計測処理](contention.py)で起動前と終了時の照合、実際の文書検査、結果記録までを観測。通常はSQLiteの開始待ち上限3秒。短い待ちは合計上限を維持し、書込み開始の前に限り `SQLITE_BUSY` で再試行します。監督側の失効処理の待ちはすべて通常設定です。中央値は偶数なら中央2値の平均、p90とp99は昇順で件数×比率を切り上げた位置です。
- PSSは共有ページを分配したLinuxのメモリ量です。待機する9受理プロセスと、各受理に1つの常駐照合器（最大2スレッド）を別々に合計します。開始前、負荷中約0.5秒ごと、区間終了後に `/proc/<pid>/smaps_rollup` を順に読んだ標本です。計測用の記録も含み、瞬間最大やリーク、長時間の安定性は未判定です。検査の短命な子と監督側はメモリ集計の外です。
- CPUは受理側・検査の子・常駐照合器の全スレッドの処理中の合計です。平均コア数はCPU秒÷区間秒。事前登録、起動と回収、監督側、CLI・MCP、ネットワーク、実機間通信、プロバイダ料金は含みません。実案件への反映と独立受入は保留です。
- `test_soak.py` は、成功した時だけ、受理1件ごとの書込み開始待ちの合計を件数・p99・最大で1行出します。合格条件ではなく観測です。1回の実行は18件で、100件未満のp99は必ず最大と同じ値になります。失敗・時間切れした実行、起動した子を監視する間の読取り待ち、監督側の失効処理の待ちは含みません。このため、1回の成功や値の小ささを、待ちの改善や時間切れ解消の証拠にはしません。

実行前に待ち時間の始点、各区間の投入数、完了と未完了の数え方を固定します。到着から枠の解放までと、SQLite の書込み取得までの時間は別に報告します。未起動に見える操作も、未使用の証拠が取れなければ返却を保留します。

## 再現

Linuxでリポジトリのルートから実行します。対象版と同じソースのバイナリを指定します。省略時はPythonの通常待ちだけを測定します。

~~~sh
python3 -B -m unittest discover -s experiments/independent -p test_soak.py
cargo build --manifest-path experiments/snapshot/Cargo.toml --release --locked --example runtime_digest
python3 -B experiments/independent/soak.py --ref HEAD --jobs 36 --rounds 2 --binary experiments/snapshot/target/release/examples/runtime_digest
python3 -B experiments/independent/soak.py --ref HEAD --jobs 36 --rounds 2 --binary experiments/snapshot/target/release/examples/runtime_digest --admission
~~~

2回目は受付枠だけを変えた比較です。各試行の対象と入力、集計順、計測範囲を一緒に保持してください。
