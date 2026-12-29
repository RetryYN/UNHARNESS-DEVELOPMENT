# 独立した試験の入口

最初は[対象と実行環境](../../TESTING.md)を確認します。下の各試験は、合成入力、一時台帳、使い捨ての Git 履歴で条件を変え、問題を切り分けるためのものです。任意の比較には Linux の機能、Windows の測定器、WSL、Rust、特定版の SDK を使うものがあります。

[合成入力と負荷計画](measurements.md)から、表示の確認、3者間の送受信、通知、利用量、試験登録を使う例も試せます。

## 最小の確認

~~~sh
python3 -B -m unittest discover -s experiments/independent/ -p 'test_route_probe.py'
python3 -B -m unittest discover -s experiments/independent/ -p 'test_gui_usage.py'
python3 -B -m unittest discover -s experiments/independent/ -p 'test_check_registry.py'
~~~

判定や受領は試験用です。作業を割り当てる権限、実環境での受入、合流の許可は別に確認してください。[候補の差し替え](../probes.md)には外部のプロジェクトを用意せずに動く例があります。

## 試験の選択と査読

- [機能をまたぐ照合と先行事例の範囲](coverage.md)
- [試験の登録、選択、実際の開始を突き合わせる](registry.md)
- [同じ版からローカル回帰試験の証拠を作る](local_regression.md)
- [PR を判定する実験](pr_check.md)
- [PR の検査と査読交代を同じ版で扱う](pr_trial.md)
- [再試行の出所と中断後の記録](provenance_trial.md)
- [査読が途中で止まった場合と作業木が失われた場合](review_stop.md)
- [配役の評価記録と必要な枠を照合する](routing.md)
- [受信先の交代、通知、査読をめぐる5つの反例](ut_followup.md)

## 受理、停止、復旧

- [CLI と MCP で共通の受付を観測する](observations.md)
- [受付から2宛先の受領まで](handoff.md)
- [MCP の接続方式を比較する](protocol.md)
- [F-012　CLI・MCPの切断と再接続](reconnect.md)
- [AT-10・33　受理先の強制終了で残った予約の照合](reconcile.md)
- [CLIと新旧MCPの監督付き復旧](supervised.md)
- [AT-33　停止・失効・再割当を2端末に分けて試す](transfer.md)
- [AT-33　TCP切断と終了記録の保存境界](link_trial.md)
- [AT-33　接続が残ったままの通信停止とWindows・Linux間の中断](silent_link.md)
- [AT-10・32・33　未使用予約の返却と巻き戻し](failover.md)
- [AT-10・32・33　起動許可の遅着と管理台帳の復元](late_transfer.md)

## 会話の通知、引継ぎ、未読

- [3つの会話の接続、切断、再開](gui_journey.md)
- [待機中の通知と停止時の受領](gui_ag_idle.md)
- [一回限りの合図で変更を取りに行く](gui_issue_watch.md)
- [3者間の通知と作業中の変更](gui_issue_exchange.md)
- [依頼、交代、受領を同じ作業で照合する](gui_live.md)
- [後任も失効したときの再開](gui_recovery.md)
- [会話の使用量と作業枠の照合](gui_usage.md)
- [開発用と配布用のフックが重なる場合](hook_rehearsal.md)

## CPU、台帳、同時実行

- [共通受付の固定入力を Rust と Python で照合する](receiver_bench.md)
- [常駐する照合器と都度起動の費用](resident.md)
- [3案件で共有するSQLite台帳の待ち時間](contention.md)
- [3案件・9並列の継続負荷と常駐費用](soak.md)
- [同時実行枠と CPU 割当を分けて比較する](machine_cpu.md)
- [3案件の負荷を Windows と WSL で比較する](machine_soak.md)
- [受理側と画面側を同時に動かす試験](machine_soak_matrix.md)
- [5・6・9枠を事前に計測して選ぶ](machine_feedback.md)

## INSIGHT の予測と応答

- [INSIGHTをいつ接続するか](insight.md)
- [通知が1秒遅れると予測が逆転する理由](stability.md)
- [INSIGHT　処理量に合わせた切替と未完了の削減](adaptive.md)
- [INSIGHT　CPU時間・画面応答・期限内の未完了を同時に比べる](balance.md)

## Rustの切替判断

[入力の照合](../snapshot/README.md)では同じファイル集合・属性の一致を先に確認し、保護する操作と結果を変えずに処理だけを比較します。誤受理、起動の重複、欠測がある場合は速度だけで判断しません。

## 受入条件への対応

[切断と照合の工程例](connection-review.json)は F-012、F-026、F-030 の候補と未解決の差をまとめています。固定例のローカル参照を使い、対象の条件、試験、次の調査を確認できます。

~~~sh
python3 -B tools/process_plan.py experiments/independent/connection-review.json --json
~~~

[機能定義](../../docs/design/index.md)と[受入条件](../../ACCEPTANCE.md)で、試験した範囲と残る検証を切り分けます。
