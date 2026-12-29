# 実験を再現する

各フォルダは独立した試験単位です。同名のモジュールがあるため、Python はディレクトリごとに別のプロセスで起動します。最初は次の小さな例を使えます。

```sh
python3 -B experiments/runtime_history/replay.py
python3 -B -m unittest discover -s experiments/event_rebuild -p 'test_*.py'
node --test experiments/compatibility/edges.test.mjs
```

- [研究の再現手順](research/README.md)に、設計の比較、待ち時間、再試行、障害の切り分け、CPU 予測の合成試験と追加検証の条件をまとめています。
- [CPU 容量の逆算](cpu_capacity/README.md)は 1 秒あたりの CPU 予算と処理のばらつきから、同時に動かせる系統数の範囲を求めます。
- [通信損失の切り分け](diagnostic_models/README.md)は、同じ合計損失を生む複数の原因を合成データで比較します。
- [版の交代](runtime_history/)では、旧版の処理中に新しい依頼が届く場合、完了と更新が同秒になる場合、同じ版の検査を再試行する場合を作っています。処理時間と回数は例題の入力です。
- [通知の照合](decision_flow/)と[状態の再構築](event_rebuild/)は、欠落、重複、順序の逆転、複数の依頼への返信を扱います。合成した正解例を使い、実環境の応答率や性能には換算しません。
- [Pack](pack/) と [予約](reserve/) は試験専用のソースと一時 Git リポジトリを使います。実際の配布履歴や署名鍵は必要ありません。
- [独立検査](independent/pr_check.md) と [判定記録の検証](evidence/) は検査対象と記録の一致を確認します。照合用のワークフローは[試験専用の合成定義](independent/fixtures/design_workflow.yml)です。実際のワークフローは照合用に登録されていないため、これらの実験を実 PR の合流許可には使えません。
- [MCP の接続比較](independent/protocol.md)と[配布物の署名検査](provenance/README.md)は、それぞれ専用の環境で実行します。
- [部品の比較](reuse/README.md)には、台帳、移行、検査ツールなどの追加試験に必要な版、入力、実行手順があります。
- [公開資料と計測の追加試験](vendor_oss/README.md)では、外部評価表の集計と、計測機能を有効にした場合の出力の比較を別々に試せます。
- [判定の比較](compare/)では意図的に条件を緩めた比較用の判定器を用います。過去の実 PR の誤判定件数を再現するものではありません。
- [利用量の比較](shadow/)と[待ち時間の検証](lead_time/)には架空の記録を収録しています。試験用の組織名、プロジェクト名、版 ID、契約、数値を実際の送信先や判断の基準にしないでください。
- [画面の接続例](uncode-live/)は外部ホストに組み込む断片です。標準の試験で確認するのは模擬した入出力に対するコールバックです。外部ホストそのものや実際の操作権限は含みません。

外部のソース、SDK、専用バイナリ、実ホストや認証が必要な測定用コマンドは独立して扱います。通常の試験で個人の利用履歴や実サービスの認証情報を渡す必要はありません。範囲は[試験の手順](../TESTING.md)で確認できます。

## 設計変更の影響を確かめる

次のコマンドをリポジトリのルートで実行します。機能と試験の対応、先行事例が参照する条件、[機能をまたぐ反例](independent/coverage.md)を照合します。先行事例のない条件を個別試験の一覧に残すことで、参照されなくなった条件を見つけられます。

```sh
python3 -B experiments/independent/crosswalk.py --detail
python3 -B experiments/independent/check_selection.py
```

画面と部品の対応は[画面一覧](../docs/vmodel/L2-screen-list.md)と[部品の定義](../docs/vmodel/L4-ui-standard.md)から取り出します。最初のコマンドに `--html` を付けると、通信を使わずに読める対応表を標準出力に書きます。保存する場合はリポジトリの外に出力します。

```sh
python3 -B experiments/design_system/prepare.py
python3 -B experiments/design_system/evidence.py
node experiments/design_system/load.mjs
```

後の 2 コマンドには合成した観測記録と負荷を使います。実アプリの画面、利用者の行動、ブラウザでの操作は含みません。

## 目的別の入口

| 確かめたいこと | 試験と手順 |
| --- | --- |
| どの検査が必要か | [独立試験](independent/README.md) · [合流前の収集](regression_audit/README.md) · [証拠と対象の対応](evidence_guard/README.md) |
| 合成入力で候補を替える | [比較手順](probes.md) · [変更時の挙動](build_order/calls_results.md) · [独立性](build_order/governance.md) · [事例表](build_order/cases_draft.md) · [作業順](build_order/remaining_plan.md) |
| 委任と受領の順序 | [発行](authority/README.md) · [実行直前の確認](execute/README.md) · [査読](issuer/README.md) · [系列別の集計](role_record/README.md) |
| 停滞、停止、復旧 | [予約から受領](flow/README.md) · [再割当](recover/README.md) · [切り戻し](rollback_drill/README.md) · [中断](rollback_abort/README.md) · [台帳の更新](pack/ledger-race.md) |
| 限られた時間と予算での配分 | [指揮](manager/README.md) · [空き時間](orchestration/README.md) · [利用量](usage/README.md) · [工程の観測](shadow/README.md) |
| 実装と導入の比較 | [依存の分離](dependencies/README.md) · [交換](snapshot/README.md) · [更新と復旧](pack/README.md) · [規則の評価](policy/README.md) |
| ブラウザの挙動 | [合成画面と動画](design_system/README.md) · [UNCODE の1画面・2画面](uncode-browser/README.md) · [模擬ホスト](uncode-host/README.md) |

各試験は上記の条件で確認した範囲を示します。データを差し替えるときは試験用の一時先を使い、実環境のログや識別子を結果に混ぜないようにしてください。
