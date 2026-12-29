# 合成入力と負荷計画

## 記録する前に確かめること

[画面と通知のケース](gui_cases.json)では、表示だけが重複した例、確認前の表示、3者間の6方向の通信、同じフォルダでの二重待機、使用量の欠測を作ります。送信、既読、返信の受領を別に扱います。実際の端末や会話には接続しません。

[試験の登録例](cms_registry.json)では、選択側と実行側が同じ項目を落とした場合も、独立した登録簿との差で判定できます。[負荷の計画](load_plans.json)には、方向の順序、並列数、観測する項目をまとめています。実機での稼働実績や遅延の測定値は含めていません。

~~~sh
python3 -B -m unittest discover -s experiments/independent -p 'test_examples.py'
~~~

[試験コード](test_examples.py)は固定例と実装の両方を参照します。外部のエディター、アカウント、モデル、実機への負荷投入は不要です。

## 隔離した試験で得た結果

以下は合成した入力またはこの開発用ソースだけで実行した結果の例です。外部への通信を止めた Linux 環境で、Python 3.12.16、Node.js 24.12.0 を使用しました。MCP の試験では SDK 1.29.0 とローカルプロセスを使いました。Git には使い捨ての初回コミットを作成しました。リモートや実サービスの設定は必要ありません。

各ファイルの `sample_context` は測定した入力の情報です。`archive_sha256` は結果ファイルを加える前の930ファイルの入力ZIPの値です。配布物の照合には配布時の値を使ってください。現在の版から試し直すと、実行時間に加えて対象の件数やバイト数も変わります。入力ZIPやホストの作業履歴は結果に含めていません。

### 試験と受領の照合

| 記録 | 入力と確かめること |
| --- | --- |
| [試験の登録と開始](check_registry.json) | [4群の照合](registry.md)で登録と開始が各856件。各群でIDの照合値も一致し、スキップなし。設計検査の受領は別枠 |
| [CMSの選択](cms.json) | 作った変更で1件が消え、別の1件が追加された。同数でも構成が一致しない例と、必要な入力の欠落を区別 |
| [担当の交代](gui_live_summary.json) | [3者の連携](gui_journey.md)を6方向で試し、停止後の旧担当からの遅着を拒否。発言と利用量は架空のもの |
| [ローカル回帰](local-run.json) | [固定した版の実行](local_regression.md)で実行管理180件、画面連携216件を確認。4群の試験と対象が重なるため合計には加えない |

~~~sh
python3 -B experiments/independent/check_registry.py --ref HEAD
python3 -B experiments/independent/cms.py
python3 -B experiments/independent/gui_journey.py
python3 -B experiments/local.py --regression
~~~

登録の照合には動画関連のコマンドと Node.js、連携とローカル回帰には SDK が必要です。コマンドはリポジトリのルートで実行します。設計資料や結果ファイルの更新も含め、試す対象を先にコミットしてください。

### 競合と復旧

| 記録 | 条件 |
| --- | --- |
| [一括処理](machine_soak_batch.json) | 9件を同期させて終了した後、再送による追加の起動がないかを検査 |
| [起動前](machine_soak_claim.json)・[終了後](machine_soak_finalize.json) | ロックを保持する時点を変える。起動と精算、確定待ちは別の状態 |
| [通常の待ち](machine_soak_lock.json)・[短い待ちとの比較](machine_soak_recovery.json) | 完了、撤回、実行中の3条件で再照会。比較ファイルの通常側と単独ファイルは同じ試行 |
| [共有台帳](contention.json) | [競合試験](contention.md)で9並列、6周。待ちの設定と照合方式を変える |
| [持続負荷](soak.json) | [3案件、9並列](soak.md)で各担当3件を2周。受付枠の有無を別に計測 |

~~~sh
python3 -B experiments/independent/machine_soak_batch.py --ref HEAD
python3 -B experiments/independent/machine_soak_finalize.py --ref HEAD --before-start
python3 -B experiments/independent/machine_soak_finalize.py --ref HEAD
python3 -B experiments/independent/machine_soak_lock.py --ref HEAD
python3 -B experiments/independent/machine_soak_lock.py --ref HEAD --short
~~~

処理に成功した件数だけで判断せず、追加起動、重複精算、期限後に残った記録を確認します。上記は同一の版で条件を変える試験です。実機をまたぐ高負荷試験の結果や、改修の前後での改善率は含みません。

### 照合器と受理先

| 記録 | 入力と周回数 |
| --- | --- |
| [処理全体](chain.json) | 8周。36回の起動と同じ回数の再送。部分的な出力や前回のキーは拒否 |
| [処理の差し替え](swap.json) | 6周。21回の起動と同じ回数の再送 |
| [受理先](receiver_bench.json)・[常駐型](resident.json) | [CLIとMCP](receiver_bench.md)および[常駐型の応答](resident.md)を各6周 |
| [固定した入力](../snapshot/results-linux.json) | [ファイル照合](../snapshot/README.md)を12周。新規プロセスと再利用で分けて計測 |
| [全体の並列照合](parallel.json)・[集合ごとの結果](../snapshot/exchange-linux.json) | 全体930件、`unharness` 44件、`experiments/decision_flow` 11件を各6周。全体の測定は同じ試行を参照 |

実行ファイルは同じソースで作ります。Rust の依存を入手済みの環境で、書き出したソースを変更しないようにビルド先を分けます。`--sha` の対象には信頼したコミットの完全な識別子を渡します。

~~~sh
work=$(mktemp -d)
rev=$(git rev-parse HEAD)
manifest=experiments/snapshot/Cargo.toml
cargo build --release --frozen --manifest-path "$manifest" --target-dir "$work/target"
cargo build --release --frozen --manifest-path "$manifest" --target-dir "$work/target" --example runtime_digest
probe="$work/target/release/snapshot-probe"
digest="$work/target/release/examples/runtime_digest"
python3 -B experiments/independent/compare_chain.py --sha "$rev" --candidate "$probe" --rounds 8
python3 -B experiments/independent/direct_swap.py --sha "$rev" --candidate "$digest" --rounds 6
python3 -B experiments/independent/receiver_bench.py --ref "$rev" --binary "$digest" --rounds 6
python3 -B experiments/independent/receiver_bench.py --ref "$rev" --binary "$digest" --rounds 6 --resident
python3 -B experiments/independent/contention.py --ref "$rev" --binary "$digest" --rounds 6
python3 -B experiments/independent/soak.py --ref "$rev" --binary "$digest" --rounds 2 --jobs 3
python3 -B experiments/independent/soak.py --ref "$rev" --binary "$digest" --rounds 2 --jobs 3 --admission
~~~

同じ結果を集約した比較ファイルと個別ファイルの二重計上に注意してください。測定時間には環境差があります。実運用での処理能力や、Rust への切り替えを決める根拠には別の測定が必要です。
